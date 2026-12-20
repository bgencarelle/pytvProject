"""
guide_model.py – what the guide channels show, without drawing it: the
local player's copy of web/guide_model.js, line for line.

Which videos fall where, how much time the Guide shows, its columns,
which row is in the box, how far the roll has gone, the heights; for
Today the day's hours, each channel's runs, the page and the roll.  The
browser draws it as HTML (web/player.js), the local player with Pillow
(local_guide.py).  utilities/test_guide_conformance.py runs this and the
JS on the same schedule and fails on any difference: change one, change
the other.

A channel here is a dict shaped as in /api/schedule (chan_view() makes
one from a Channel): files (None = a card), names, listing, day_listing,
durations_us, start_us, total_us, shift_us.  Times are epoch seconds;
days and hours are this machine's local time (as the browser's Date).

JS's numbers are doubles throughout: the same sums in the same order
here, Math.round as floor(x + 0.5), % on doubles as fmod, toFixed(1) as
fixed1() – so the results are the very same numbers, not near them.
"""
from __future__ import annotations

import datetime as _dt
import math
import os
from decimal import ROUND_HALF_UP, Decimal

SLOTS = [60, 120, 300, 600, 900, 1200, 1800, 3600]        # time columns, s
NICE_MIN = [5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240]   # "fit" spans, min
PICK_S = 8          # the box shows each row in turn, this long
ROW_S = 3           # the Guide's roll: a row every 3 s
DAY_PAGE_S = 20     # Today: columns turn over every 20 s
DAY_ENTRY_S = 2.5   # Today's roll: an entry every 2.5 s
DAY_HOLD_S = 4      # … after holding still this long on tuning in


def _jround(x: float) -> int:
    """Math.round: halves go up (Python's round() goes to even)."""
    return math.floor(x + 0.5)


def fixed1(x: float) -> float:
    """x as JS's x.toFixed(1) gives it, as a number: the nearest tenth of
    the double's exact value, a tie to the larger."""
    return float(Decimal(x).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


# ── the channels ─────────────────────────────────────────────────────────
def chan_view(chan, sentinel: str) -> dict:
    """A Channel as the guides need it – the schedule's shape (web_player
    _chan_json): a card is None, a video its file name."""
    files = [None if fp == sentinel else fp for fp in chan.files]
    return {
        "files": files,
        "names": [None if fp is None else os.path.basename(os.path.realpath(fp)) for fp in files],
        "listing": [x or None for x in chan.listing] if chan.listing else None,
        "day_listing": ([x or None for x in chan.day_listing]
                        if chan.day_listing and chan.day_listing is not chan.listing else None),
        "durations_us": chan.durations_us, "start_us": chan.start_us,
        "total_us": chan.total_us, "shift_us": chan.shift_us,
    }


# ── THE scheduling rule – ChannelManager.locate() on a channel dict ──────
def locate(chan: dict, now: float, ref: float) -> tuple[int, int]:
    rel = (int((now - ref) * 1000000) + (chan.get("shift_us") or 0)) % chan["total_us"]
    st = chan["start_us"]
    lo, hi = 0, len(st)                        # bisect_right
    while lo < hi:
        m = (lo + hi) >> 1
        if rel < st[m]:
            hi = m
        else:
            lo = m + 1
    idx = max(0, lo - 1)
    return idx, rel - st[idx]


def bars(chan: dict, ws: float, we: float, ref: float, most: int = 300) -> list[dict]:
    """The videos of *chan* between wall times ws and we: [{i, s, e}]."""
    out = []
    if not chan["total_us"]:
        return out
    i, off = locate(chan, ws, ref)
    s = ws - off / 1e6
    n = 0
    while s < we and n < most:
        e = s + chan["durations_us"][i] / 1e6
        out.append({"i": i, "s": s, "e": e})
        s = e
        i = (i + 1) % len(chan["files"])
        n += 1
    return out


def words(chan: dict, i: int, day: bool = False) -> list[str]:
    """A video's words: its guide line(s), else its name; *day*: the day's guide's."""
    x = ((day and chan.get("day_listing") and chan["day_listing"][i])
         or (chan.get("listing") and chan["listing"][i])
         or (chan.get("names") and chan["names"][i]) or "")
    return [w for w in x.split("\n") if w]


def span_of(rows: list[dict]) -> int:
    """How much time the Guide shows ("fit"): about five videos of the
    usual length across, so their words have room."""
    ds = []
    for r in rows:
        c = r["chan"]
        for i, d in enumerate(c["durations_us"]):
            if c["files"][i] is not None and len(ds) < 5000:
                ds.append(d / 1e6)
    ds.sort()
    med = ds[len(ds) >> 1] if ds else 300
    return next((m for m in NICE_MIN if m * 60 >= med * 5), 240) * 60


def span(set_min, rows: list[dict]):
    return set_min * 60 if set_min else span_of(rows)


def columns(sp: float, t: float) -> dict:
    """The time columns: a round length, about four across, from the one we are in."""
    slot = SLOTS[0]
    for x in SLOTS:
        if abs(sp / x - 4) < abs(sp / slot - 4):
            slot = x
    cols = max(2, _jround(sp / slot))
    s = cols * slot
    ws = math.floor(t / slot) * slot
    return {"slot": slot, "cols": cols, "span": s, "ws": ws, "we": ws + s}


def small_boost(H: float) -> float:
    """A small screen (a phone) reads closer than a TV: words up to 30 % bigger."""
    return min(1.3, max(1, 480 / H))


def scale(size: float, H: float) -> float:
    return size / 100 * small_boost(H)


def guide_layout(H: float, k: float, n: int, spotlight: bool) -> dict:
    """The Guide's heights: title, the box, the times, the grid, a row –
    and does it roll (too many rows; few: what they leave goes to the box)."""
    pad, head_max = H * 0.025, H * 0.07 * k
    head_h, time_h = head_max * 1.4, H * 0.06
    info_h = H * 0.27 if spotlight and n else 0
    grid_h = H - pad - head_h - info_h - time_h
    row_h = min(H * 0.2, max(H * 0.1, grid_h / max(1, n)))
    roll = n * row_h > grid_h + 1
    if not roll:
        row_h = min(H * 0.2, grid_h / max(1, n))
        spare = grid_h - n * row_h
        if info_h:
            more = min(spare, H * 0.4 - info_h)
            info_h += more
            grid_h -= more
    fs = min(row_h * 0.3 * k, row_h * 0.4)
    return {"pad": pad, "headMax": head_max, "headH": head_h, "timeH": time_h, "infoH": info_h,
            "gridH": grid_h, "rowH": row_h, "roll": roll, "fs": fs}


def pick(t: float, n: int) -> int:
    """The row in the box, each in turn."""
    return math.floor(t / PICK_S) % n if n else -1


def roll_y(t: float, row_h: float, n: int) -> float:
    """How far the Guide's grid has rolled (px)."""
    return math.fmod(t * (row_h / ROW_S), n * row_h)


def row_cells(chan: dict, ws: float, we: float, t: float, ref: float) -> dict:
    """A Guide row: the cells between ws and we.  Neighbours that share a
    line have it once, across them all ("tops"); under it each its own.
    shared: -1 none, else which line (0/1) is shared."""
    bs = [dict(b, gap=chan["files"][b["i"]] is None, w=words(chan, b["i"])) for b in bars(chan, ws, we, ref)]
    real = [b for b in bs if not b["gap"] and len(b["w"]) > 1]
    shared = -1
    same = [sum(1 for j in range(1, len(real)) if real[j]["w"][n] == real[j - 1]["w"][n]) for n in (0, 1)]
    if max(same) > 0:
        shared = 1 if same[1] > same[0] else 0

    def mark(s, e, text):        # ◂ ▸: it began before, or goes on after, what is shown
        return ("◂\u00a0" if s < ws else "") + text + ("\u00a0▸" if e > we else "")

    tops, cells = [], []
    if shared >= 0:
        own = 1 - shared
        j = 0
        while j < len(real):
            n = j + 1
            while n < len(real) and real[n]["w"][shared] == real[j]["w"][shared]:
                n += 1
            l, e = max(real[j]["s"], ws), min(real[n - 1]["e"], we)
            if e > l:
                tops.append({"l": l, "e": e, "text": mark(real[j]["s"], real[n - 1]["e"], real[j]["w"][shared]),
                             "now": real[j]["s"] <= t < real[n - 1]["e"]})
            j = n
        for b in bs:
            l = max(b["s"], ws)
            w = min(b["e"], we) - l
            if w <= 0 or b["gap"]:
                continue
            full = len(b["w"]) < 2
            cells.append({"l": l, "w": w, "full": full, "now": b["s"] <= t < b["e"],
                          "text": mark(b["s"], b["e"], "".join(b["w"])) if full else b["w"][own]})
    else:
        for b in bs:
            l = max(b["s"], ws)
            w = min(b["e"], we) - l
            if w <= 0 or b["gap"]:
                continue
            now = b["s"] <= t < b["e"]
            if len(b["w"]) > 1:
                cells.append({"l": l, "w": w, "full": True, "now": now,
                              "name": mark(b["s"], b["e"], b["w"][0]), "sub": b["w"][1]})
            else:
                cells.append({"l": l, "w": w, "full": True, "now": now,
                              "text": mark(b["s"], b["e"], "".join(b["w"]))})
    return {"shared": shared, "tops": tops, "cells": cells}


def now_next(chan: dict, t: float, ref: float) -> dict:
    """The box: a channel's video on now, and the next (a whole round at most)."""
    bs = [b for b in bars(chan, t, t + 6 * 3600, ref, len(chan["files"]) + 1)
          if chan["files"][b["i"]] is not None]
    now = bs[0] if bs and bs[0]["s"] <= t else None
    nxt = next((b for b in bs if b["s"] > t), None)
    return {"now": now, "next": nxt}


# ── Today ────────────────────────────────────────────────────────────────
def _local(t: float) -> _dt.datetime:
    return _dt.datetime.fromtimestamp(t)


def _epoch(d: _dt.datetime) -> float:
    # a wall time that is there twice: the first; one that isn't: as JS
    # does, by the offset before the change (fold=0, PEP 495)
    return d.replace(fold=0).timestamp()


def day_bounds(t: float) -> dict:
    """The day *t* is in: its midnight and the next, on this machine's clock."""
    d0 = _local(t).replace(hour=0, minute=0, second=0, microsecond=0)
    nxt = _dt.datetime(d0.year, d0.month, d0.day) + _dt.timedelta(days=1)
    return {"ds": _epoch(d0), "de": _epoch(nxt)}


def day_hours(ds: float, de: float) -> list[dict]:
    """Its hours, each from its start to the next hour's."""
    hours = []
    h = ds
    while h < de - 1:
        n = _local(h).replace(minute=0, second=0, microsecond=0, fold=0) + _dt.timedelta(hours=1)
        e = _epoch(n)
        hours.append({"s": h, "e": min(de, e)})
        h = e
    return hours


def day_runs(chan: dict, bs: list[dict]) -> list[dict]:
    """A channel's day as runs: the videos in a row that share a line are
    one entry, that line alone; else an entry per video, its two lines."""
    ws = [words(chan, b["i"], True) for b in bs]
    same = [sum(1 for j in range(1, len(ws)) if len(ws[j]) > 1 and ws[j][n] == (ws[j - 1][n] if n < len(ws[j - 1]) else None))
            for n in (0, 1)]
    shared = (1 if same[1] > same[0] else 0) if max(same) > 0 else -1
    out = []
    j = 0
    while j < len(bs):
        w = ws[j]
        n = j + 1
        if shared >= 0 and len(w) > 1:
            while n < len(bs) and len(ws[n]) > 1 and ws[n][shared] == w[shared]:
                n += 1
        if n - j == 1:
            out.append({"s": bs[j]["s"], "e": bs[j]["e"], "top": w[0] if w else "", "sub": " – ".join(w[1:])})
        else:
            out.append({"s": bs[j]["s"], "e": bs[n - 1]["e"], "top": w[shared], "sub": ""})
        j = n
    return out


def day_table(rows: list[dict], hours: list[dict], ds: float, de: float, ref: float) -> list[list]:
    """Per hour, per row: the runs that start in it – and the one still on
    from before (only at midnight, or where nothing starts in the hour)."""
    per = [[None] * len(rows) for _ in hours]
    for ri, r in enumerate(rows):
        c = r["chan"]
        runs = day_runs(c, [b for b in bars(c, ds, de, ref, 6000) if c["files"][b["i"]] is not None])
        j = 0
        for hi, hr in enumerate(hours):
            mine = []
            while j < len(runs) and runs[j]["e"] <= hr["s"]:
                j += 1
            q = j
            while q < len(runs) and runs[q]["s"] < hr["e"]:
                if runs[q]["s"] >= hr["s"]:
                    mine.append(runs[q])
                q += 1
            if j < len(runs) and runs[j]["s"] < hr["s"] and (hr["s"] == ds or not mine):
                mine.insert(0, runs[j])
            per[hi][ri] = mine
    return per


def day_per(W: float, H: float, k: float, n: int) -> int:
    """How many channel columns across a W×H screen."""
    pad, fs = H * 0.025, H * 0.03 * k
    return max(1, min(n, math.floor((W - pad * 2) * 0.86 / max(H * 0.36, fs * 13))))


def day_page(t: float, pages: int) -> int:
    return math.floor(t / DAY_PAGE_S) % pages


def day_layout(H: float, k: float, hours: list[dict], per: list[list], t: float) -> dict:
    """Today's heights: the words, an entry, each hour (as tall as its
    busiest channel), where what is on now starts, and does it roll."""
    pad, fs = H * 0.025, H * 0.03 * k
    ent_h, ent_h1, hour_pad = fs * 2.45, fs * 1.75, fs * 0.3

    def h_of(b):
        return ent_h if b["sub"] else ent_h1

    total, now_top = 0, None
    hh = []
    for hi in range(len(hours)):
        h = max([ent_h1] + [_jsum(h_of(b) for b in x) for x in per[hi]]) + hour_pad
        for x in per[hi]:
            y = total
            for b in x:
                if b["s"] <= t < b["e"] and (now_top is None or y < now_top):
                    now_top = y
                y += h_of(b)
        hh.append(h)
        total += h
    head_h, col_h = H * 0.1 * min(k, 1.4), H * 0.075 * min(k, 1.4)
    body_h = H - pad - head_h - col_h
    hs = [fixed1(h) for h in hh]
    tops, y = [], 0
    for h in hs:
        tops.append(y)
        y += h
    return {"pad": pad, "fs": fs, "entH": ent_h, "entH1": ent_h1, "hourPad": hour_pad, "hh": hh,
            "total": total, "nowTop": now_top or 0, "headH": head_h, "colH": col_h, "bodyH": body_h,
            "hs": hs, "tops": tops, "h": _jsum(hs), "roll": total > body_h + 1}


def _jsum(xs) -> float:
    """reduce((a, b) => a + b, 0): left to right, as JS adds (not fsum)."""
    s = 0
    for x in xs:
        s += x
    return s


def day_roll_at(t: float, t0: float, top, ent_h: float, h: float) -> float:
    """How far Today has rolled (px): from *top* (what was on when tuned in
    at *t0*), still for a moment, then an entry every 2.5 s, round a day *h* tall."""
    return math.fmod((top or 0) + max(0, t - t0 - DAY_HOLD_S) * (ent_h / DAY_ENTRY_S), h)
