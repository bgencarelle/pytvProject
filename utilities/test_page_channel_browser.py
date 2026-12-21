#!/usr/bin/env python3
"""
test_page_channel_browser.py – a web page channel in the browser player,
in headless Chromium: tuned to from a video channel it loads behind the
static and appears when ready; the page shows (a screenshot is checked
for a picture); keys still change channel (focus never goes into it);
leaving removes it and closes its connections; a link to it opens it; the
Guide and Today list it, its words its address.

    python3 utilities/test_page_channel_browser.py                    # https://gencarelle.fun/
    python3 utilities/test_page_channel_browser.py --url https://… --shots /tmp/shots

Needs playwright with Chromium (pip install playwright; playwright install
chromium) and the network (it opens the page).  Exit code 0 = all pass.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def lit(png: bytes) -> float:
    """The part of a screenshot that isn't (near) black."""
    from PIL import Image
    hist = Image.open(io.BytesIO(png)).convert("L").histogram()
    return sum(hist[25:]) / sum(hist)


def until(page, js: str, secs: float) -> float | None:
    """Seconds until *js* is true in the page, or None."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        if page.evaluate(js):
            return time.monotonic() - t0
        page.wait_for_timeout(50)
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="https://gencarelle.fun/")
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--shots", help="keep the screenshots in this folder")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright

    t = tempfile.mkdtemp()
    shots = a.shots or t
    os.makedirs(shots, exist_ok=True)
    movies = os.path.join(t, "movies")
    os.makedirs(os.path.join(movies, "chan_01"))
    src = os.path.join(ROOT, "test_movies", "chan_03")
    for n in os.listdir(src):
        if n.endswith(".mp4"):
            os.symlink(os.path.join(src, n), os.path.join(movies, "chan_01", n))
    shutil.copy(os.path.join(ROOT, "test_movies", "static_video.mp4"), movies)
    with open(os.path.join(movies, "pytv.json"), "w") as f:
        json.dump({"pages": [{"number": 2, "name": "Live page", "url": a.url}],
                   "guide": {"on": True, "number": 9}, "today": {"on": True, "number": 8}}, f)
    from playlist_builder import build_all_playlists
    with contextlib.redirect_stdout(io.StringIO()):
        build_all_playlists(movies)

    server = subprocess.Popen([sys.executable, os.path.join(ROOT, "web_player.py"), "--host", "127.0.0.1",
                               "--port", str(a.port), "--movies", movies],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{a.port}"
    host = urllib.parse.urlsplit(a.url).hostname
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/time", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        sched = json.load(urllib.request.urlopen(base + "/api/schedule"))
        check("the server sends channel 2 as the page", (sched["channels"].get("2") or {}).get("page", {}).get("url") == a.url)

        with sync_playwright() as pw:
            b = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            page = b.new_page(viewport={"width": 640, "height": 480})
            errors, feeds = [], {}
            page.on("pageerror", lambda e: errors.append(str(e)))
            # the page's own requests (its stream): when they start and end
            page.on("request", lambda r: feeds.setdefault(r.url, {"start": time.monotonic()})
                    if urllib.parse.urlsplit(r.url).hostname == host else None)
            for ev in ("requestfinished", "requestfailed"):
                page.on(ev, lambda r: feeds.get(r.url, {}).setdefault("end", time.monotonic()))

            print("tuning in from a video channel")
            page.goto(base + "/player?ch=1")
            started = until(page, "S.started && S.phase === 'normal' && S.ch === 1", 15)
            check("channel 1 plays", started is not None)
            page.wait_for_timeout(1500)
            page.keyboard.press("ArrowUp")
            t0 = time.monotonic()
            page.wait_for_timeout(100)
            during = page.evaluate("""() => ({phase: S.phase, next: S.nextCh,
                frame: document.querySelector('#page iframe')?.src || null,
                shown: document.getElementById('page').classList.contains('on')})""")
            check("the static plays while the page loads behind it",
                  during["phase"] == "static" and during["next"] == 2 and during["frame"] == a.url and not during["shown"],
                  json.dumps(during))
            shown = until(page, "S.phase === 'normal' && S.ch === 2 && document.getElementById('page').classList.contains('on')", 15)
            check("the page appears when ready, the static gone", shown is not None,
                  f"{(time.monotonic() - t0):.1f} s" if shown is not None else "never")
            print(f"    (key → page on screen: {time.monotonic() - t0:.2f} s)")
            page.wait_for_timeout(3000)
            png = page.screenshot()
            with open(os.path.join(shots, "page_channel.png"), "wb") as f:
                f.write(png)
            amount = lit(png)
            check("a picture on screen (not black)", amount > 0.05, f"{amount:.0%} of the screen lit")
            st = page.evaluate("""() => ({busy: document.getElementById('wait').classList.contains('on'),
                focus: document.activeElement && document.activeElement.tagName,
                frames: document.querySelectorAll('#page iframe').length,
                sandbox: document.querySelector('#page iframe')?.getAttribute('sandbox')})""")
            check("no tuning sign", not st["busy"])
            check("focus stays with the player", st["focus"] != "IFRAME", str(st["focus"]))
            check("one iframe, sandboxed", st["frames"] == 1 and st["sandbox"] == "allow-scripts allow-same-origin")
            check("its stream is open", any("end" not in v for v in feeds.values()), str(list(feeds)[:4]))
            page.keyboard.press("i")
            page.wait_for_timeout(300)
            info = page.evaluate("document.getElementById('info').textContent")
            check("i: says it is a live page", "LIVE PAGE" in info and a.url in info, info[:120])
            page.keyboard.press("i")

            print("leaving")
            left_at = time.monotonic()
            page.keyboard.press("ArrowDown")
            back = until(page, "S.phase === 'normal' && S.ch === 1", 15)
            check("a key changes channel away from the page", back is not None)
            gone = page.evaluate("document.querySelectorAll('#page iframe').length === 0 && "
                                 "!document.getElementById('page').classList.contains('on')")
            check("the page is removed", gone)
            page.wait_for_timeout(1500)
            open_ = [u for u, v in feeds.items() if "end" not in v]
            check("its connections closed (a stream's viewer slot is freed)", not open_, str(open_[:3]))
            ended = [v["end"] - left_at for v in feeds.values() if v.get("end", 0) >= left_at]
            if ended:
                print(f"    (closed {max(ended):.2f} s after the key)")
            png = page.screenshot()
            with open(os.path.join(shots, "back_to_video.png"), "wb") as f:
                f.write(png)

            print("a link to the page channel")
            p2 = b.new_page(viewport={"width": 640, "height": 480})
            p2.on("pageerror", lambda e: errors.append(str(e)))
            p2.goto(base + "/player?ch=2")
            shown = until(p2, "S.started && S.ch === 2 && document.getElementById('page').classList.contains('on')", 20)
            check("opens straight on the page", shown is not None)
            p2.wait_for_timeout(2500)
            png = p2.screenshot()
            with open(os.path.join(shots, "page_channel_link.png"), "wb") as f:
                f.write(png)
            check("… with its picture", lit(png) > 0.05, f"{lit(png):.0%} lit")
            print("in the guides")
            addr = (urllib.parse.urlsplit(a.url).netloc + urllib.parse.urlsplit(a.url).path).rstrip("/")
            for ch, what in ((9, "Guide"), (8, "Today")):
                p2.goto(base + f"/player?ch={ch}")
                shown = until(p2, f"S.started && S.ch === {ch} && document.getElementById('guide').innerText.includes({json.dumps(addr)})", 15)
                text = p2.evaluate("document.getElementById('guide').innerText")
                check(f"{what}: the page channel, its address as its words", shown is not None, text[:160].replace("\n", " | "))
                png = p2.screenshot()
                with open(os.path.join(shots, f"{what.lower()}.png"), "wb") as f:
                    f.write(png)
                if what == "Today":
                    check("Today: no made-up start time, LIVE", "LIVE " + addr in text.replace("\n", " "),
                          text[:200].replace("\n", " | "))
            rows = p2.evaluate("guideRows().map(r => [r.num, r.name, r.live, r.chan.listing[0]])")
            check("its row: number, name, live", ["02", "Live page", True, addr] in rows, str(rows))
            check("no script errors in the player", not errors, "; ".join(errors[:3]))
            b.close()
    finally:
        server.terminate()
        server.wait()
        shutil.rmtree(t)
    if a.shots:
        print(f"screenshots in {shots}")
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
