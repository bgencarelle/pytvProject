#!/usr/bin/env python3
"""
test_hidden_channels_browser.py – hidden channels, unlocked by their link,
in headless Chromium:

  * a viewer who hasn't opened it can't reach it – not by up/down, not by
    typing its number, not by ?ch=<number>;
  * its link (?ch=<name>) plays it, and from then on (a reload, later
    visits) that browser finds it at its number in up/down, by number and
    in the guide; a channel without a number only by its link;
  * another browser (one that never opened it) still can't;
  * the setup page hides a channel and shows it again (its checkbox, Save).

    python3 utilities/test_hidden_channels_browser.py

Needs playwright with Chromium.  Exit code 0 = all pass.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
fails = 0
VIDS = sorted(n for n in os.listdir(os.path.join(ROOT, "test_movies", "chan_02")) if n.endswith(".mp4"))


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def chan(movies: str, d: str, settings: dict | None = None) -> None:
    p = os.path.join(movies, *d.split("/"))
    os.makedirs(p, exist_ok=True)
    for v in VIDS:
        os.symlink(os.path.join(ROOT, "test_movies", "chan_02", v), os.path.join(p, v))
    if settings:
        with open(os.path.join(p, "channel.json"), "w") as f:
            json.dump(settings, f)


def until(page, js: str, secs: float) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        if page.evaluate(js):
            return True
        page.wait_for_timeout(50)
    return False


def tuned(page, ch: int, secs: float = 12) -> bool:
    return until(page, f"S.started && S.phase === 'normal' && S.ch === {ch}", secs)


def main() -> int:
    from playwright.sync_api import sync_playwright
    t = tempfile.mkdtemp()
    m = os.path.join(t, "movies")
    chan(m, "chan_01")
    chan(m, "chan_02")
    chan(m, "hidden/secret", {"number": 5, "name": "Secret"})
    chan(m, "hidden/legacy")
    shutil.copy(os.path.join(ROOT, "test_movies", "static_video.mp4"), m)
    with open(os.path.join(m, "pytv.json"), "w") as f:
        json.dump({"guide": {"on": True, "number": 9},
                   # a hidden web page (any page that loads: the player's own stylesheet)
                   "pages": [{"number": 6, "name": "Hidden page", "url": "http://127.0.0.1:8098/web/player.css",
                              "hidden": True, "link": "peek"}]}, f)
    from playlist_builder import build_all_playlists
    with contextlib.redirect_stdout(io.StringIO()):
        build_all_playlists(m)
    port, cport = 8098, 8198
    procs = [subprocess.Popen([sys.executable, os.path.join(ROOT, "web_player.py"), "--host", "127.0.0.1",
                               "--port", str(port), "--movies", m],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/time", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        with sync_playwright() as pw:
            b = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            ctx = b.new_context(viewport={"width": 640, "height": 480})
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            print("not opened yet")
            page.goto(base + "/player?ch=1")
            check("plays channel 1", tuned(page, 1))
            check("up/down: 1, 2 and the guide – not 5", page.evaluate("chanList()") == [1, 2, 9],
                  str(page.evaluate("chanList()")))
            page.keyboard.type("5")
            page.wait_for_timeout(1700)
            check("typing 5: no channel", page.evaluate("S.ch") == 1 and "No channel 5" in
                  page.evaluate("document.getElementById('toast').textContent"))
            page.goto(base + "/player?ch=5")
            check("?ch=5: not it (the first channel instead)", tuned(page, 1))

            print("opened by its link")
            page.goto(base + "/player?ch=secret")
            check("?ch=secret plays it, at 5", tuned(page, 5))
            check("the address keeps its name (a reload, a bookmark)", "ch=secret" in page.url, page.url)
            check("remembered in this browser",
                  "secret" in page.evaluate("JSON.parse(localStorage.getItem('pytv.seenHidden') || '[]')"))

            print("from then on")
            page.goto(base + "/player?ch=1")
            check("a later visit: 5 in up/down", tuned(page, 1) and page.evaluate("chanList()") == [1, 2, 5, 9],
                  str(page.evaluate("chanList()")))
            page.keyboard.press("ArrowUp")
            check("up: 2", tuned(page, 2))
            page.keyboard.press("ArrowUp")
            check("up: 5, the hidden one", tuned(page, 5))
            check("its badge shows its number", "05" in page.evaluate("document.getElementById('badge').textContent"),
                  page.evaluate("document.getElementById('badge').textContent"))
            page.keyboard.press("ArrowUp")
            check("up: the guide", tuned(page, 9))
            rows = page.evaluate("guideRows().map(r => [r.num, r.hidden])")
            check("the guide lists it", ["05", True] in rows, str(rows))
            page.keyboard.type("5")
            check("typing 5 now: it", tuned(page, 5, 6))

            print("without a number")
            page.goto(base + "/player?ch=legacy")
            check("its link plays it", until(page, "S.started && S.phase === 'normal' && chanOf(S.ch)?.label === 'legacy'", 12))
            check("… not in up/down", -1 not in page.evaluate("chanList()") and 5 in page.evaluate("chanList()"))

            print("a hidden web page")
            page.goto(base + "/player?ch=1")
            check("not opened: not at 6", tuned(page, 1) and 6 not in page.evaluate("chanList()"))
            page.goto(base + "/player?ch=peek")
            check("?ch=peek: the page, at 6", until(page, "S.started && S.phase === 'normal' && S.ch === 6 && "
                                                    "document.getElementById('page').classList.contains('on')", 15))
            page.goto(base + "/player?ch=1")
            check("from then on: 6 in up/down", tuned(page, 1) and page.evaluate("chanList()") == [1, 2, 5, 6, 9],
                  str(page.evaluate("chanList()")))
            page.keyboard.type("6")
            check("… and by its number", until(page, "S.phase === 'normal' && S.ch === 6", 8))
            check("… and in the guide", ["06", True] in page.evaluate("guideRows().map(r => [r.num, r.hidden])"))

            print("another browser")
            other = b.new_context(viewport={"width": 640, "height": 480}).new_page()
            other.goto(base + "/player?ch=1")
            check("never opened it: not there", tuned(other, 1) and other.evaluate("chanList()") == [1, 2, 9],
                  str(other.evaluate("chanList()")))
            check("no script errors", not errors, "; ".join(errors[:3]))

            print("the setup page: hide, show again")
            procs.append(subprocess.Popen([sys.executable, os.path.join(ROOT, "configure.py"), "--movies", m,
                                           "--port", str(cport), "--library-only"],
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                          env=dict(os.environ, PYTHONUNBUFFERED="1")))
            url, t0 = None, time.monotonic()
            while not url and time.monotonic() - t0 < 20:
                mm = re.search(rf"(http://127\.0\.0\.1:{cport}/\S*)", procs[-1].stdout.readline() or "")
                url = mm and mm.group(1)
            cp = ctx.new_page()
            cp.on("pageerror", lambda e: errors.append("setup: " + str(e)))
            cp.on("dialog", lambda d: d.accept("tucked-away") if d.type == "prompt" else d.accept())
            cp.goto(url)
            cp.wait_for_timeout(2500)
            check("the hidden one without a number got one (unsaved)",
                  cp.evaluate("settingsOf('~legacy').number") is not None and cp.evaluate("S.dirty"))
            cp.evaluate("S.ch = '2'; render()")
            cp.wait_for_timeout(200)
            cp.evaluate("document.querySelector('#chbar input[type=checkbox]').click()")
            cp.wait_for_timeout(200)
            check("hide channel 2: it is ~tucked-away, number 2",
                  cp.evaluate("'~tucked-away' in S.plan && !('2' in S.plan) && settingsOf('~tucked-away').number === 2"))

            def save():
                cp.evaluate("[...document.querySelectorAll('button')].find(b => /^save/i.test(b.textContent.trim())).click()")
                return until(cp, "!S.dirty", 30)
            check("Save", save())
            hd = os.path.join(m, "hidden", "tucked-away")
            check("… its folder is hidden/tucked-away, number 2",
                  os.path.isdir(hd) and not os.path.exists(os.path.join(m, "chan_02"))
                  and json.load(open(os.path.join(hd, "channel.json"))).get("number") == 2)
            check("… and the numbered-less one's number saved",
                  json.load(open(os.path.join(m, "hidden", "legacy", "channel.json"))).get("number") is not None)
            other.goto(base + "/player?ch=1")
            check("a viewer who never opened it: 2 is gone", tuned(other, 1) and 2 not in other.evaluate("chanList()"),
                  str(other.evaluate("chanList()")))
            cp.wait_for_timeout(1000)
            cp.evaluate("S.ch = '~tucked-away'; render()")
            cp.wait_for_timeout(200)
            cp.evaluate("document.querySelector('#chbar input[type=checkbox]').click()")
            cp.wait_for_timeout(200)
            check("show it again: channel 2", cp.evaluate("'2' in S.plan && !('~tucked-away' in S.plan)"))
            check("Save", save())
            check("… chan_02 again", os.path.isdir(os.path.join(m, "chan_02")) and not os.path.exists(hd))
            other.goto(base + "/player?ch=1")
            check("… everyone's again", tuned(other, 1) and 2 in other.evaluate("chanList()"))
            print("the setup page: web page channels on the Channels tab")
            cp.evaluate("showTab('ch')")
            cp.wait_for_timeout(300)
            check("the hidden page is listed there, hidden, with its link",
                  cp.evaluate("[...document.querySelectorAll('#pageset input')].some(i => i.value === 'peek')"))
            cp.evaluate("document.getElementById('addpage').click()")
            cp.wait_for_timeout(200)
            box = cp.query_selector_all("#pageset input[placeholder='gencarelle.fun']")[-1]
            box.fill("gencarelle.fun/ascii")
            box.dispatch_event("change")
            cp.wait_for_timeout(200)
            check("a bare domain gets https://", cp.evaluate("S.pages[S.pages.length - 1].url") == "https://gencarelle.fun/ascii",
                  cp.evaluate("S.pages[S.pages.length - 1].url"))
            check("… a free number", cp.evaluate("S.pages[S.pages.length - 1].number") not in (1, 2, 5, 6, 9))
            cp.evaluate("[...document.querySelectorAll('#pageset input[type=checkbox]')].pop().click()")
            cp.wait_for_timeout(200)
            check("hidden: a link name made for it", cp.evaluate("S.pages[S.pages.length - 1].link") == "gencarelle-fun",
                  str(cp.evaluate("S.pages[S.pages.length - 1]")))
            check("Save", save())
            pages = json.load(open(os.path.join(m, "pytv.json"))).get("pages", [])
            check("saved: hidden, its link, https://", any(p.get("url") == "https://gencarelle.fun/ascii" and p.get("hidden")
                                                       and p.get("link") == "gencarelle-fun" for p in pages), str(pages))
            cp.evaluate("showTab('look')")
            check("not on the site tab any more", cp.evaluate("document.querySelectorAll('#pageset').length") == 1
                  and not cp.evaluate("document.getElementById('pageset').offsetParent"))
            check("no script errors (setup page too)", not errors, "; ".join(errors[:3]))
            b.close()
    finally:
        for p in procs:
            p.terminate()
            p.wait()
        shutil.rmtree(t)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
