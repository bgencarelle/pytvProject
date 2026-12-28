#!/usr/bin/env python3
"""
test_backup.py – backup.sh, answered as by hand: settings out and in again
give the same channels; channels the backup doesn't have stay unless asked;
the library's links as they were; a backup from before channels.json; the
videos out and back.

    .venv/bin/python utilities/test_backup.py      Exit code 0 = all pass.
"""
import contextlib
import io
import json
import os
import pty
import select
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
import channels_file as cf  # noqa: E402
from channel_manager import ChannelManager, timeline_id  # noqa: E402
from channels_bed import channel, edit  # noqa: E402

SRC = os.path.join(ROOT, "test_movies", "chan_01")
CLIPS = [os.path.join(SRC, n) for n in sorted(os.listdir(SRC)) if n.endswith(".mp4")]
fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-700:]}]" if not ok else ""))
    fails += not ok


def run(movies, out, *answers):
    """backup.sh in a terminal of its own, these answers typed in."""
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp("bash", ["bash", os.path.join(ROOT, "backup.sh"), "--movies", movies, "--to", out])
    text, todo, end = "", list(answers), time.time() + 40
    while time.time() < end:
        if select.select([fd], [], [], 0.25)[0]:
            try:
                b = os.read(fd, 65536)
            except OSError:
                break
            if not b:
                break
            text += b.decode(errors="replace")
        elif todo and text.rstrip(" ").endswith(("]", ")", "?")):
            os.write(fd, (todo.pop(0) + "\n").encode())
            text += "\n"
    os.close(fd)
    return os.waitpid(pid, 0)[1], text.replace("\r", ""), todo


def ids(movies):
    with contextlib.redirect_stdout(io.StringIO()):
        cm = ChannelManager(movies, write=False)
    return {k: (timeline_id(c), [os.path.realpath(f) for f in c.files if f != "__PAUSE__"]) for k, c in [*cm.channels.items(), *cm.hidden.items()]}


def newest(out, start):
    return max((os.path.join(out, n) for n in os.listdir(out) if n.startswith(start)), key=os.path.getmtime)


def main() -> int:
    top = os.path.realpath(tempfile.mkdtemp(prefix="pytv-backup-"))
    try:
        lib, m, out = (os.path.join(top, x) for x in ("disk/films/talks", "movies", "backups"))
        os.makedirs(lib), os.makedirs(os.path.join(m, "fonts")), os.makedirs(os.path.join(m, "library", "own")), os.makedirs(os.path.join(m, "hidden", "old"))
        for n in ("a", "b", "unused"):
            shutil.copy(CLIPS[0], os.path.join(lib, n + ".mp4"))
        shutil.copy(CLIPS[1], os.path.join(m, "library", "own", "c.mp4"))
        for fp in (os.path.join(lib, "a.srt"), os.path.join(lib, "unused.srt"), os.path.join(m, "library", "own", "c.srt")):
            with open(fp, "w") as f:
                f.write("1\n00:00:00,000 --> 00:00:01,000\nhello\n")
        os.symlink(os.path.join(lib, "a.mp4"), os.path.join(m, "hidden", "old", "a.mp4"))        # a folder of before, still about
        for fp, text in ((os.path.join(m, "fonts", "x.ttf"), "font"), (os.path.join(m, "pytv.json"), '{"guide": {"on": true, "number": 9}}'), (os.path.join(top, "p.png"), "picture")):
            with open(fp, "w") as f:
                f.write(text)
        a, b, c = os.path.join(lib, "a.mp4"), os.path.join(lib, "b.mp4"), os.path.join(m, "library", "own", "c.mp4")
        channel(m, 1, a, b, c, name="One")
        channel(m, "~x", b, number=7)
        with edit(m) as s:
            s.get("1")["card"] = s.add_picture(os.path.join(top, "p.png"))
        was, pic = ids(m), cf.load(m).get("1")["card"]

        print("the settings, out")
        rc, text, _ = run(m, out, "1")
        t = newest(out, "pytv-settings-")
        names = subprocess.run(["tar", "-tzf", t], capture_output=True, text=True).stdout.split("\n")
        check("made", rc == 0 and "Done." in text, text)
        check("channels, card picture, fonts, the library's link", {"library/channels.json", f"library/cards/{pic}", "library/fonts/x.ttf", "library/library/talks", "pytv-links"} <= set(names), names)
        check("captions of what is played, not of the rest; no videos", f"outside{lib}/a.srt" in names and "library/library/own/c.srt" in names
              and not any("unused" in n or n.endswith("own/c.mp4") for n in names), names)
        check("not the folders of before, nor the versions of before", not any(n.startswith(("library/hidden/old/", "library/.channels")) for n in names), names)

        print("… and in again")
        channel(m, 1, b, name="Changed")
        channel(m, 5, a, name="Later")
        with open(os.path.join(m, "pytv.json"), "w") as f:
            f.write("{}")
        os.remove(os.path.join(m, "cards", pic)), os.remove(os.path.join(lib, "a.srt"))
        rc, text, left = run(m, out, "3", t, "3", "y", "n", "y")
        now = ids(m)
        check("only the channels: as they were", rc == 0 and not left and {k: now.get(k) for k in was} == was, text)
        check("one the backup doesn't have: named, asked, kept", "channel 5 (Later)" in text and now.get(5, ("", []))[1] == [a], text)
        check("its picture and the captions are back, the site's settings left alone", os.path.isfile(os.path.join(m, "cards", pic))
              and os.path.isfile(os.path.join(lib, "a.srt")) and open(os.path.join(m, "pytv.json")).read() == "{}")
        rc, text, left = run(m, out, "3", t, "2", "y")
        check("only the site's settings: the channels left alone", rc == 0 and ids(m) == now and "guide" in open(os.path.join(m, "pytv.json")).read(), text)
        rc, text, left = run(m, out, "3", t, "1", "y", "y")
        check("everything, and the other one cleared: its video stays", rc == 0 and not left and ids(m) == was and os.path.isfile(a), text)
        rc, text, left = run(m, out, "3", t, "1", "n")
        check("no: nothing changed", "Nothing changed" in text and ids(m) == was, text)

        print("on another computer")
        o = os.path.join(top, "other")
        os.makedirs(os.path.join(o, "library"))
        moved = os.path.join(top, "usb", "talks")
        os.makedirs(os.path.dirname(moved))
        os.rename(lib, moved)
        os.symlink(moved, os.path.join(o, "library", "talks"))         # the same videos, elsewhere
        rc, text, _ = run(o, out, "3", t, "1", "y", "n")
        got = ids(o)
        check("in step; its own link to the videos is kept", rc == 0 and {k: v[0] for k, v in got.items()} == {k: v[0] for k, v in was.items()}
              and got["x"][1] == [os.path.join(moved, "b.mp4")], (text, got))
        check("the video it doesn't have is named", "1 video(s) aren't on this computer" in text and "own/c.mp4" in text, text)
        os.rename(moved, lib)

        print("a backup from before channels.json")
        x = os.path.join(top, "x")
        os.makedirs(os.path.join(x, "library", "chan_03")), os.makedirs(os.path.join(x, "library", "hidden", "y"))
        L = {"chan_03/2 - a.mp4": a, "chan_03/10 - b.mp4": b, "hidden/y/c.mp4": "../../library/own/c.mp4"}
        for n, to in L.items():
            os.symlink(to, os.path.join(x, "library", n))
        with open(os.path.join(x, "pytv-links"), "w") as f:
            f.write("".join(f"{n}\0{to}\0" for n, to in L.items()))
        with open(os.path.join(x, "library", "chan_03", "card.png"), "w") as f:
            f.write("old picture")
        for n, d in (("chan_03/channel.json", {"name": "Three", "card": "card.png"}), ("hidden/y/channel.json", {"number": 4}),
                     ("chan_03/playlist.json", {"files": ["2 - a.mp4", "__PAUSE__", "10 - b.mp4"], "durations_us": [40_000_000, 5_000_000, 41_000_000], "cards": ["", "Classic", ""]}),
                     ("hidden/y/playlist.json", {"files": ["c.mp4"], "durations_us": [42_000_000], "cards": [""]})):
            with open(os.path.join(x, "library", n), "w") as f:
                json.dump(d, f)
        old = os.path.join(out, "pytv-settings-old.tar.gz")
        with tarfile.open(old, "w:gz") as tf:
            for n in ("library", "pytv-links"):
                tf.add(os.path.join(x, n), n)
        rc, text, left = run(m, out, "3", old, "3", "y", "y")
        s = cf.load(m)
        c3 = s.get("3") or {}
        check("its channels, in their order, with their lengths and cards", rc == 0 and [k for k, _ in s.items()] == ["3", "~y"]
              and [e.get("name", e.get("card")) for e in c3["play"]] == ["2 - a.mp4", "Classic", "10 - b.mp4"] and [s.length(e) if "file" in e else e["us"] for e in c3["play"]] == [40_000_000, 5_000_000, 41_000_000], (text, c3))
        check("every video leads where it did, the card picture too", ids(m)[3][1] == [a, b] and ids(m)["y"][1] == [c] and open(s.picture(c3["card"])).read() == "old picture", ids(m))
        check("no channel folder is made again", not os.path.exists(os.path.join(m, "chan_03")) and not os.path.exists(os.path.join(m, "hidden", "y")))
        rc, text, _ = run(m, out, "3", newest(out, "pytv-settings-before-import"), "1", "y", "y")
        check("and undone, from the one made first", rc == 0 and ids(m) == was, text)

        print("the videos")
        rc, text, _ = run(m, out, "2")
        v = newest(out, "pytv-videos-")
        names = set(subprocess.run(["tar", "-tf", v], capture_output=True, text=True).stdout.split())
        check("those that are played, no others", names == {f"outside{a}", f"outside{b}", "library/library/own/c.mp4"}, names)
        os.remove(a), os.remove(c)
        rc, text, _ = run(m, out, "4", v, "y")
        check("back where they were", ids(m) == was and os.path.isfile(a) and os.path.isfile(c), text)

        print("every night by itself")
        night, stub = os.path.join(top, "night"), os.path.join(top, "stub")
        units, calls = os.path.join(top, "units"), os.path.join(top, "calls")
        for d in (night, stub, units):
            os.makedirs(d)
        with open(os.path.join(stub, "systemctl"), "w") as f:
            f.write(f'#!/bin/sh\necho "$*" >> {calls}\n')
        os.chmod(os.path.join(stub, "systemctl"), 0o755)

        def alone(*args):
            p = subprocess.run(["bash", os.path.join(ROOT, "backup.sh"), "--movies", m, "--to", night, *args], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=40, env={**os.environ, "PYTV_UNITS": units, "PATH": f"{stub}:{os.environ['PATH']}"})
            return p.returncode, p.stdout + p.stderr
        host = subprocess.run(["hostname", "-s"], capture_output=True, text=True).stdout.strip()
        mine = f"pytv-settings-{host}-20200101-0000.tar.gz"
        for n in [mine] + [f"pytv-settings-nightly-{host}-202001{d:02d}-0330.tar.gz" for d in range(1, 17)]:
            open(os.path.join(night, n), "w").close()
        rc, text = alone("--settings-now")
        left = sorted(n for n in os.listdir(night) if "nightly" in n)
        check("no questions; the last 14 stay, the oldest go", rc == 0 and len(left) == 14 and left[0].endswith("20200104-0330.tar.gz"), (text, left))
        check("one made by hand is never deleted", os.path.exists(os.path.join(night, mine)))
        last = os.path.join(night, left[-1])
        got = subprocess.run(["tar", "-xzOf", last, "library/channels.json"], capture_output=True).stdout
        check("it has the channels as they are", got == open(os.path.join(m, "channels.json"), "rb").read() and not any("mp4" in x and not x.startswith("l") for x in
              subprocess.run(["tar", "-tvzf", last], capture_output=True, text=True).stdout.splitlines()), last)
        rc, text = alone("--nightly", "on")
        unit = open(os.path.join(units, "pytv-backup.service")).read()
        check("switched on: a timer, as the library's owner, this folder", rc == 0 and "enable --now pytv-backup.timer" in open(calls).read()
              and "--settings-now" in unit and f'--to "{night}"' in unit and "User=root" not in unit, (text, unit))
        rc, text = alone("--nightly", "off")
        check("and off: the timer is gone, the backups stay", rc == 0 and not os.listdir(units) and len(os.listdir(night)) == 15, text)

        print("channels.json damaged")
        with open(os.path.join(m, "channels.json"), "w") as f:
            f.write("{")
        rc, text = alone("--settings-now")
        check("at night: said, nothing deleted, no bad backup left", rc != 0 and "can't be read" in text and len(os.listdir(night)) == 15, text)
        rc, text, _ = run(m, out, "3", t, "3", "y")
        check("said, and a backup brings them back", rc == 0 and "channels can't be read" in text and ids(m) == was, text)
    finally:
        shutil.rmtree(top)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
