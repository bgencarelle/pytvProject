"""
traffic.py – who is connecting: one line a minute in traffic.log (none
while nobody is there), so a flood of connections, or a full server, shows.

    2026-12-24 17:05  open 34 (peak 51 of 1000)  refused 0  visitors 17  pages 4  requests 420 (video 96, errors 3)  812 MB
    2026-12-24 17:05  ! 203.0.113.x: 64 connections at once, 1200 requests

"!" lines: one visitor (address) with HEAVY_CONNS connections at once or
HEAVY_REQS requests in the minute.  Often a school or an office behind one
address; the shortened address finds the full one in nginx's own log.  No
other address is written.  Kept to MAX_BYTES, plus one older file (.1).
"""
from __future__ import annotations

import os
import threading
import time

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "traffic.log")
MAX_BYTES = 5 << 20
EVERY = 60                 # s
HEAVY_CONNS, HEAVY_REQS = 30, 600
VIDEO = ("/media/", "/hls/")
MAX_VISITORS = 20000       # addresses counted in one minute at most (a flood can't fill the memory)


def visitor(h) -> str:
    """The address behind a request: nginx's word for it (X-Real-IP) only
    when the request comes from this machine, else the connection's own."""
    ip = h.client_address[0]
    if ip in ("127.0.0.1", "::1"):
        ip = h.headers.get("X-Real-IP", ip).strip()[:45]
    return ip


def shortened(ip: str) -> str:
    if ip.count(".") == 3 and ":" not in ip:
        out = ip.rsplit(".", 1)[0] + ".x"
    else:
        out = ":".join(ip.split(":")[:3]) + "::x"
    return "".join(c for c in out if c in "0123456789abcdefABCDEF.:x")


class Tally:
    def __init__(self, cap: int, log: str = LOG) -> None:
        self.cap, self.log = cap, log
        self.lock = threading.Lock()
        self.open = self.peak = 0
        self.now: dict[str, int] = {}              # address → requests under way
        self._zero()

    def _zero(self) -> None:
        self.refused = self.reqs = self.video = self.pages = self.errors = self.bytes = 0
        self.peak = self.open
        self.seen = {ip: [n, 0] for ip, n in self.now.items()}   # address → [most at once, requests]

    # ── the server's side (CappedThreads) ──
    def connected(self) -> None:
        with self.lock:
            self.open += 1
            self.peak = max(self.peak, self.open)

    def closed(self) -> None:
        with self.lock:
            self.open -= 1

    def full(self) -> None:
        with self.lock:
            self.refused += 1

    # ── a request's side ──
    def begin(self, ip: str, path: str) -> None:
        with self.lock:
            self.reqs += 1
            self.video += path.startswith(VIDEO)
            self.pages += path == "/player"
            n = self.now[ip] = self.now.get(ip, 0) + 1
            s = self.seen.get(ip)
            if s:
                s[0] = max(s[0], n)
                s[1] += 1
            elif len(self.seen) < MAX_VISITORS:
                self.seen[ip] = [n, 1]

    def end(self, ip: str, path: str, status: int, sent: int) -> None:
        with self.lock:
            self.errors += status >= 400
            if path.startswith(VIDEO):
                self.bytes += sent
            n = self.now.get(ip, 1) - 1
            if n > 0:
                self.now[ip] = n
            else:
                self.now.pop(ip, None)

    def lines(self) -> list[str]:
        """The minute that ends now (nothing: nobody was there); counted
        afresh from here."""
        with self.lock:
            quiet = not (self.seen or self.refused or self.peak)
            at = time.strftime("%Y-%m-%d %H:%M")
            out = [] if quiet else [
                f"{at}  open {self.open} (peak {self.peak} of {self.cap})  refused {self.refused}  "
                f"visitors {len(self.seen)}  pages {self.pages}  requests {self.reqs} "
                f"(video {self.video}, errors {self.errors})  {self.bytes / 1e6:.0f} MB"]
            heavy = sorted(((n, r, ip) for ip, (n, r) in self.seen.items()
                            if n >= HEAVY_CONNS or r >= HEAVY_REQS), reverse=True)
            out += [f"{at}  ! {shortened(ip)}: {n} connections at once, {r} requests" for n, r, ip in heavy[:5]]
            self._zero()
        return out

    def write(self) -> None:
        out = self.lines()
        if not out:
            return
        try:
            if os.path.exists(self.log) and os.path.getsize(self.log) > MAX_BYTES:
                os.replace(self.log, self.log + ".1")
            with open(self.log, "a", encoding="utf-8") as f:
                f.write("\n".join(out) + "\n")
        except OSError:
            pass                                   # a full disk is no reason to stop playing

    def run(self) -> None:
        while True:
            time.sleep(EVERY)
            self.write()
