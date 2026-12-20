#!/usr/bin/env python3
"""
remote_bridge.py – a TV remote or an IR remote changes PyTV's channels.

Reads button presses and sends them to PyTV's control address,
/action?cmd=… – the same one for the browser player (web_player.py,
runKiosk.sh) and the local player (main.py's web remote):

  * an IR receiver on a Raspberry Pi (or any Linux input device): the
    kernel's IR support turns remote buttons into key presses
    (dtoverlay=gpio-ir in /boot/firmware/config.txt, a keymap from
    ir-keytable); --input reads them;
  * the TV's own remote over HDMI-CEC (most TVs: "Anynet+", "SimpLink",
    "Bravia Sync", "CEC"): --cec reads it through cec-client
    (sudo apt install cec-utils).

    python3 utilities/remote_bridge.py --input auto          # IR receiver(s)
    python3 utilities/remote_bridge.py --cec                 # the TV's remote
    python3 utilities/remote_bridge.py --cec --input auto --url http://localhost:8080/action
    # a screen watching the public site (opened with ?remote=kitchen):
    python3 utilities/remote_bridge.py --input auto \\
        --url https://itow.example.com/action --to kitchen --key <remote key>
    python3 utilities/remote_bridge.py --list                # input devices

Buttons: channel up / down, arrows up/right (next) and down/left
(previous), digits (a channel number, as on a TV: 1 then 2 → 12), OK /
info (show the channel badge), subtitles (captions), next / previous
track.  --grab keeps the presses from also reaching the browser (which
would otherwise change channel twice when it gets them as keys too).

LIRC instead of the kernel: let irexec run curl, e.g. in ~/.lircrc
    begin
      button = KEY_CHANNELUP
      prog = irexec
      config = curl -s 'http://localhost:8080/action?cmd=next'
    end
"""
from __future__ import annotations

import argparse
import fcntl
import glob
import os
import re
import select
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

# ── what a button does ─────────────────────────────────────────────────────
# Linux input key codes (linux/input-event-codes.h)
KEYS = {
    402: "next", 403: "prev",                     # KEY_CHANNELUP / DOWN
    103: "next", 108: "prev",                     # KEY_UP / DOWN
    106: "next", 105: "prev",                     # KEY_RIGHT / LEFT
    104: "next", 109: "prev",                     # KEY_PAGEUP / DOWN
    407: "next", 412: "prev",                     # KEY_NEXT / PREVIOUS
    163: "next", 165: "prev",                     # KEY_NEXTSONG / PREVIOUSSONG
    352: "badge", 28: "badge", 358: "badge",      # KEY_OK, KEY_ENTER, KEY_INFO
    370: "captions",                              # KEY_SUBTITLE
    115: "vol_up", 114: "vol_down", 113: "mute",  # KEY_VOLUMEUP / DOWN, KEY_MUTE
}
DIGITS = {11: "0", **{c: str(c - 1) for c in range(2, 11)},        # KEY_0..9
          **{0x200 + d: str(d) for d in range(10)},                # KEY_NUMERIC_0..9
          82: "0", 79: "1", 80: "2", 81: "3", 75: "4", 76: "5",    # keypad
          77: "6", 71: "7", 72: "8", 73: "9"}
# HDMI-CEC button names, as cec-client prints them ("key pressed: channel up (30)")
CEC = {"channel up": "next", "channel down": "prev", "up": "next", "down": "prev",
       "right": "next", "left": "prev", "forward": "next", "backward": "prev",
       "select": "badge", "enter": "badge", "display information": "badge",
       "electronic program guide": "badge", "sub picture": "captions",
       # most TVs keep their volume buttons; one set to pass them on (an
       # audio system over CEC) sends these
       "volume up": "vol_up", "volume down": "vol_down", "mute": "mute"}
CEC_RE = re.compile(r"key pressed:\s*([a-z0-9 ()+-]+?)\s*\(\s*[0-9a-f]+", re.I)

EV_KEY = 1
EVENT = struct.Struct("llHHi")                    # struct input_event
EVIOCGRAB = 0x40044590


class Sender:
    """Turns button words into /action requests; digits wait a moment for
    the next one, like a TV."""

    def __init__(self, url: str, to: str | None, key: str | None, quiet: bool):
        self.url, self.to, self.key, self.quiet = url, to, key, quiet
        self.digits, self.timer, self.lock = "", None, threading.Lock()

    def send(self, cmd: str, **extra) -> None:
        q = {"cmd": cmd, **extra}
        if self.to:
            q["to"] = self.to
        if self.key:
            q["key"] = self.key
        url = self.url + ("&" if "?" in self.url else "?") + urllib.parse.urlencode(q)
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                r.read()
            if not self.quiet:
                print(f"→ {cmd} {extra.get('n', '')}".rstrip(), flush=True)
        except Exception as e:                      # noqa: BLE001 – keep listening
            print(f"⚠ {cmd}: {e}", file=sys.stderr, flush=True)

    def press(self, word: str) -> None:
        if word.isdigit():
            with self.lock:
                self.digits = (self.digits + word)[-3:]
                if self.timer:
                    self.timer.cancel()
                self.timer = threading.Timer(0 if len(self.digits) >= 3 else 1.3, self._channel)
                self.timer.start()
            return
        self.send(word)

    def _channel(self) -> None:
        with self.lock:
            n, self.digits = self.digits, ""
        if n:
            self.send("ch", n=str(int(n)))


# ── sources ────────────────────────────────────────────────────────────────
def input_devices() -> list[tuple[str, str]]:
    """(path, name) of every input device."""
    out = []
    for p in sorted(glob.glob("/dev/input/event*"), key=lambda s: int(re.sub(r"\D", "", s) or 0)):
        try:
            with open(f"/sys/class/input/{os.path.basename(p)}/device/name") as f:
                out.append((p, f.read().strip()))
        except OSError:
            out.append((p, "?"))
    return out


def auto_inputs() -> list[str]:
    """IR receivers and CEC adapters the kernel turned into input devices."""
    return [p for p, name in input_devices()
            if re.search(r"\bir\b|ir[-_ ]|gpio_ir|rc-|remote|cec|lirc", name, re.I)]


def read_input(path: str, fd: int, sender: Sender, grab: bool) -> None:
    if grab:
        try:
            fcntl.ioctl(fd, EVIOCGRAB, 1)
        except OSError as e:
            print(f"⚠ could not grab {path}: {e}", file=sys.stderr)
    while True:
        data = os.read(fd, EVENT.size * 64)
        if not data:
            return
        for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
            _, _, typ, code, value = EVENT.unpack_from(data, off)
            if typ != EV_KEY or value != 1:              # presses only, not repeats
                continue
            word = DIGITS.get(code) or KEYS.get(code)
            if word:
                sender.press(word)


def read_cec(sender: Sender, cmd: list[str]) -> None:
    while True:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in p.stdout:
            m = CEC_RE.search(line)
            if not m:
                continue
            name = m.group(1).lower().strip()
            d = re.fullmatch(r"(?:number\s*)?(\d)", name)
            word = d.group(1) if d else CEC.get(name)
            if word:
                sender.press(word)
        p.wait()
        print("cec-client stopped – starting it again in 5 s", file=sys.stderr, flush=True)
        time.sleep(5)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8080/action",
                    help="PyTV's control address (default: the kiosk's own server)")
    ap.add_argument("--to", help="the screen's name (its link has ?remote=<name>)")
    ap.add_argument("--key", help="the remote key (setup page) – needed with --to "
                                  "on a public site")
    ap.add_argument("--input", action="append", default=[],
                    help="an input device to read (/dev/input/eventN), or 'auto' "
                         "for IR receivers (repeatable)")
    ap.add_argument("--grab", action="store_true",
                    help="take the device's presses for PyTV only")
    ap.add_argument("--cec", action="store_true", help="the TV's remote over HDMI-CEC")
    ap.add_argument("--cec-client", default="cec-client -t p -d 8",
                    help="command that prints CEC key presses")
    ap.add_argument("--list", action="store_true", help="list input devices and exit")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    if a.list:
        for p, name in input_devices():
            print(f"{p:22} {name}")
        return 0
    paths = []
    for p in a.input:
        paths += auto_inputs() if p == "auto" else [p]
    if not paths and not a.cec:
        sys.exit("Nothing to read: give --input auto (IR), --input /dev/input/eventN or --cec"
                 + ("" if a.input != ["auto"] else " – no IR receiver found (see --list)"))
    sender = Sender(a.url, a.to, a.key, a.quiet)
    threads = []
    for p in dict.fromkeys(paths):
        try:
            fd = os.open(p, os.O_RDONLY)
        except OSError as e:
            sys.exit(f"{p}: {e} – add yourself to the 'input' group, or run with sudo")
        print(f"reading {p}", flush=True)
        threads.append(threading.Thread(target=read_input, args=(p, fd, sender, a.grab), daemon=True))
    if a.cec:
        cmd = a.cec_client.split()
        if not shutil.which(cmd[0]):
            sys.exit(f"{cmd[0]} not found – sudo apt install cec-utils")
        print("reading the TV's remote (HDMI-CEC)", flush=True)
        threads.append(threading.Thread(target=read_cec, args=(sender, cmd), daemon=True))
    for t in threads:
        t.start()
    print(f"sending to {a.url}" + (f" (screen {a.to})" if a.to else ""), flush=True)
    try:
        while any(t.is_alive() for t in threads):
            select.select([], [], [], 1.0)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
