#!/usr/bin/env python3
"""
test_status_page.py – the hidden page /status: a 404 for everyone but the
browser signed in to the setup page, and for that one who is watching which
channel – two real players, a channel change, one closed.

    .venv/bin/python utilities/test_status_page.py      Exit code 0 = all pass.
"""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import web_player  # noqa: E402

KEY = "k" * 32
fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if not ok else ""))
    fails += not ok


def main() -> int:
    from playwright.sync_api import sync_playwright
    web_player.SETUP_RUN = os.path.join(tempfile.mkdtemp(), "run")
    with open(web_player.SETUP_RUN, "w") as f:
        f.write(KEY)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    mgr = web_player.ChannelManager(os.path.join(ROOT, "test_movies"))
    threading.Thread(target=web_player.serve, args=(port, mgr, False, "127.0.0.1"), daemon=True).start()
    time.sleep(1)

    def get(path, cookie=""):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", path, headers={"Cookie": cookie} if cookie else {})
        r = c.getresponse()
        return r.status, r.read()

    nothing = get("/nothing-here")
    for path in ("/status", "/api/status", "/web/status.html"):
        check(f"{path} not signed in: the same 404 as a page that doesn't exist", get(path) == nothing)
    check("a wrong sign-in: 404", get("/api/status", "pytv_setup=" + "x" * 32)[0] == 404)
    signed = "pytv_setup=" + KEY
    check("signed in: the page", get("/status", signed)[0] == 200 and b"who is watching" in get("/status", signed)[1])
    status = lambda: json.loads(get("/api/status", signed)[1])  # noqa: E731
    check("nobody there", status()["players"] == [])

    def wait(want, secs=20):
        end = time.time() + secs
        while time.time() < end:
            now = [p["ch"] for p in status()["players"]]
            if now == want:
                return True, now
            time.sleep(0.3)
        return False, now

    base = f"http://127.0.0.1:{port}"
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        one, two = b.new_context().new_page(), b.new_context().new_page()
        one.goto(f"{base}/?ch=1")
        two.goto(f"{base}/?ch=2&remote=Hall")
        check("two players, channels 1 and 2", *wait(["1", "2"]))
        p = status()["players"]
        check("their names, and the screen's", p[0]["name"] == (mgr.channels[1].name or "Channel 1") and p[1]["screen"] == "hall", str(p))
        check("no addresses, no ids", set(p[0]) == {"ch", "name", "screen", "open_s", "on_s"})
        one.wait_for_timeout(1500)
        one.keyboard.press("ArrowRight")
        one.wait_for_timeout(2500)
        one.keyboard.press("ArrowRight")
        check("the first goes on to 3", *wait(["2", "3"]))
        check("connections counted", status()["connections"] >= 2, str(status()["connections"]))
        me = b.new_context()
        me.add_cookies([{"name": "pytv_setup", "value": KEY, "url": base}])
        page = me.new_page()
        page.goto(base + "/status")
        page.wait_for_function("document.querySelectorAll('#pls tr').length === 2", timeout=8000)
        check("the page says so", page.inner_text("#n") == "2 watching now", page.inner_text("#n"))
        two.close()
        gone = wait(["3"], 40)                      # (noticed at the next keep-alive, 15 s)
        check("the second closed: gone", *gone)
        b.close()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", "/api/events?id=z&ch=%3Cscript%3E")
    c.getresponse()
    time.sleep(0.3)
    check("a made-up channel is not repeated", any(x["ch"] == "?" and not x["name"] for x in status()["players"])
          and "script" not in json.dumps(status()))
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
