#!/usr/bin/env python3
"""
audio_sync_test.py – measure how closely two PyTV players' *sound* lines up.

Two players play the same channel; player A's audio is routed to the left
channel and player B's to the right of a virtual PulseAudio sink, which is
recorded and cross-correlated window by window (audio_sync_analyze.py).
Works headless (VPS/CI).  Use noise-like test audio:

    python3 utilities/make_test_media.py --audio-sync      # → test_audio/
    python3 utilities/audio_sync_test.py local local       # two local players
    python3 utilities/audio_sync_test.py local browser --bias 20
    python3 utilities/audio_sync_test.py browser browser --channel 2
    python3 utilities/audio_sync_test.py local local --repo-a /old/checkout

A player is "local" (TVEmulator via bench.py, GStreamer → pulsesink) or
"browser" (web/player.js in headless Chromium via Playwright).

--bias is the browser's audio_bias_ms: the output latency Chromium hides
from currentTime on this audio stack (here ~20 ms; find yours by running
local-vs-browser with --bias 0 and reading the median).

Needs: pulseaudio + pulseaudio-utils (parec), gstreamer1.0-pulseaudio,
and for "browser": pip install playwright && playwright install chromium
(or --chromium /path/to/chrome).
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from audio_sync_analyze import analyse  # noqa: E402

PA_MODULES = [
    "module-native-protocol-unix auth-anonymous=1",
    "module-null-sink sink_name=pytv_mix rate=48000 channels=2 "
    "channel_map=front-left,front-right",
    "module-remap-sink sink_name=pytv_left master=pytv_mix channels=1 "
    "master_channel_map=front-left channel_map=mono remix=no",
    "module-remap-sink sink_name=pytv_right master=pytv_mix channels=1 "
    "master_channel_map=front-right channel_map=mono remix=no",
]


def ensure_pulse() -> None:
    """Start a private PulseAudio with the L/R sinks unless already there."""
    sinks = subprocess.run(["pactl", "list", "short", "sinks"],
                           capture_output=True, text=True).stdout
    if "pytv_left" in sinks:
        return
    if not sinks.strip() and subprocess.run(["pactl", "info"],
                                            capture_output=True).returncode != 0:
        subprocess.run(["pulseaudio", "-D", "--exit-idle-time=-1", "-n",
                        *(f"--load={m}" for m in PA_MODULES)], check=True)
    else:                                   # running server: add our sinks
        for m in PA_MODULES[1:]:
            name, *args = m.split()
            subprocess.run(["pactl", "load-module", name, *args], check=True)
    time.sleep(1)


def config_q() -> str:
    return os.environ.get("PYTV_LOCAL_QUALITY", "source")


def run_local(sink: str, repo: str, a, secs: float, quality: str | None = None,
              slave: str | None = None) -> subprocess.Popen:
    env = dict(os.environ, PULSE_SINK=sink, SDL_AUDIODRIVER="dummy")
    if quality:                         # what this player plays: "source", "480" …
        env["PYTV_LOCAL_QUALITY"] = quality
    if slave:                           # its audio sink's slave-method
        env["PYTV_AUDIO_SLAVE"] = slave
    return subprocess.Popen(
        [sys.executable, os.path.join(HERE, "bench.py"), "--repo", repo,
         "--movies", a.movies, "--seconds", str(secs), "--switch-every", "0",
         "--channel", str(a.channel), "--size", "640x360",
         "--audio-sink", "pulsesink"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run_browser(sink: str, a, secs: float) -> threading.Thread:
    def go():
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            b = pw.chromium.launch(
                executable_path=a.chromium or None,
                ignore_default_args=["--mute-audio"],
                args=["--autoplay-policy=no-user-gesture-required"],
                env=dict(os.environ, PULSE_SINK=sink))
            p = b.new_page(viewport={"width": 640, "height": 360})
            p.goto(f"http://localhost:{a.port}/player?ch={a.channel}"
                   f"&audio_bias_ms={a.bias}&steady={'1' if a.steady else '0'}")
            p.wait_for_timeout(secs * 1000)
            b.close()
    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("a", choices=["local", "browser"], help="player on the left")
    ap.add_argument("b", choices=["local", "browser"], help="player on the right")
    ap.add_argument("--movies", default=os.path.join(ROOT, "test_audio"))
    ap.add_argument("--channel", type=int, default=1)
    ap.add_argument("--seconds", type=float, default=40)
    ap.add_argument("--stagger", type=float, default=3,
                    help="start B this many seconds after A")
    ap.add_argument("--bias", type=float, default=0, help="browser audio_bias_ms")
    ap.add_argument("--steady", action="store_true",
                    help="browser in its default (public site) sync mode, not tight ?steady=0")
    ap.add_argument("--quality-a", help="player A's LOCAL_QUALITY (source, 480, 360 …; local only)")
    ap.add_argument("--quality-b", help="player B's LOCAL_QUALITY")
    ap.add_argument("--slave-a", choices=["skew", "resample", "none"], help="player A's audio slave-method (local only)")
    ap.add_argument("--slave-b", choices=["skew", "resample", "none"], help="player B's audio slave-method")
    ap.add_argument("--repo-a", default=ROOT)
    ap.add_argument("--repo-b", default=ROOT)
    ap.add_argument("--port", type=int, default=8097)
    ap.add_argument("--chromium", help="Chromium/Chrome executable")
    ap.add_argument("--keep", help="save the stereo recording (.raw) here")
    ap.add_argument("--csv", help="per-window offsets to this CSV")
    a = ap.parse_args()

    for tool in ("pulseaudio", "pactl", "parec"):
        if not shutil.which(tool):
            sys.exit(f"{tool} not found (apt install pulseaudio pulseaudio-utils)")
    a.movies = os.path.abspath(a.movies)
    if not os.path.isdir(a.movies):
        sys.exit(f"{a.movies} missing – run make_test_media.py --audio-sync")
    ensure_pulse()

    procs, threads = [], []
    if "browser" in (a.a, a.b):
        procs.append(subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "web_player.py"),
             "--port", str(a.port), "--movies", a.movies],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1.5)

    rec_path = a.keep or os.path.join(a.movies, ".audio_sync_rec.raw")
    rec = subprocess.Popen(["parec", "-d", "pytv_mix.monitor", "--format=s16le",
                            "--rate=48000", "--channels=2", "--raw"],
                           stdout=open(rec_path, "wb"))
    try:
        for i, (kind, sink, repo, q, sl) in enumerate(
                [(a.a, "pytv_left", a.repo_a, a.quality_a, a.slave_a),
                 (a.b, "pytv_right", a.repo_b, a.quality_b, a.slave_b)]):
            secs = a.seconds - i * a.stagger
            if kind == "local":
                procs.append(run_local(sink, repo, a, secs, q, sl))
            else:
                threads.append(run_browser(sink, a, secs))
            if i == 0:
                time.sleep(a.stagger)
        for p in procs[1:] if "browser" in (a.a, a.b) else procs:
            p.wait()
        for t in threads:
            t.join()
        time.sleep(1)
    finally:
        rec.send_signal(signal.SIGTERM)
        rec.wait()
        if "browser" in (a.a, a.b):
            procs[0].terminate()

    r = analyse(rec_path, csv=a.csv)
    if not a.keep:
        os.remove(rec_path)
    print(f"{a.a} (left) vs {a.b} (right), channel {a.channel}"
          f"{f', browser bias {a.bias} ms' if 'browser' in (a.a, a.b) else ''}"
          f"{f', quality {a.quality_a or config_q()} vs {a.quality_b or config_q()}' if a.quality_a or a.quality_b else ''}"
          "  [+ = right is later]")
    for k, v in r.items():
        print(f"  {k:16s} {v}")
    return 0 if r.get("matched") else 1


if __name__ == "__main__":
    sys.exit(main())
