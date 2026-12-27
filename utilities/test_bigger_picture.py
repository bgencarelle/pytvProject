#!/usr/bin/env python3
"""
test_bigger_picture.py – 480p first, 720p only on a computer that manages it,
however fast its line: the browser player in Chromium with computers made up
(the counts of dropped pictures, what the browser says of a size).

    .venv/bin/python utilities/test_bigger_picture.py      Exit code 0 = all pass.
"""
import contextlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from test_slow_computer import ROOT, SLOW, media

fails = 0
SAYS_NO = """navigator.mediaCapabilities.decodingInfo = async (c) => ({ supported: true, smooth: c.video.height <= 480, powerEfficient: false });"""
NO_COUNT = """HTMLVideoElement.prototype.getVideoPlaybackQuality = () => ({ totalVideoFrames: 0, droppedVideoFrames: 0 });"""
# every size seen, with when
WATCH = """() => { const t0 = performance.now(); window._sizes = [];
  setInterval(() => { if (typeof S === 'undefined' || !active.videoHeight || active._state !== 'playing') return;
    const h = active.videoHeight, l = window._sizes[window._sizes.length - 1];
    if (!l || l[1] !== h) window._sizes.push([Math.round((performance.now() - t0) / 100) / 10, h]); }, 50); }"""


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-700:]}]" if detail and (not ok or "-v" in sys.argv) else ""), flush=True)
    fails += not ok


def main() -> int:
    from playwright.sync_api import sync_playwright
    top = tempfile.mkdtemp(prefix="pytv-bigger-")
    proc = None
    try:
        mv = media(top)
        with socket.socket() as k:
            k.bind(("127.0.0.1", 0))
            port = k.getsockname()[1]
        proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "web_player.py"), "--host", "127.0.0.1", "--port", str(port), "--movies", mv],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            time.sleep(.25)
        with sync_playwright() as p:
            b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            for mse in ("1", "0"):
                print("piece by piece" if mse == "1" else "whole files")
                seen = {}
                for who, init in (("good", SLOW % "{}"), ("busy", SLOW % '{"480": 0.08}'), ("720 is too much", SLOW % '{"720": 0.5}'), ("says no", SAYS_NO), ("counts nothing", NO_COUNT)):
                    c = b.new_context(viewport={"width": 640, "height": 360}, screen={"width": 1920, "height": 1080})
                    page, logs = c.new_page(), []
                    page.on("pageerror", lambda e: check(f"no error on the page: {e}", False))
                    page.on("console", lambda m, logs=logs: logs.append(m.text))
                    page.add_init_script(init)
                    page.add_init_script(f"({WATCH})()")
                    page.goto(f"http://127.0.0.1:{port}/player?ch=1&debug&autostart&mse={mse}")
                    seen[who] = (c, page, logs)
                time.sleep(24)
                got = {w: (pg.evaluate("window._sizes"), [x for x in lg if any(k in x for k in ("computer", "dropped", "proven", "stalled", "slowly", "too slow", "stalls", "off by"))][-9:]) for w, (_, pg, lg) in seen.items()}
                for c, _, _ in seen.values():
                    c.close()
                sizes = {w: [h for _, h in g[0]] for w, g in got.items()}
                check("everyone starts at 480p", all(s and s[0] == 480 for s in sizes.values()), sizes)
                check("a good computer: 720p", sizes["good"] == [480, 720], got["good"])
                check("a browser that doesn't count pictures: 720p too", sizes["counts nothing"] == [480, 720], got["counts nothing"])
                check("one that drops pictures at 480p already: never tried at 720p", sizes["busy"] == [480], got["busy"])
                check("one whose browser says 720p isn't smooth: never tried", sizes["says no"] == [480], got["says no"])
                s = got["720 is too much"][0]
                check("one 720p is too much for: back at 480p within 9 s", [h for _, h in s][:3] == [480, 720, 480] and s[2][0] - s[1][0] < 9 and len(s) == 3, got["720 is too much"])
            b.close()
    finally:
        if proc:
            proc.terminate()
            proc.wait()
        shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
