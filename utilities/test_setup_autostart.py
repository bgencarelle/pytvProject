#!/usr/bin/env python3
"""
test_setup_autostart.py – setup_autostart.sh in a throw-away home, with a
stand-in repository whose runPytv.sh only notes each start: what it writes
(the launcher, the desktop's autostart entry), --status, --remove,
--dry-run, --quality, and the launcher itself – started again after a
crash, not after a quit, kept off by ~/.pytv-autostart-off.

    python3 utilities/test_setup_autostart.py

Takes ~25 s (the launcher's own waits).  Exit code 0 = all pass.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def main() -> int:
    if sys.platform == "darwin":
        print("(Linux only: on macOS it writes a LaunchAgent)")
        return 0
    t = tempfile.mkdtemp()
    try:
        home, repo = os.path.join(t, "home"), os.path.join(t, "repo with space")
        os.makedirs(home)
        os.makedirs(os.path.join(repo, ".venv", "bin"))
        shutil.copy(os.path.join(ROOT, "setup_autostart.sh"), repo)
        with open(os.path.join(repo, ".venv", "bin", "python"), "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(os.path.join(repo, ".venv", "bin", "python"), 0o755)
        # the player: notes its start and quality; exits 1, 1, then 0 (a crash twice, then quit)
        with open(os.path.join(repo, "runPytv.sh"), "w") as f:
            f.write('echo "start ${PYTV_LOCAL_QUALITY:-none}" >> runs.txt\n'
                    'n=$(wc -l < runs.txt); [ "$n" -ge 3 ] && exit 0; exit 1\n')
        env = dict(os.environ, HOME=home)
        # no raspi-config here, whatever this machine has
        env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep)
                                      if not os.path.exists(os.path.join(p, "raspi-config")))

        def sh(*args):
            r = subprocess.run(["bash", os.path.join(repo, "setup_autostart.sh"), *args], capture_output=True,
                               text=True, env=env)
            return r.returncode, r.stdout + r.stderr

        launcher = os.path.join(home, ".local", "bin", "pytv-autostart")
        desktop = os.path.join(home, ".config", "autostart", "pytv.desktop")
        print("dry run, status")
        code, out = sh("--dry-run", "--quality", "480")
        check("--dry-run: says what it would write, writes nothing", code == 0 and "(would write)" in out
              and not os.listdir(home), out[-300:])
        code, out = sh("--status")
        check("--status: off (exit 1)", code == 1 and "autostart: off" in out, out)

        print("set up")
        code, out = sh("--quality", "480", "--login")
        check("exit 0, says so", code == 0 and "starts with the desktop (quality 480)" in out, out[-300:])
        check("--login, not a Raspberry Pi: says how, changes nothing", "not a Raspberry Pi" in out)
        ent = open(desktop).read() if os.path.isfile(desktop) else ""
        check("the desktop's autostart entry runs the launcher", f'Exec="{launcher}"' in ent
              and "Type=Application" in ent, ent)
        lt = open(launcher).read() if os.path.isfile(launcher) else ""
        check("the launcher: in the repository (a space in its path), at quality 480",
              "cd " in lt and "repo\\ with\\ space" in lt and "export PYTV_LOCAL_QUALITY=480" in lt
              and os.access(launcher, os.X_OK), lt[:300])
        code, out = sh("--status")
        check("--status: on, where, the quality", code == 0 and "autostart: on" in out and repo in out
              and "quality 480" in out, out)

        print("the launcher")
        sed = lt.replace("sleep 5", "sleep 0").replace("sleep 3", "sleep 0.2")
        fast = os.path.join(t, "fast-launcher")
        with open(fast, "w") as f:
            f.write(sed)
        r = subprocess.run(["bash", fast], capture_output=True, text=True, env=env, timeout=60)
        runs = open(os.path.join(repo, "runs.txt")).read().splitlines()
        log = open(os.path.join(repo, "pytv-local.log")).read()
        check("a crash: started again; a quit (exit 0): stays off", r.returncode == 0 and len(runs) == 3
              and log.count("it stopped (exit 1)") == 2 and log.count("it stopped (exit 0)") == 1, log[-300:])
        check("… with the quality", runs == ["start 480"] * 3, str(runs))
        open(os.path.join(home, ".pytv-autostart-off"), "w").close()
        r = subprocess.run(["bash", fast], capture_output=True, text=True, env=env, timeout=30)
        check("~/.pytv-autostart-off: not started", r.returncode == 0
              and len(open(os.path.join(repo, "runs.txt")).read().splitlines()) == 3)
        code, out = sh("--status")
        check("… and --status says it is kept off", "kept off" in out, out)

        print("remove")
        code, out = sh("--remove")
        check("--remove: both gone", code == 0 and not os.path.exists(desktop) and not os.path.exists(launcher), out)
        check("… --status: off", sh("--status")[0] == 1)
        os.remove(os.path.join(repo, ".venv", "bin", "python"))
        code, out = sh()
        check("no .venv: refused, says bootstrap.sh", code == 1 and "bootstrap.sh" in out, out)
        code, out = sh("--quality", "big")
        check("a bad --quality: refused", code == 2, out)
    finally:
        shutil.rmtree(t)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
