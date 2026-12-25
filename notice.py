"""
notice.py – a message in the middle of every screen ("Service going down at
22:00"), written on the setup page, over whatever plays, until its time is up
or it is taken down.  It lives in movies/notice.json; the browser player's
server (web_player.py) and the local player (app.py) look at it every 2 s.  A
local player on another machine asks the website: config.NOTICE_URL.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request

FILE = "notice.json"
LOOK = {"size": 7.0, "color": "#fbde15", "box_color": "#000000", "box_alpha": 0.8}
TEXT_MAX, LINES_MAX = 300, 6


def normalize(d) -> dict | None:
    """The message {text, until, size, color, box_color, box_alpha}; None: no text."""
    if not isinstance(d, dict) or not isinstance(d.get("text"), str):
        return None
    lines = [" ".join(ln.split()) for ln in d["text"].strip().split("\n")][:LINES_MAX]
    text = "\n".join(lines)[:TEXT_MAX].strip()
    if not text:
        return None

    def num(k, lo, hi, default):
        try:
            v = float(d.get(k, default))
        except (TypeError, ValueError):
            return default
        return min(hi, max(lo, v)) if v == v else default
    out = {"text": text, "until": num("until", 0.0, 1e11, 0.0),        # 0: until taken down
           "size": num("size", 3.0, 15.0, LOOK["size"]), "box_alpha": num("box_alpha", 0.0, 1.0, LOOK["box_alpha"])}
    for k in ("color", "box_color"):
        v = d.get(k)
        out[k] = v if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v) else LOOK[k]
    return out


def on_now(d, now: float | None = None) -> dict | None:
    """*d* normalized, if it is to be shown now."""
    n = normalize(d)
    return n if n and (not n["until"] or (now or time.time()) < n["until"]) else None


def load(root: str) -> dict | None:
    try:
        with open(os.path.join(root, FILE), encoding="utf-8") as f:
            return normalize(json.load(f))
    except (OSError, ValueError):
        return None


def save(root: str, d) -> dict | None:
    """Put up *d*; None: take the message down (its words stay for the next time)."""
    n = normalize(d) if d else load(root)
    if n is None:
        return None
    if not d:
        n["until"] = 1.0                  # long past
    fp = os.path.join(root, FILE)
    with open(fp + ".tmp", "w", encoding="utf-8") as f:
        json.dump(n, f, ensure_ascii=False)
    os.replace(fp + ".tmp", fp)
    return n


class Watch:
    """The message now, for a player: the machine's own file, looked at every
    2 s, and the website's (*url*), asked every 30 s beside the player."""

    def __init__(self, root: str, url: str = "") -> None:
        self.root, self._m, self._own, self._site, self._next = root, None, None, None, 0.0
        if url:
            threading.Thread(target=self._ask, args=(url,), daemon=True).start()

    def _ask(self, url: str) -> None:
        url = url.rstrip("/") + "/api/schedule?notice"
        while True:
            try:
                with urllib.request.urlopen(url, timeout=10) as r:
                    self._site = normalize(json.loads(r.read(20000)).get("notice"))
            except Exception:             # noqa: BLE001 – no network: the last one, until its time is up
                pass
            time.sleep(30)

    def now(self) -> dict | None:
        t = time.monotonic()
        if t >= self._next:
            self._next = t + 2
            try:
                m = os.stat(os.path.join(self.root, FILE)).st_mtime_ns
            except OSError:
                m = None
            if m != self._m:
                self._m, self._own = m, load(self.root)
        for d in (self._own, self._site):
            if d and (not d["until"] or time.time() < d["until"]):
                return d
        return None
