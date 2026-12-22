#!/usr/bin/env python3
"""
test_rate_glide.py – the browser player's steady rate trim (web/player.js
glide(): a trim held just as long as the error takes to use up, and a base
rate learned to cancel the device's drift), run in node against a model of
a playing video: the sound clock drifting from the system clock, a rate
change taking effect 150 ms late, currentTime jittering ±2 ms, the EMA and
limits of audioCheck() around it.

Checked, for drifts of +0.01, -0.03 and +0.1 % and start errors of 30 and
90 ms (steady starts with errors up to its 100 ms re-cue):
  • it lands: each glide ends within 2.5 ms of zero once the drift is learned
    (the old trim, held for its 2 s, ended 10–15 ms past); before that
    within 3 ms plus what the unknown drift moves in the glide (≤ 5 s)
  • it stays within steady's 15 ms (+ the EMA's lag) once settled, and on
    average far inside
  • the base rate learned is within 0.01 % of the drift
  • rate changes stay rare (≤ 12 in 5 minutes)
And, as before: an error within 15 ms is left alone.  A jump mid-play
(another clip, a hitch: the average still catching up): the glide waits
for the average, then lands within 2.5 ms (planned on the lagging average,
a 42 ms jump landed 11 ms short – inside the 15 ms, so left there).

Needs `node` on PATH.  Exit 0 = pass.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS_FILE = os.path.join(ROOT, "web", "player.js")


def extract(src: str) -> str:
    """SYNC, MAX_TRIM and glide() with its constants, from player.js."""
    parts = []
    for name in ("const MAX_TRIM", "const SYNC"):
        i = src.index(name)
        parts.append(src[i:src.index(";\n", i) + 2])
    i = src.index("const BASE_MAX")
    j = src.index("\n}\n", src.index("function glide(", i)) + 3
    parts.append(src[i:j])
    return "\n".join(parts)


HARNESS = r"""
const S = { rateBase: 1, steady: true, debug: false, errEma: null };
const LOG = () => {};
%CODE%
function rnd(seed) { let x = seed >>> 0 || 1; return () => ((x = (x * 1664525 + 1013904223) >>> 0) / 4294967296); }
function run(drift, e0, seed, jump = null, secs = 300) {
  S.rateBase = 1; S.errEma = null; S.errSeeded = false; let jumpAt = null;
  const P = SYNC.steady, fps = 60, dt = 1 / fps, delay = 0.15, r = rnd(seed);
  const v = { playbackRate: S.rateBase, _glideEnd: null, _idleAt: null, _rateAt: 0 };
  let err = e0, t = 0.3, changes = 0, last = v.playbackRate, calib = [];
  const applied = [[-1, 1]], later = [], landings = [], landAt = [];
  while (t < secs) {
    let eff = 1;
    for (let k = applied.length - 1; k >= 0; k--) if (applied[k][0] <= t - delay) { eff = applied[k][1]; break; }
    err += (eff * (1 + drift) - 1) * dt;
    while (landAt.length && landAt[0][0] <= t) landings.push([err, landAt.shift()[1]]);
    const meas = err + (r() * 2 - 1) * 0.002;
    // as audioCheck: 0.3–0.9 s measured, its median the error's start
    if (calib) {
      calib.push(meas);
      if (t <= 0.9) { t += dt; continue; }
      const xs = calib.sort((a, b) => a - b);
      S.errEma = xs[xs.length >> 1]; S.errSeeded = true; calib = null;
    }
    if (jump && t >= jump[0] && !jump.done) { err += jump[1]; jump.done = true; jumpAt = landings.length; }
    S.errEma = S.errEma === null ? meas : 0.92 * S.errEma + 0.08 * meas;
    const e = S.errEma, since = t;
    const lim = since < 3 && Math.abs(e) > 0.006 ? P.fast : Math.abs(e) > 0.1 ? P.far : MAX_TRIM;
    const gain = since < 3 ? 1.5 : 0.5;
    const gliding = v._glideEnd != null;
    glide(v, t, e, lim, gain, P);
    if (gliding && v._glideEnd == null) landAt.push([t + delay, S.rateBase !== 1]);    // where it lands: once that takes effect
    if (v.playbackRate !== last) { changes++; last = v.playbackRate; applied.push([t, last]); }
    if (t >= 15) later.push(err);
    t += dt;
  }
  const worst = (xs) => Math.max(0, ...xs.map((x) => Math.abs(x[0])));
  return { land_first: worst(landings.filter((x) => !x[1])), land: worst(landings.filter((x) => x[1])),
           glides: landings.length,
           later_max: Math.max(...later.map(Math.abs)),
           later_mean: later.reduce((a, x) => a + Math.abs(x), 0) / later.length,
           base: S.rateBase, changes,
           after_jump: jumpAt === null ? null : landings.slice(jumpAt).map((x) => x[0]) };
}
const out = [];
for (const [drift, e0, seed, jump] of JSON.parse(require('fs').readFileSync(0, 'utf8')))
  out.push({ drift, e0, seed, ...run(drift, e0, seed, jump) });
console.log(JSON.stringify(out));
"""

fails = 0


def check(name, ok, detail=""):
    global fails
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    fails += 0 if ok else 1


def main() -> int:
    src = open(JS_FILE, encoding="utf-8").read()
    code = HARNESS.replace("%CODE%", extract(src))
    cases = [[d, e0, s] for d in (1e-4, -3e-4, 1e-3) for e0 in (0.03, 0.09, -0.05) for s in (1, 2, 3)]
    cases += [[0.0, 0.012, 1]]
    jumps = [[1e-4, 0.03, s, [60 + s, j]] for s in (1, 2, 3) for j in (-0.042, 0.025, -0.09)]
    cases += jumps
    r = subprocess.run(["node", "-e", code], input=json.dumps(cases), capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr)
        return 1
    res = json.loads(r.stdout)
    jr = res[-len(jumps):]
    res = res[:-len(jumps)]
    print("steady glide, against a drifting sound clock")
    for x in res[:-1]:
        tag = f"drift {x['drift'] * 100:+.2f} %, start {x['e0'] * 1e3:+.0f} ms, seed {x['seed']}"
        check(f"{tag}: {x['glides']} glides, landing within {x['land_first'] * 1e3:.1f} ms, "
              f"{x['land'] * 1e3:.1f} ms once its drift is learned; then within "
              f"{x['later_max'] * 1e3:.1f} ms (mean {x['later_mean'] * 1e3:.1f}), base {x['base']:.4f}, "
              f"{x['changes']} changes",
              x["glides"] >= 2 and x["land"] <= 0.0025 and x["land_first"] <= 0.003 + abs(x["drift"]) * 5
              and x["later_max"] <= 0.017 and abs((x["base"] - 1) + x["drift"]) <= 1.01e-4
              and x["changes"] <= 12, json.dumps(x))
    print("a jump in the error mid-play (the average lags it)")
    for x, c in zip(jr, jumps):
        aj = x["after_jump"] or []
        check(f"jump {c[3][1] * 1e3:+.0f} ms at {c[3][0]} s: {len(aj)} glides after it, landing at "
              + ", ".join(f"{a * 1e3:+.1f}" for a in aj[:6]) + f" ms; base {x['base']:.4f}",
              1 <= len(aj) <= 4 and all(abs(a) <= 0.0025 for a in aj)
              and abs((x["base"] - 1) + c[0]) <= 1.01e-4, json.dumps(x))
    still = res[-1]
    check("an error within 15 ms: left alone (no change)", still["changes"] == 0, json.dumps(still))
    means = [x["later_mean"] for x in res[:-1]]
    check(f"on average {sum(means) / len(means) * 1e3:.1f} ms off once settled (the old trim: ~9 ms)",
          sum(means) / len(means) <= 0.006)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
