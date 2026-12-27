#!/usr/bin/env python3
"""
test_change_speed.py – how long a channel change takes in the browser player,
from the key to the clean picture, on a phone's line and on a slow one far
away (Chromium's own throttling), against a limit: a change to the player
that makes them slower fails here.  Also: a slow line is not taken for a
load that hangs (nothing is loaded twice), and the info panel says the time
a change really took.

    .venv/bin/python utilities/test_change_speed.py [-v]     Exit code 0 = all pass.

About a minute.  Alone: other work on the computer makes the changes slower.
"""
import contextlib
import io
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
# round trip ms, Mbit/s, then the limits in s: the median, the worst (the static alone is about 1.4)
LINES = {"a phone's line": (80, 10, 2.3, 3.2), "a slow line, far away": (150, 4, 2.7, 4.5)}
CHANNELS, CHANGES = 6, 7
SIZES = ((480, 854, 1100), (360, 640, 500), (180, 320, 200))
# a first visit where 480p, the start, is too much: Mbit/s, the most to the first picture, sizes that are right then
TOO_SLOW = ((1.2, 8, (360, 180)), (0.7, 10, (180,)))
WATCH = """() => { const t0 = performance.now(); window._w = { first: 0, still: 0, size: 0 }; let last = -1;
  setInterval(() => { if (typeof S === 'undefined' || S.phase !== 'normal') return;
    const on = active._state === 'playing' && active.classList.contains('on') && active.readyState >= 2, w = window._w;
    if (on && !w.first) w.first = (performance.now() - t0) / 1000;
    if (w.first) { if (on && active.currentTime !== last) { last = active.currentTime; w.size = active.videoHeight; } else w.still += .05; } }, 50); }"""
fails = 0
SHOWN = "S.phase === 'normal' && active._state === 'playing' && active.readyState >= 2 && !active.paused && active.classList.contains('on')"


def check(what: str, ok: bool, detail="") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-900:]}]" if detail and (not ok or "-v" in sys.argv) else ""), flush=True)
    fails += not ok


def media(top: str) -> str:
    """A video for each channel: 480p, about 1 Mbit/s, a piece a second, as web_copies.py makes them."""
    mv, lib = os.path.join(top, "movies"), os.path.join(top, "lib")
    os.makedirs(lib), os.makedirs(os.path.join(mv, ".web"))
    index = {}
    for h, w, kbps in SIZES:
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={w}x{h}:r=25:d=100,noise=alls=12:allf=t", "-f", "lavfi", "-i", "sine=300:d=100",
                        "-c:v", "libx264", "-preset", "ultrafast", "-b:v", f"{kbps - 100}k", "-maxrate", f"{int(kbps * 1.2)}k", "-bufsize", f"{kbps * 2}k", "-g", "25",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+frag_keyframe+delay_moov+default_base_moof+global_sidx",
                        os.path.join(top, f"{h}.mp4")], check=True)
    for n in range(1, CHANNELS + 1):
        os.makedirs(os.path.join(mv, f"chan_{n:02d}"))
        src = os.path.join(lib, f"{n}.mp4")
        shutil.copy(os.path.join(top, "480.mp4"), src)
        for h, _, _ in SIZES:
            shutil.copy(os.path.join(top, f"{h}.mp4"), os.path.join(mv, ".web", f"{n}-{h}.mp4"))
        os.symlink(src, os.path.join(mv, f"chan_{n:02d}", f"{n}.mp4"))
        st = os.stat(src)
        index[os.path.realpath(src)] = {"src": {"size": st.st_size, "mtime_ns": st.st_mtime_ns}, "orig": {"height": 1080, "kbps": 9000},
                                        "rungs": {str(h): {"file": f"{n}-{h}.mp4", "height": h, "kbps": kbps} for h, _, kbps in SIZES}}
    with open(os.path.join(mv, ".web", "index.json"), "w") as f:
        json.dump(index, f)
    with open(os.path.join(mv, "pytv.json"), "w") as f:
        json.dump({"max_quality": "720"}, f)
    from playlist_builder import build_all_playlists
    with contextlib.redirect_stdout(io.StringIO()):
        build_all_playlists(mv)
    return mv


def line(browser, name: str, base: str) -> None:
    rtt, mbit, median, worst = LINES[name]
    ctx = browser.new_context(viewport={"width": 640, "height": 360}, screen={"width": 1920, "height": 1080})
    page, logs = ctx.new_page(), []
    page.on("pageerror", lambda e: check(f"no error on the page: {e}", False))
    page.on("console", lambda m: logs.append(m.text))
    net = ctx.new_cdp_session(page)
    net.send("Network.enable")
    net.send("Network.emulateNetworkConditions", {"offline": False, "latency": rtt, "downloadThroughput": mbit * 125000, "uploadThroughput": mbit * 60000})
    page.goto(base + "/player?ch=1&debug&autostart")
    page.wait_for_function(SHOWN, timeout=30000)
    time.sleep(2)
    how = page.evaluate("[S.q, !!active._feed]")
    check(f"{name}: a copy, piece by piece, 480p", how[0] == "480" and how[1], how)
    took, said = [], []
    for i in range(CHANGES):
        # (not into the end of a clip: that waits for the next one)
        page.wait_for_function("() => { const c = chanOf(S.ch), [i, o] = locate(c, wallNow(), effRef()); return c.durations_us[i] - o > 12e6; }", timeout=20000)
        took.append(page.evaluate("""(to) => new Promise((done) => {
          const t = performance.now();
          act({ type: 'switch_channel', to });
          const f = () => (%s ? done((performance.now() - t) / 1000) : performance.now() - t > 15000 ? done(15) : requestAnimationFrame(f));
          f(); })""" % SHOWN, i % (CHANNELS - 1) + 2 if i < CHANNELS - 1 else i - CHANNELS + 2))
        page.wait_for_timeout(300)
        said.append(page.evaluate("S.changeSec || 0"))
        time.sleep((.5, 2, 1)[i % 3])
    ctx.close()
    show = " ".join(f"{t:.2f}" for t in took)
    check(f"{name}: a change takes {statistics.median(took):.1f} s (at most {median})", statistics.median(took) <= median, show)
    check(f"{name}: none over {worst} s", max(took) <= worst, show)
    again = [x for x in logs if "load again" in x or "no answer" in x]
    check(f"{name}: only slow, not stuck: nothing loaded twice", not again, again)
    check(f"{name}: the info panel says the time it took", all(abs(a - b) < .25 for a, b in zip(took, said)), (show, said))


def too_slow(browser, base: str) -> None:
    pages = []
    for mbit, first, right in TOO_SLOW:
        ctx = browser.new_context(viewport={"width": 640, "height": 360}, screen={"width": 1920, "height": 1080})
        page = ctx.new_page()
        net = ctx.new_cdp_session(page)
        net.send("Network.enable")
        net.send("Network.emulateNetworkConditions", {"offline": False, "latency": 100, "downloadThroughput": mbit * 125000, "uploadThroughput": mbit * 60000})
        page.add_init_script(f"({WATCH})()")     # (Chrome's own guess of the line hidden: nothing known, 480p)
        page.add_init_script("Object.defineProperty(Navigator.prototype, 'connection', { get: () => undefined })")
        page.goto(base + "/player?ch=1&debug&autostart", wait_until="commit")
        pages.append((mbit, first, right, ctx, page))
    time.sleep(22)
    for mbit, first, right, ctx, page in pages:
        w = page.evaluate("window._w")
        ctx.close()
        check(f"a first visit on {mbit} Mbit/s: a picture within {first} s", 0 < w["first"] <= first, w)
        check(f"… and soon a size that fits ({' or '.join(map(str, right))})", w["size"] in right, w)
        check("… hardly a stop", w["still"] < 3, w)


def main() -> int:
    from playwright.sync_api import sync_playwright
    top = tempfile.mkdtemp(prefix="pytv-speed-")
    proc = None
    try:
        mv = media(top)
        with socket.socket() as k:
            k.bind(("127.0.0.1", 0))
            port = k.getsockname()[1]
        proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "web_player.py"), "--movies", mv, "--host", "127.0.0.1", "--port", str(port)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            time.sleep(.25)
        with sync_playwright() as p:
            b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            for name in LINES:
                line(b, name, f"http://127.0.0.1:{port}")
            too_slow(b, f"http://127.0.0.1:{port}")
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
