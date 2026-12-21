#!/usr/bin/env python3
"""
test_page_channel_glass.py – a web page channel is behind glass: nothing a
viewer does reaches the page, and nothing the page does reaches the viewer.

Plays a deliberately unruly page (from another origin, served here: no
network needed) in headless Chromium.  The page has a text box and a
button, counts every click, key, scroll and touch it gets, keeps trying to
take the focus, plays sound (allowed: as if clicked), and tries to open a
window, go full screen and send the player elsewhere.  Then clicks, double-clicks, a long press,
scrolling and typing on it – and checks the page got none of it, the
player kept every key, and none of its tries worked.

    python3 utilities/test_page_channel_glass.py

Needs playwright with Chromium.  Exit code 0 = all pass.
"""
from __future__ import annotations

import contextlib
import functools
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
fails = 0

UNRULY = """<!doctype html><html><body style="margin:0;background:#c33;height:300vh">
<input id="box" style="font-size:40px;width:90%"><button id="btn" style="font-size:40px">press</button>
<audio id="snd" loop src="snd.wav"></audio>
<script>
window.got = {click: 0, key: 0, wheel: 0, scroll: 0, touch: 0, pointer: 0, focus: 0};
for (const [ev, k] of [['click','click'],['dblclick','click'],['keydown','key'],['wheel','wheel'],
                       ['scroll','scroll'],['touchstart','touch'],['pointerdown','pointer'],['focus','focus']])
  addEventListener(ev, () => got[k]++, true);
window.tries = {};
const tryIt = (name, f) => { try { const r = f(); tries[name] = 'ran';
  if (r && r.then) r.then(() => tries[name] = 'worked', (e) => tries[name] = 'refused: ' + e.name); }
  catch (e) { tries[name] = 'refused: ' + e.name; } };
setInterval(() => { window.focus(); document.getElementById('box').focus(); }, 100);
tryIt('sound', () => document.getElementById('snd').play());
const ac = new AudioContext();
setTimeout(() => { tries.audioctx = ac.state; }, 500);
tryIt('popup', () => { const w = window.open('about:blank'); tries.popup_window = !!w; });
tryIt('fullscreen', () => document.documentElement.requestFullscreen());
setTimeout(() => tryIt('leave', () => { top.location = 'about:blank#taken'; }), 300);
</script></body></html>"""


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def until(page, js: str, secs: float) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        if page.evaluate(js):
            return True
        page.wait_for_timeout(50)
    return False


def main() -> int:
    from playwright.sync_api import sync_playwright
    t = tempfile.mkdtemp()
    site = os.path.join(t, "site")
    os.makedirs(site)
    with open(os.path.join(site, "index.html"), "w") as f:
        f.write(UNRULY)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=2",
                    os.path.join(site, "snd.wav")], check=True)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        type("Quiet", (http.server.SimpleHTTPRequestHandler,), {"log_message": lambda *a: None}), directory=site))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    page_url = f"http://127.0.0.1:{srv.server_address[1]}/"

    m = os.path.join(t, "movies")
    os.makedirs(os.path.join(m, "chan_01"))
    src = os.path.join(ROOT, "test_movies", "chan_03")
    for n in os.listdir(src):
        if n.endswith(".mp4"):
            os.symlink(os.path.join(src, n), os.path.join(m, "chan_01", n))
    shutil.copy(os.path.join(ROOT, "test_movies", "static_video.mp4"), m)
    with open(os.path.join(m, "pytv.json"), "w") as f:
        json.dump({"pages": [{"number": 2, "name": "Unruly", "url": page_url}]}, f)
    from playlist_builder import build_all_playlists
    with contextlib.redirect_stdout(io.StringIO()):
        build_all_playlists(m)
    port = 8097
    player = subprocess.Popen([sys.executable, os.path.join(ROOT, "web_player.py"), "--host", "127.0.0.1",
                               "--port", str(port), "--movies", m],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/time", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        with sync_playwright() as pw:
            # a normal browser: sound needs a tap first (the viewer's tap on the
            # start screen is the player's, not the page's)
            b = pw.chromium.launch()
            ctx = b.new_context(viewport={"width": 640, "height": 480}, has_touch=True)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/player?ch=2")
            page.wait_for_timeout(1500)
            if not page.evaluate("S.started"):
                page.mouse.click(320, 240)             # the start screen
            check("the page is on", until(page, "S.started && S.ch === 2 && document.getElementById('page').classList.contains('on')", 20))
            page.wait_for_timeout(1000)
            frame = next((fr for fr in page.frames if fr.url.startswith(page_url)), None)
            check("its frame is there", frame is not None, str([fr.url for fr in page.frames]))
            if frame is None:
                return 1
            check("before the viewer's first tap: silent (the browser allows no sound yet)",
                  frame.evaluate("document.getElementById('snd').paused"))
            page.keyboard.press("Shift")               # the first key: sound on
            page.wait_for_timeout(1500)                # the page starts again, with sound
            frame = next(fr for fr in page.frames if fr.url.startswith(page_url))
            check("… after it: the page started again, still on screen",
                  page.evaluate("document.getElementById('page').classList.contains('on')"))

            print("the viewer → the page")
            top = page.evaluate("(() => { const e = document.elementFromPoint(320, 240); return e.className || e.tagName; })()")
            check("what's under a tap: the glass", top == "glass", top)
            page.mouse.click(320, 60)
            page.mouse.dblclick(200, 60)
            page.mouse.move(320, 240)
            page.mouse.down()
            page.wait_for_timeout(900)                 # a long press
            page.mouse.up()
            page.mouse.wheel(0, 600)
            page.touchscreen.tap(300, 300)
            page.keyboard.type("hello")
            page.wait_for_timeout(500)
            got = frame.evaluate("got")
            check("no click, key, scroll, touch reached it",
                  all(got[k] == 0 for k in ("click", "key", "wheel", "scroll", "touch", "pointer")), json.dumps(got))
            check("its text box is empty", frame.evaluate("document.getElementById('box').value") == "")
            check("nothing selected", page.evaluate("String(getSelection())") == "")

            print("the page → the viewer")
            focus = page.evaluate("document.activeElement.tagName")
            check("focus stays with the player (it keeps trying to take it)", focus != "IFRAME", focus)
            tries = frame.evaluate("tries")
            check("sound plays, as if clicked (its <audio>)", not frame.evaluate("document.getElementById('snd').paused")
                  and tries.get("sound") == "worked", str(tries.get("sound")))
            check("… and its Web Audio runs", tries.get("audioctx") == "running", str(tries.get("audioctx")))
            check("no window opened", len(ctx.pages) == 1 and not tries.get("popup_window"), str(tries.get("popup")))
            check("no full screen", page.evaluate("!document.fullscreenElement")
                  and frame.evaluate("!document.fullscreenElement"), str(tries.get("fullscreen")))
            check("the player not sent elsewhere", page.url.startswith(base + "/player"), page.url)

            print("the player keeps its keys")
            page.keyboard.press("i")
            page.wait_for_timeout(300)
            check("i: the info panel", "LIVE PAGE" in page.evaluate("document.getElementById('info').textContent"))
            page.keyboard.press("i")
            page.keyboard.press("ArrowDown")
            check("down: channel 1", until(page, "S.phase === 'normal' && S.ch === 1", 15))
            check("no script errors in the player", not errors, "; ".join(errors[:3]))
            b.close()

            print("a kiosk (sound without a tap)")
            b = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            kp = b.new_page(viewport={"width": 640, "height": 480})
            kp.goto(base + "/player?ch=2")
            until(kp, "S.started && S.ch === 2 && document.getElementById('page').classList.contains('on')", 20)
            kp.wait_for_timeout(1000)
            kf = next((fr for fr in kp.frames if fr.url.startswith(page_url)), None)
            check("its sound plays at once", kf is not None and not kf.evaluate("document.getElementById('snd').paused")
                  and kf.evaluate("tries.audioctx") == "running", str(kf and kf.evaluate("tries")))
            b.close()
    finally:
        player.terminate()
        player.wait()
        srv.shutdown()
        shutil.rmtree(t)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
