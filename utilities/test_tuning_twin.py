#!/usr/bin/env python3
"""
test_tuning_twin.py – web/tuning.js is tuning_model.py's twin: both given
the same random draws, every change (each standard, many draws) gives the
same numbers every 10 ms (node runs the JS).

    python3 utilities/test_tuning_twin.py      Exit code 0 = all pass.
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tuning_model import TuneIn  # noqa: E402

KEYS = ("old_vol", "hiss", "new_vol", "snow", "picture", "cnr", "roll", "tear", "chroma", "bright", "smear", "bars")
N, STEP, SPAN = 50, 0.01, 2.5


class Draws:
    """random.Random's uniform and choice, each from the next of *xs*."""
    def __init__(self, xs):
        self.xs, self.i = xs, 0

    def _next(self):
        x = self.xs[self.i]
        self.i += 1
        return x

    def uniform(self, a, b):
        return a + (b - a) * self._next()

    def choice(self, seq):
        return seq[0] if self._next() < 0.5 else seq[1]


JS = r"""
const { TuneIn } = require(process.argv[1]);
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map(([std, sec, fade, xs, hurry]) => {
  let i = 0;
  const m = new TuneIn(std, sec, fade, () => xs[i++]);
  const rows = [];
  for (let k = 0; k * %(step)r <= %(span)r + 1e-9; k++) {
    if (hurry && k === 20) m.hurry(hurry);
    const s = m.at(k * %(step)r);
    rows.push([...%(keys)s.map((n) => s[n]), s.new_picture ? 1 : 0]);
  }
  return { t_arrive: m.t_arrive, first: m.firstAfter(), clean: m.cleanAfter(), loud: m.loud, rows };
});
process.stdout.write(JSON.stringify(out));
""" % {"step": STEP, "span": SPAN, "keys": json.dumps(list(KEYS))}


def main() -> int:
    rng = random.Random(7)
    cases, want = [], []
    for std in ("pal", "ntsc", ""):
        for _ in range(N):
            xs = [rng.random() for _ in range(40)]
            sec, fade = rng.uniform(0.8, 2.0), rng.uniform(0.3, 0.8)
            m = TuneIn(std, sec, fade, Draws(xs))
            rows = []
            k = 0
            hurry = 0.3 if len(cases) % 3 == 0 else 0
            while k * STEP <= SPAN + 1e-9:
                if hurry and k == 20:
                    m.hurry(hurry)
                s = m.at(k * STEP)
                rows.append([s[n] for n in KEYS] + [1 if s["new_picture"] else 0])
                k += 1
            cases.append([std, sec, fade, xs, hurry])
            want.append({"t_arrive": m.t_arrive, "first": m.first_after(), "clean": m._clean_after(),
                         "loud": m.loud, "rows": rows})
    try:
        got = json.loads(subprocess.run(["node", "-e", JS, os.path.join(ROOT, "web", "tuning.js")],
                                        input=json.dumps(cases), capture_output=True, text=True,
                                        check=True).stdout)
    except FileNotFoundError:
        print("node not found: skipped")
        return 0
    worst, where = 0.0, None
    for c, (w, g) in enumerate(zip(want, got)):
        for k in ("t_arrive", "first", "clean", "loud"):
            d = abs(w[k] - g[k])
            if d > worst:
                worst, where = d, (cases[c][0], c, k)
        for i, (rw, rg) in enumerate(zip(w["rows"], g["rows"])):
            for j, (a, b) in enumerate(zip(rw, rg)):
                d = abs(a - b)
                if d > worst:
                    worst, where = d, (cases[c][0], c, (KEYS + ("new_picture",))[j], round(i * STEP, 2))
    ok = worst < 1e-9 and len(got) == len(want)
    print(f"  {'ok  ' if ok else 'FAIL'} {len(want)} changes × {len(want[0]['rows'])} times: "
          f"the same numbers  (largest difference {worst:.2e}{'' if ok else f' at {where}'})")
    print("PASS" if ok else "1 FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
