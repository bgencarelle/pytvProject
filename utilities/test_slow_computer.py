#!/usr/bin/env python3
"""
test_slow_computer.py – a computer that drops pictures at 720p, though its
line is good: the browser player goes to 480p in the clip that is playing,
in step and without a stop, and starts there the next time; one that is no
smoother at any size gets its 720p back; a size fixed in the link stays, and
so does a computer that keeps up (the browser's own counts).  In Chromium (copies played whole)
and Firefox (piece by piece); the dropped pictures are made up.

    python3 utilities/test_slow_computer.py

Needs playwright with Chromium and Firefox.  Exit code 0 = all pass.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
fails = 0
SIZES = {720: 1280, 480: 854, 360: 640}

# the counts of a slow computer: *share* of the pictures dropped, by the picture's height
SLOW = """(() => { const share = %s, of = new WeakMap();
  HTMLVideoElement.prototype.getVideoPlaybackQuality = function () {
    const c = of.get(this) || { t: this.currentTime, n: 0, d: 0 }, n = Math.max(0, this.currentTime - c.t) * 25;
    c.t = this.currentTime; c.n += n; c.d += n * (share[this.videoHeight] || 0); of.set(this, c);
    return { totalVideoFrames: Math.round(c.n), droppedVideoFrames: Math.round(c.d) }; }; })();"""
# the picture on screen, how far off the schedule, and every moment it stood still
STATE = """() => { const [i, off] = locate(chanOf(S.ch), wallNow(), effRef());
  return { q: S.q, h: active.videoHeight, state: active._state, err: active.currentTime - off / 1e6, still: window._still || 0, since: wallNow() - active._startWall,
           lag: stGet('pytv.qlag'), shown: shownSize() }; }"""
STILL = """() => { let last = -1, at = performance.now(); window._still = 0;
  const f = () => { const t = active.currentTime, n = performance.now();
    if (t !== last) { last = t; at = n; } else window._still = Math.max(window._still, (n - at) / 1000);
    requestAnimationFrame(f); }; f(); }"""


def check(what: str, ok: bool, detail="") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail and not ok else ""), flush=True)
    fails += not ok


def media(top: str) -> str:
    mv, lib = os.path.join(top, "movies"), os.path.join(top, "lib")
    for d in (lib, os.path.join(mv, "chan_01"), os.path.join(mv, ".web")):
        os.makedirs(d)
    src = os.path.join(lib, "a.mp4")
    enc = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "40", "-g", "50", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "48k", "-shortest"]
    for h, w in SIZES.items():
        # (a minute, 30 times over: its end hardly ever comes in the middle of a check)
        one = os.path.join(top, f"{h}.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s={w}x{h}:r=25:d=60", "-f", "lavfi", "-i", "sine=300:d=60", *enc, one], check=True)
        subprocess.run(["ffmpeg", "-v", "error", "-stream_loop", "29", "-i", one, "-c", "copy",
                        "-movflags", "+frag_keyframe+delay_moov+default_base_moof+global_sidx", os.path.join(mv, ".web", f"a-{h}.mp4")], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-i", os.path.join(mv, ".web", "a-720.mp4"), "-c", "copy", "-movflags", "+faststart", src], check=True)
    os.symlink(src, os.path.join(mv, "chan_01", "a.mp4"))
    real, st = os.path.realpath(src), os.stat(src)
    with open(os.path.join(mv, ".web", "index.json"), "w") as f:
        json.dump({real: {"src": {"size": st.st_size, "mtime_ns": st.st_mtime_ns}, "orig": {"height": 1080, "kbps": 9000},
                          "rungs": {str(h): {"file": f"a-{h}.mp4", "height": h, "kbps": h} for h in SIZES}}}, f)
    with open(os.path.join(mv, "pytv.json"), "w") as f:
        json.dump({"max_quality": "720"}, f)
    from playlist_builder import build_all_playlists
    with contextlib.redirect_stdout(io.StringIO()):
        build_all_playlists(mv)
    return mv


def until(page, what, secs: float) -> dict:
    end = time.time() + secs
    while True:
        s = page.evaluate(STATE)
        if what(s) or time.time() > end:
            return s
        time.sleep(.5)


def run(browser, name: str, base: str) -> None:
    print(name)

    def visit(ctx, logs, more=""):
        page = ctx.new_page()
        page.on("pageerror", lambda e: check(f"no error on the page: {e}", False))
        page.on("console", lambda m: logs.append(m.text))
        page.goto(base + "/player?ch=1&debug=1" + more)
        page.wait_for_function("() => S.started && active._state === 'playing' && active.videoHeight", timeout=30000)
        return page
    proved = "if (!localStorage.getItem('pytv.qgood')) localStorage.setItem('pytv.qgood', `720@${Date.now()}`);"

    # the second computer meanwhile, in a window of its own: its three sizes take a minute
    logs2: list = []
    ctx2 = browser.new_context(viewport={"width": 640, "height": 360}, screen={"width": 1920, "height": 1080})
    ctx2.add_init_script(proved + SLOW % '{"720": 0.5, "480": 0.5, "360": 0.5}')
    page2 = visit(ctx2, logs2)
    kept = []
    for what, init, more in (("fixed in the link (?q=720): stays, however many are dropped", SLOW % '{"720": 0.6}', "&q=720"),
                             ("a computer that keeps up: stays at 720p", "", "")):
        c = browser.new_context(viewport={"width": 640, "height": 360}, screen={"width": 1920, "height": 1080})
        c.add_init_script(proved + init)
        kept.append((what, c, visit(c, [], more), time.time()))

    logs: list = []
    ctx = browser.new_context(viewport={"width": 640, "height": 360}, screen={"width": 1920, "height": 1080})
    ctx.add_init_script(proved + SLOW % '{"720": 0.5}')
    page = visit(ctx, logs)
    s = page.evaluate(STATE)
    check("starts at 720p, its line is good", s["h"] == 720, s)
    # (its start settled: the first seconds of any visit are corrected with a stop or two)
    s = until(page, lambda s: s["state"] == "playing" and abs(s["err"]) < .05 and s["since"] > 3, 15)
    page.evaluate(STILL)
    s = until(page, lambda s: s["h"] == 480, 45)
    check("half the pictures dropped: 480p, in the same clip", s["h"] == 480 and s["q"] == "480", (s, logs[-8:]))
    time.sleep(3)
    s = page.evaluate(STATE)
    check("in step, and it never stood still for long", abs(s["err"]) < .08 and s["still"] < .5, s)
    s = until(page, lambda s: s["h"] != 480, 14)
    check("smooth now: it stays there", s["h"] == 480 and s["q"] == "480", (s, logs[-8:]))
    for what, c, p, since in kept:
        time.sleep(max(0, 25 - (time.time() - since)))
        k = p.evaluate(STATE)
        check(what, k["h"] == 720 and k["q"] == "720" and not k["lag"], k)
        c.close()
    page.close()
    page = visit(ctx, logs)
    check("the next visit starts at 480p", page.evaluate(STATE)["h"] == 480, page.evaluate(STATE))
    ctx.close()

    s = until(page2, lambda s: (s["lag"] or "").startswith("off"), 60)
    s = until(page2, lambda s: s["h"] == 720, 30)
    check("no smoother at any size: 480p, 360p, then 720p again", s["h"] == 720 and s["q"] == "720" and "→ 360" in " ".join(logs2), (s, logs2[-8:]))
    ctx2.close()


def main() -> int:
    from playwright.sync_api import sync_playwright
    top = tempfile.mkdtemp(prefix="pytv-slow-")
    proc = None
    try:
        mv = media(top)
        with socket.socket() as k:
            k.bind(("127.0.0.1", 0))
            port = k.getsockname()[1]
        proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "web_player.py"), "--host", "127.0.0.1", "--port", str(port), "--movies", mv],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base = f"http://127.0.0.1:{port}"
        for _ in range(100):
            with contextlib.suppress(OSError):
                urllib.request.urlopen(base + "/api/time", timeout=1)
                break
            time.sleep(.1)
        with sync_playwright() as pw:
            for kind, opts in ((pw.chromium, {"args": ["--autoplay-policy=no-user-gesture-required"]}),
                               (pw.firefox, {"firefox_user_prefs": {"media.autoplay.default": 0, "media.autoplay.blocking_policy": 0}})):
                if len(sys.argv) > 1 and kind.name not in sys.argv[1:]:
                    continue
                b = kind.launch(**opts)
                run(b, kind.name, base)
                b.close()
    finally:
        if proc:
            proc.terminate()
            proc.wait()
        shutil.rmtree(top, ignore_errors=True)
    print("\nPASS" if not fails else f"\n{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
