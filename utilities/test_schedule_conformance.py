#!/usr/bin/env python3
"""
test_schedule_conformance.py – the browser player must apply the *same*
scheduling rule as the local player.

Runs ChannelManager.locate() (Python) and locate() from web/player.js
(Node) on the same inputs and requires identical (index, µs offset)
results: random times over decades, times exactly on / around every clip
boundary, negative and sub-µs time offsets, channels shifted ahead and
behind, and the real playlists in a
movies folder if given.

    python3 utilities/test_schedule_conformance.py [movies_dir]

Needs `node` on PATH.  Exit code 0 = identical.
"""
from __future__ import annotations

import json
import os
import random
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from channel_manager import SHIFT_MAX, Channel, ChannelManager  # noqa: E402
import config  # noqa: E402


def synthetic_channels(rng: random.Random) -> dict[int, Channel]:
    chans = {}
    for ch in range(1, 9):
        n = rng.randint(1, 12)
        durs = [rng.choice([3_000_000, rng.randint(1, 7_200_000_000)]) for _ in range(n)]
        start = [0]
        for d in durs[:-1]:
            start.append(start[-1] + d)
        chans[ch] = Channel([f"f{i}" for i in range(n)], durs, start, start[-1] + durs[-1])
        # a time shift on most: none, hours ahead or behind, the most there is
        chans[ch].shift_us = rng.choice([0, 6 * 3600, -2 * 3600, rng.randint(-SHIFT_MAX, SHIFT_MAX),
                                         SHIFT_MAX, -SHIFT_MAX]) * 1_000_000
    return chans


def main() -> int:
    rng = random.Random(1978)
    mgr = ChannelManager.__new__(ChannelManager)
    mgr.channels = synthetic_channels(rng)
    if len(sys.argv) > 1:
        real = ChannelManager(sys.argv[1])
        for ch, c in real.channels.items():
            mgr.channels[100 + ch] = c

    refs = [config.REFERENCE_START_TIME, 280134660.0, 0.0, 1_700_000_000.123456]
    cases = []
    for ch, c in mgr.channels.items():
        for _ in range(400):                          # random, 1970–2100
            cases.append((ch, rng.uniform(0, 4.1e9), rng.choice(refs)
                          + rng.choice([0.0, 0.001, -0.1, rng.uniform(-5, 5)])))
        for ref in refs[:2]:                          # on/around boundaries
            for s in c.start_us + [c.total_us]:
                base = ref + 1_765_000_000 // (c.total_us or 1) * c.total_us / 1e6 + (s - c.shift_us) / 1e6
                for eps in (0.0, 1e-6, -1e-6, 5e-7, -5e-7, 1e-3, -1e-3):
                    cases.append((ch, base + eps, ref))

    py = [list(mgr.locate(ch, now, ref)) for ch, now, ref in cases]

    js_src = open(os.path.join(ROOT, "web", "player.js"), encoding="utf-8").read()
    m = re.search(r"^function locate\(.*?^}", js_src, re.S | re.M)
    if not m:
        print("could not find locate() in web/player.js")
        return 2
    chans = {str(ch): {"start_us": c.start_us, "total_us": c.total_us, "shift_us": c.shift_us}
             for ch, c in mgr.channels.items()}
    script = m.group(0) + """
const inp = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(
  inp.cases.map(([ch, now, ref]) => locate(inp.chans[ch], now, ref))));
"""
    out = subprocess.run(["node", "-e", script], input=json.dumps(
        {"chans": chans, "cases": [[str(a), b, c] for a, b, c in cases]}),
        capture_output=True, text=True, check=True).stdout
    js = json.loads(out)

    bad = [(c, p, j) for c, p, j in zip(cases, py, js) if p != j]
    print(f"{len(cases)} cases, {len(bad)} mismatches")
    for c, p, j in bad[:10]:
        print(f"  ch={c[0]} now={c[1]!r} ref={c[2]!r}: python {p} js {j}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
