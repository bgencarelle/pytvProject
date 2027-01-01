#!/usr/bin/env python3
"""
test_lost_page.py – a page address that isn't here sends a browser to the
guide's channel; what programs and bots ask for stays a 404.

    .venv/bin/python utilities/test_lost_page.py      Exit code 0 = all pass.
"""
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import http.client  # noqa: E402
import json  # noqa: E402
import socket  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import web_player  # noqa: E402

HTML = "text/html,application/xhtml+xml,*/*;q=0.8"


def main() -> int:
    bad = 0

    def check(what, ok, detail=""):
        nonlocal bad
        bad += not ok
        print(("  ok    " if ok else "  FAIL  ") + what + ("" if ok else f"  [{detail}]"))

    m = tempfile.mkdtemp()
    os.mkdir(os.path.join(m, "chan_01"))
    with open(os.path.join(m, "pytv.json"), "w") as f:
        json.dump({"guide": {"on": True, "number": 99}}, f)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    threading.Thread(target=web_player.serve, daemon=True,
                     args=(port, web_player.ChannelManager(m), False, "127.0.0.1")).start()
    time.sleep(1)

    def get(path, accept=HTML, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request(method, path, headers={"Accept": accept})
        r = c.getresponse()
        r.read()
        return r.status, r.getheader("Location")

    for path in ("/nonsense", "/channel/7", "/Player", "/caf%C3%A9?x=1", "/status"):
        check(f"{path}: the guide", get(path) == (302, "/?ch=99"), get(path))
    check("HEAD too", get("/nonsense", method="HEAD") == (302, "/?ch=99"))
    for path in ("/", "/player", "/?ch=99"):
        check(f"{path}: the player, as before", get(path) == (200, None), get(path))
    for path in ("/wp-login.php", "/.env", "/%2eenv", "//evil.example/x", "/api/nope", "/media/9/x.mp4", "/web/nope.js",
                 "/fonts/x.ttf", "/admin", "/phpMyAdmin/", "/cgi-bin/luci", "/actuator/health", "/setup", "/x/../y"):
        check(f"{path}: 404", get(path) == (404, None), get(path))
    check("not a browser's page visit: 404", get("/nonsense", "*/*") == (404, None))
    none = SimpleNamespace(guide_numbers=lambda: {5: "today"})
    check("no guide: the front page", web_player.lost_page(SimpleNamespace(headers={"Accept": HTML}), none, "/x") == "/")
    print("PASS" if not bad else f"{bad} failed")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
