#!/usr/bin/env python3
"""
test_guide_conformance.py – the local player's guides must show what the
browser's show.

Runs guide_model.py (Python, drawn by local_guide.py) and
web/guide_model.js (Node, drawn by web/player.js) on the same schedule
and requires identical results – the very same numbers: the Guide's span,
columns, heights, the row in the box, the roll, every row's cells, what is
on now and next; Today's day, hours, each channel's runs hour by hour, the
columns across, the page, the heights and the roll.  Over random times,
midnights, hour edges and the days the clocks change, in several time
zones (one with a half-hour change, one changing at midnight), at several screen sizes, with the
real channels in a movies folder and made-up ones that share lines, have
cards and short clips and run shifted.

    python3 utilities/test_guide_conformance.py [movies_dir] [--js FILE]

Needs `node` on PATH.  Exit code 0 = identical.  (--js: check another
copy of the JS, e.g. one changed on purpose, to see the test fail.)
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import guide_model as gm  # noqa: E402

ZONES = ["UTC", "America/New_York", "Europe/London", "Australia/Lord_Howe", "Asia/Kolkata",
         "America/Santiago"]   # the last: its clocks change at midnight
SIZES = [(1280, 720), (1920, 1080), (390, 700), (800, 480), (720, 576)]

# the same steps in both languages: the JS below is this, word for word
JS = r"""
const g = require(process.argv[1]);
const inp = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = inp.cases.map((c) => run(c, inp.rows.slice(0, c.n), inp.ref));
process.stdout.write(JSON.stringify(out));
function run(c, rows, ref) {
  const k = g.scale(c.size, c.H), r = {};
  if (c.kind === 'guide') {
    const sp = g.span(c.set_min, rows), cols = g.columns(sp, c.t);
    const L = g.guideLayout(c.H, k, rows.length, c.spotlight);
    r.sp = sp; r.cols = cols; r.L = L; r.pick = g.pick(c.t, rows.length);
    r.roll = L.roll ? g.rollY(c.t, L.rowH, rows.length) : null;
    r.cells = rows.map((x) => g.rowCells(x.chan, cols.ws, cols.we, c.t, ref));
    r.nn = rows.map((x) => g.nowNext(x.chan, c.t, ref));
  } else {
    const b = g.dayBounds(c.t), hours = g.dayHours(b.ds, b.de);
    const per = g.dayTable(rows, hours, b.ds, b.de, ref);
    hours.forEach((h, i) => { h.per = per[i]; });
    const n = g.dayPer(c.W, c.H, k, rows.length), pages = Math.max(1, Math.ceil(rows.length / n));
    const D = g.dayLayout(c.H, k, hours, c.t);
    r.b = b; r.hours = hours.map((h) => ({ s: h.s, e: h.e })); r.per = per; r.n = n;
    r.page = g.dayPage(c.t, pages); r.D = D;
    r.roll = D.roll ? g.dayRollAt(c.t, c.t0, D.nowTop, D.entH, D.h) : null;
  }
  return r;
}
"""


def run_py(c: dict, rows: list, ref: float) -> dict:
    k = gm.scale(c["size"], c["H"])
    r: dict = {}
    if c["kind"] == "guide":
        sp = gm.span(c["set_min"], rows)
        cols = gm.columns(sp, c["t"])
        L = gm.guide_layout(c["H"], k, len(rows), c["spotlight"])
        r.update(sp=sp, cols=cols, L=L, pick=gm.pick(c["t"], len(rows)),
                 roll=gm.roll_y(c["t"], L["rowH"], len(rows)) if L["roll"] else None,
                 cells=[gm.row_cells(x["chan"], cols["ws"], cols["we"], c["t"], ref) for x in rows],
                 nn=[gm.now_next(x["chan"], c["t"], ref) for x in rows])
    else:
        b = gm.day_bounds(c["t"])
        hours = gm.day_hours(b["ds"], b["de"])
        per = gm.day_table(rows, hours, b["ds"], b["de"], ref)
        n = gm.day_per(c["W"], c["H"], k, len(rows))
        pages = max(1, -(-len(rows) // n))
        D = gm.day_layout(c["H"], k, hours, per, c["t"])
        r.update(b=b, hours=hours, per=per, n=n, page=gm.day_page(c["t"], pages), D=D,
                 roll=gm.day_roll_at(c["t"], c["t0"], D["nowTop"], D["entH"], D["h"]) if D["roll"] else None)
    return r


def synthetic(rng: random.Random) -> list[dict]:
    """Channels that use every rule: lines shared by neighbours (a person,
    many questions; a question, many people), one line, none, cards,
    short clips, long ones, shifted."""
    out = []
    people = ["Ann Lee", "Bo Diaz", "Cy Ng", "Dee Moss"]
    for n in range(7):
        files, durs, listing, names = [], [], [], []
        for i in range(rng.randint(1, 40)):
            card = rng.random() < 0.15
            files.append(None if card else f"v{i}.mp4")
            names.append(None if card else f"Video {i}.mp4")
            durs.append(rng.choice([3_000_000, 30_000_000, rng.randint(20_000_000, 3_600_000_000)]))
            kind = n % 4
            if card:
                listing.append(None)
            elif kind == 0:                          # a person, many questions
                listing.append(f"{people[i // 5 % 4]}\nQuestion {i}")
            elif kind == 1:                          # a question, many people
                listing.append(f"{people[i % 4]}\nQuestion {i // 6}")
            elif kind == 2:                          # one line
                listing.append(f"Feature {i}")
            else:                                    # none: the name
                listing.append(None)
        st = [0]
        for d in durs[:-1]:
            st.append(st[-1] + d)
        out.append({"num": f"{90 + n}", "name": f"Made up {n}", "chan": {
            "files": files, "names": names, "listing": listing if any(listing) else None,
            "day_listing": ([x and x.replace("Question", "Q") for x in listing] if n == 5 else None),
            "durations_us": durs, "start_us": st, "total_us": st[-1] + durs[-1],
            "shift_us": rng.choice([0, 6 * 3600_000_000, -7_200_000_000, 1_234_567])}})
    return out


def real_rows(movies: str) -> tuple[list[dict], float, list[dict]]:
    """The movies folder's channels, as the browser gets them (the
    schedule) – and as the local player makes them (chan_view)."""
    from channel_manager import PAUSE_SENTINEL, ChannelManager
    import web_player
    mgr = ChannelManager(movies)
    sched = web_player.schedule_json(mgr)
    rows, local = [], []
    for k in sorted((k for k, c in sched["channels"].items()          # web pages: live, not in the guides
                     if not c.get("guide") and not c.get("hidden") and not c.get("page")), key=int):
        c = sched["channels"][k]
        rows.append({"num": str(k).zfill(2), "name": c.get("name") or "", "chan": c})
        local.append({"num": str(k).zfill(2), "name": c.get("name") or "",
                      "chan": gm.chan_view(mgr.channels[int(k)], PAUSE_SENTINEL)})
    return rows, sched["ref"], local


def zone_cases(rng: random.Random, zone: str, nrows: int) -> list[dict]:
    os.environ["TZ"] = zone
    time.tzset()
    ts = [rng.uniform(1.70e9, 1.90e9) for _ in range(30)]
    now = time.time()
    ts += [now + rng.uniform(-2 * 86400, 2 * 86400) for _ in range(10)]
    # midnights and hour edges, a µs and a ms either side
    for t in ts[:8]:
        b = gm.day_bounds(t)
        for edge in (b["ds"], b["de"], b["ds"] + 3600 * rng.randint(1, 22)):
            ts += [edge, edge - 1e-6, edge + 1e-6, edge - 1e-3, edge + 0.5]
    # the days the clocks change (found where the offset differs an hour on)
    for year in (2026, 2027):
        t = time.mktime((year, 1, 1, 0, 0, 0, 0, 0, -1))
        while t < time.mktime((year + 1, 1, 1, 0, 0, 0, 0, 0, -1)):
            if time.localtime(t).tm_gmtoff != time.localtime(t + 3600).tm_gmtoff:
                lo, hi = t, t + 3600
                while hi - lo > 1:
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if time.localtime(mid).tm_gmtoff == time.localtime(t).tm_gmtoff else (lo, mid)
                ts += [hi, hi - 1, hi + 1800, hi - 7200, hi + 7200]
            t += 3600
    cases = []
    for t in ts:
        W, H = rng.choice(SIZES)
        n = rng.choice([1, 2, 3, nrows, nrows, nrows])
        common = {"t": t, "W": W, "H": H, "n": min(n, nrows), "size": rng.choice([100, 100, 70, 130, 160])}
        cases.append(dict(common, kind="guide", spotlight=rng.random() < 0.8,
                          set_min=rng.choice([0, 0, 0] + gm.NICE_MIN)))
    for t in ts[::3]:
        W, H = rng.choice(SIZES)
        cases.append({"kind": "day", "t": t, "t0": t - rng.choice([0, 3, 37.3, 900, 30000]), "W": W, "H": H,
                      "n": rng.choice([1, 3, nrows]), "size": rng.choice([100, 70, 130])})
    return cases


def first_diff(a, b, path="") -> str | None:
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}.{k}: only in {'python' if k in a else 'js'}"
            d = first_diff(a[k], b[k], f"{path}.{k}")
            if d:
                return d
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} items in python, {len(b)} in js"
        for i, (x, y) in enumerate(zip(a, b)):
            d = first_diff(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    if isinstance(a, bool) or isinstance(b, bool):
        return None if a is b else f"{path}: python {a!r} js {b!r}"
    return None if a == b else f"{path}: python {a!r} js {b!r}"


def main() -> int:
    args = sys.argv[1:]
    js_file = os.path.join(ROOT, "web", "guide_model.js")
    if "--js" in args:
        i = args.index("--js")
        js_file = os.path.abspath(args[i + 1])
        del args[i:i + 2]
    rng = random.Random(1978)
    rows, ref, local = (real_rows(args[0]) if args else ([], 1_700_000_000.0, []))
    rows = rows + synthetic(rng)
    bad = total = 0
    # the local player's own channels (chan_view) must give what the schedule's do
    if local:
        for t in (rng.uniform(1.7e9, 1.9e9) for _ in range(20)):
            for x, y in zip(local, rows):
                for f in (lambda c: gm.row_cells(c, t, t + 5400, t, ref), lambda c: gm.now_next(c, t, ref),
                          lambda c: gm.words(c, 0, True)):
                    total += 1
                    if f(x["chan"]) != f(y["chan"]):
                        bad += 1
                        if bad <= 5:
                            print(f"  chan_view {x['num']} t={t!r}: differs from the schedule's")
    for zone in ZONES:
        cases = zone_cases(rng, zone, len(rows))
        py = [run_py(c, rows[:c["n"]], ref) for c in cases]
        out = subprocess.run(["node", "-e", JS, js_file], input=json.dumps(
            {"rows": rows, "ref": ref, "cases": cases}), capture_output=True, text=True,
            env=dict(os.environ, TZ=zone))
        if out.returncode:
            print(out.stderr[-2000:])
            return 2
        js = json.loads(out.stdout)
        zbad = 0
        for c, p, j in zip(cases, py, js):
            d = first_diff(json.loads(json.dumps(p)), j)
            if d:
                zbad += 1
                if zbad <= 5:
                    print(f"  {zone} {c['kind']} t={c['t']!r} {c['W']}x{c['H']} n={c['n']}: {d}")
        print(f"{zone}: {len(cases)} cases, {zbad} mismatches")
        bad += zbad
        total += len(cases)
    print(f"{total} cases, {bad} mismatches")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
