#!/usr/bin/env python3
"""
run_tests.py – the standard tests, one command: the schedule, the channels'
file, backups, installing and updating, hidden channels and privacy.

    .venv/bin/python utilities/run_tests.py                 # the standard ones
    .venv/bin/python utilities/run_tests.py sync tuning_twin   # only these

The other utilities/test_*.py are for the part they are named after: run them
when that part changes.  Two run at a time, at low priority; each makes its
own folders and leaves movies/ alone.  Exit code 0 = all pass.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
STANDARD = """
    schedule_conformance channel_entries guide_conformance tuning_twin missing_video
    channels_file intake bundle_import backup
    bootstrap packages leave_envs sync sync_setup
    hidden_channels status_page traffic_log web_limits
""".split()
LONGEST = 300              # s, for one test


def run(name: str) -> tuple[str, bool, float, str]:
    path = next((p for p in (os.path.join(HERE, f"test_{name}{e}") for e in (".py", ".sh")) if os.path.isfile(p)), None)
    if not path:
        return name, False, 0.0, f"no utilities/test_{name}.py"
    t0 = time.monotonic()
    try:
        p = subprocess.run(["nice", "-n", "10", "bash" if path.endswith(".sh") else sys.executable, path],
                           cwd=os.path.dirname(HERE), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, errors="replace", timeout=LONGEST)
        ok, out = p.returncode == 0, p.stdout
    except subprocess.TimeoutExpired:
        ok, out = False, f"not done after {LONGEST} s"
    return name, ok, time.monotonic() - t0, out


def main() -> int:
    if any(a.startswith("-") for a in sys.argv[1:]):
        print(__doc__.strip())
        return 0
    names = [os.path.splitext(os.path.basename(a))[0].removeprefix("test_") for a in sys.argv[1:]] or STANDARD
    bad = []
    with ThreadPoolExecutor(2) as pool:
        for name, ok, secs, out in pool.map(run, names):
            print(f"{'ok  ' if ok else 'FAIL'}  {name}  ({secs:.0f} s)", flush=True)
            if not ok:
                bad.append(name)
                lines = out.strip().splitlines()
                for x in [x for x in lines if "FAIL" in x][:8] or lines[-8:]:
                    print("        " + x.strip()[:200])
    print(f"{len(names) - len(bad)} of {len(names)} pass" + (f"; failed: {', '.join(bad)}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
