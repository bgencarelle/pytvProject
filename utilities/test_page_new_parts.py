#!/usr/bin/env python3
"""
test_page_new_parts.py – the setup page in a browser: only the two fonts to
pick (and the TV's for the channel number), an empty channel turned into a
hold channel and saved, a kiosk's password made, shown once and withdrawn;
every tab opens without an error.

    .venv/bin/python utilities/test_page_new_parts.py      Exit code 0 = all pass.
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import configure  # noqa: E402
import kiosks  # noqa: E402

fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[:400]}]" if not ok else ""))
    fails += not ok


def main() -> int:
    top = tempfile.mkdtemp(prefix="pytv-page-")
    mov = os.path.join(top, "movies")
    for d in ("chan_01", "chan_02", "sounds"):
        os.makedirs(os.path.join(mov, d))
    for n in ("a.mp4", "b.mp4"):
        with open(os.path.join(mov, "chan_01", n), "wb") as f:
            f.write(b"x")
    with open(os.path.join(mov, "sounds", "song.wav"), "wb") as f:
        f.write(b"RIFF")
    with open(os.path.join(mov, "chan_02", "channel.json"), "w") as f:
        json.dump({"hold": True, "name": "Attic"}, f)
    kiosks.FILE = os.path.join(top, ".kiosks.json")
    configure.RUN_FILE = os.path.join(top, ".run")            # not this folder's own
    configure.stored_token = lambda new=False: "t" * 24
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # (the page's server wants the main thread: the browser goes beside it)
    def go():
        try:
            time.sleep(1)
            browser(port)
        except Exception as e:      # noqa: BLE001
            check("the browser got through", False, e)
        shutil.rmtree(top, ignore_errors=True)
        print("PASS" if not fails else f"{fails} FAILED")
        sys.stdout.flush()
        os._exit(1 if fails else 0)
    threading.Thread(target=go, daemon=True).start()
    configure.serve(configure.Library(mov, [], stay=True), "127.0.0.1", port, 0)
    return 1


def browser(port: int) -> None:
    from playwright.sync_api import sync_playwright
    shots = os.environ.get("SHOTS")
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1200, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)[:200]))
        page.on("dialog", lambda d: d.accept())
        page.goto(f"http://127.0.0.1:{port}/?t=" + "t" * 24)
        page.wait_for_function("typeof S !== 'undefined' && S.ch !== undefined && Object.keys(S.plan || {}).length > 0")
        print("fonts")
        two = ["Century Schoolbook", "Century Schoolbook Bold"]
        page.click("#tabchlook")
        page.wait_for_timeout(300)
        lists = page.evaluate("[...document.querySelectorAll('select[title=Font]')].filter(s => s.offsetParent).map(s => [...s.options].map(o => o.textContent))")
        check("a channel's looks: the two, the channel number also the TV's", {len(x) for x in lists} == {2, 3} and all(
            x[-2:] == two for x in lists) and [x[0] for x in lists if len(x) == 3] == ["TV channel font"], lists)
        for tab in ("#tablook", "#tabcards"):
            page.click(tab)
            page.wait_for_timeout(300)
            lists = page.evaluate("[...document.querySelectorAll('select[title=Font]')].filter(s => s.offsetParent).map(s => [...s.options].map(o => o.textContent))")
            check(f"{tab[4:]}: only the two", lists and all(x == two for x in lists), lists)

        print("a channel without videos on purpose")
        page.click("#tabch")
        page.evaluate("S.ch = '2'; render()")
        box = page.locator("#entries input[type=checkbox]")
        check("shown, and ticked", box.count() == 1 and box.is_checked())
        if shots:
            page.screenshot(path=os.path.join(shots, "holdrow.png"))
        page.select_option("#entries select", "Missing video")
        page.evaluate("S.plan['1'] = S.plan['1']")
        body = page.evaluate("planBody()")
        check("another card for it is what gets saved", body["settings"]["2"]["hold"] == "Missing video" and body["settings"]["1"]["hold"] == "", body["settings"]["2"].get("hold"))
        box.uncheck()
        check("unticked: no longer one", page.evaluate("planBody().settings['2'].hold") == "")
        page.evaluate("S.cardSel = 'Hold'; showTab('cards')")
        page.wait_for_timeout(200)
        page.evaluate("tplOf('Hold').sound = 'song.wav'; renderCards()")
        check("its song repeats, unless unticked", page.evaluate("[...document.querySelectorAll('#cardsTab label')].filter(l => l.textContent.trim() === 'repeat').map(l => l.querySelector('input').checked)") == [True])

        print("kiosks")
        page.click("#tabwatch")
        page.wait_for_function("document.querySelector('#kiosks').innerText.includes('None yet')")
        page.fill("#kname", "foyer")
        page.click("#kadd")
        page.wait_for_selector("#kpass code")
        pw = page.inner_text("#kpass code >> nth=0")
        check("a password, and what to run there", kiosks.who("Basic " + __import__("base64").b64encode(f"foyer:{pw}".encode()).decode()) == "foyer"
              and "bash get_updates.sh" in page.inner_text("#kpass") and pw not in page.inner_text("#kpass code >> nth=1"), page.inner_text("#kpass"))
        if shots:
            page.screenshot(path=os.path.join(shots, "kiosks.png"), full_page=True)
        got = page.evaluate("api('api/kiosks')")
        check("asked again, the page gets no password", pw not in json.dumps(got) and [k["name"] for k in got["kiosks"]] == ["foyer"], got)
        page.click("#kiosks button[title^='Its password']")
        page.wait_for_function("document.querySelector('#kiosks').innerText.includes('None yet')")
        check("withdrawn", kiosks.load() == [])
        check("no error in the page", not errors, errors)
        b.close()


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
