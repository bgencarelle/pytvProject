#!/usr/bin/env python3
"""
test_traffic_log.py – the web player's connection log (traffic.py): what a
minute's line says, against a real server with room for 8 connections.

    python3 utilities/test_traffic_log.py      Exit code 0 = all pass.
"""
import http.client
import os
import socket
import sys
import tempfile
import threading
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import traffic  # noqa: E402
import web_player  # noqa: E402

fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if not ok else ""))
    fails += not ok


def main() -> int:
    t = tempfile.mkdtemp()
    os.makedirs(os.path.join(t, "chan_01"))
    src = os.path.join(ROOT, "test_movies", "chan_02")
    clip = sorted(n for n in os.listdir(src) if n.endswith(".mp4"))[0]
    os.symlink(os.path.join(src, clip), os.path.join(t, "chan_01", clip))
    made = []
    real = traffic.Tally
    traffic.Tally = lambda cap: made.append(real(cap, os.path.join(t, "traffic.log"))) or made[-1]
    web_player.CappedThreads.max_connections = 8
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    mgr = web_player.ChannelManager(t)
    threading.Thread(target=web_player.serve, args=(port, mgr, False, "127.0.0.1"), daemon=True).start()
    time.sleep(1)
    tally = made[0]

    def get(path, ip="198.51.100.7", conn=None, **h):
        c = conn or http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", path, headers={"X-Real-IP": ip, **h})
        r = c.getresponse()
        return r.status, r.read()
    tally.lines()
    check("nobody there: no line", tally.lines() == [])
    get("/player")
    get("/player", ip="198.51.100.8")
    n = len(get(f"/media/1/{clip}", Range="bytes=100-50099")[1])
    get("/nothing-here")
    time.sleep(0.3)
    check("bytes of video counted", n == tally.bytes == 50000, (n, tally.bytes))
    ln = tally.lines()
    check("one line: 2 visitors, 2 pages, 4 requests, 1 video, 1 error", len(ln) == 1 and "visitors 2 " in ln[0]
          and "pages 2 " in ln[0] and "requests 4 (video 1, errors 1)" in ln[0] and "refused 0" in ln[0], ln)
    check("no address in it", "198.51" not in " ".join(ln))

    held = [socket.create_connection(("127.0.0.1", port)) for _ in range(12)]     # connected, saying nothing
    time.sleep(0.5)
    ln = tally.lines()
    check("full: 8 open, 4 refused", "open 8 (peak 8 of 8)  refused 4" in ln[0], ln)
    for s in held:
        s.close()
    time.sleep(0.5)
    check("gone again: 0 open", tally.open == 0, tally.open)

    traffic.HEAVY_REQS = 20
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    for _ in range(25):
        get("/api/time", ip="203.0.113.77", conn=c)
    c.close()
    ln = tally.lines()
    check("one busy address: its own line, shortened", any("! 203.0.113.x: 1 connections at once, 25 requests" in x for x in ln)
          and "203.0.113.77" not in " ".join(ln), ln)
    check("IPv6 shortened", traffic.shortened("2001:db8:1:2:3::9") == "2001:db8:1::x")
    check("no line breaks from a made-up address", "\n" not in traffic.shortened("evil\nline 1.2.3.4"))
    out = types.SimpleNamespace(client_address=("192.0.2.5", 1), headers={"X-Real-IP": "1.1.1.1"})
    check("X-Real-IP believed only from this machine", traffic.visitor(out) == "192.0.2.5")

    get("/api/time")
    tally.write()
    traffic.MAX_BYTES = 10
    get("/api/time")
    tally.write()
    check("written, and put aside when it is long", sorted(x for x in os.listdir(t) if "traffic" in x)
          == ["traffic.log", "traffic.log.1"])
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
