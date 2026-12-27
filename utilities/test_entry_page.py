#!/usr/bin/env python3
"""
test_entry_page.py – docs/entry_page.html, the example page that sends viewers
to one of several servers, in a browser with two stand-ins for servers.

    .venv/bin/python utilities/test_entry_page.py      Exit code 0 = all pass.
"""
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSS = "/web/player.css"
fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-400:]}]" if not ok else ""))
    fails += not ok


class Site:
    """state: up; down (its web server answers, the player behind it doesn't); stuck."""

    def __init__(self, page=None):
        self.state = "up"
        site = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?")[0]
                if site.state == "stuck":
                    time.sleep(3)
                body = page().encode() if page else b"body{}" if path == CSS else b"<p>player"
                self.send_response(502 if site.state == "down" else 200)
                self.send_header("Content-Type", "text/css" if path == CSS else "text/html")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


def main() -> int:
    with open(os.path.join(ROOT, "docs", "entry_page.html"), encoding="utf-8") as f:
        src = f.read()
    check("only placeholder servers in it", src.count("https://") == src.count(".example.org"), src.count("https://"))
    with open(os.path.join(ROOT, "web", "player.html"), encoding="utf-8") as f:
        check("what it asks for is what the player has", CSS in src and CSS in f.read() and os.path.isfile(ROOT + CSS))
    a, b = Site(), Site()
    html = (src.replace("https://tv1.example.org", a.url).replace("https://tv2.example.org", b.url)
            .replace("WAIT = 4000", "WAIT = 800").replace("AGAIN = 10000", "AGAIN = 700"))
    entry = Site(lambda: html)
    with sync_playwright() as p:
        br = p.chromium.launch()

        def visit(ctx, tail=""):
            g = ctx.new_page()
            g.goto(entry.url + "/" + tail, wait_until="commit")
            try:
                g.wait_for_url(lambda u: not u.startswith(entry.url), timeout=6000)
            except Exception:                    # noqa: BLE001 – it stayed
                pass
            url = g.url
            g.close()
            return url

        def new(tail=""):
            c = br.new_context()
            try:
                return visit(c, tail)
            finally:
                c.close()
        at = [new() for _ in range(24)]
        n = sum(u.startswith(a.url) for u in at)
        check("new viewers go to both", 3 <= n <= 21 and all(u.startswith((a.url, b.url)) for u in at), at)
        check("the channel in the link goes along", new("?ch=3&x=1#y").endswith("/?ch=3&x=1#y"))
        ctx = br.new_context()
        first = visit(ctx)
        check("a viewer comes back to the same one", all(visit(ctx) == first for _ in range(8)), first)
        mine, other = (a, b) if first.startswith(a.url) else (b, a)
        for state, what in (("down", "its player is down"), ("stuck", "it doesn't answer")):
            mine.state = state
            check(f"{what}: the other one", visit(ctx).startswith(other.url) and all(new().startswith(other.url) for _ in range(4)))
            mine.state = "up"
            visit(ctx)
            mine, other = other, mine            # (that is the one kept now)
        a.state = b.state = "down"
        g = ctx.new_page()
        g.goto(entry.url)
        g.wait_for_function("document.getElementById('say').textContent.includes('Trying again')", timeout=5000)
        check("none answers: it says so and stays", g.url.startswith(entry.url))
        b.state = "up"
        g.wait_for_url(b.url + "/**", timeout=5000)
        check("… and goes on once one does", True)
        br.close()
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
