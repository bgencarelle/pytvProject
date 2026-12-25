#!/usr/bin/env python3
"""
test_bootstrap.py – bootstrap.sh keeping an installation up to date, in a
throw-away copy of this repository with an "upstream" of its own, a
throw-away home, and stand-ins for sudo, apt-get, systemctl and pip (they
log what they are asked; nothing is installed, no service touched).
GStreamer's check uses the real /usr/bin/python3 (it has the bindings).

Checked: up to date – said, movies/ left alone; an update – fast-forwarded,
the summary lists it, pytv-web/pytv-setup running from this copy restarted
(one from elsewhere not), a running local player told (the Save stamp);
bootstrap.sh itself updated – the new one carries on; setup_autostart.sh
updated – the launcher rewritten, its quality kept; setup_server.sh
updated – said how to apply; local changes in the way – stops, nothing
changed; diverged – stops; no network – says so, goes on; --no-pull; a
fresh install – the channel folders made.

Linux only (the APT branch).  Exit 0 = pass.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
fails = 0


def check(name, ok, detail=""):
    global fails
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}" + (f"  [{detail[-900:]}]" if detail and not ok else ""))
    fails += 0 if ok else 1


def sh(cmd, cwd, env=None, check_=True):
    r = subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True, env=env)
    if check_ and r.returncode != 0:
        raise RuntimeError(f"{cmd}: {r.stdout}{r.stderr}")
    return r


def main() -> int:
    if not sys.platform.startswith("linux") or not os.path.exists("/usr/bin/python3"):
        print("(Linux only – skipped)")
        return 0
    t = tempfile.mkdtemp(prefix="pytv-boot-")
    try:
        home, stubs, log = os.path.join(t, "home"), os.path.join(t, "stubs"), os.path.join(t, "calls.log")
        os.makedirs(home)
        os.makedirs(stubs)
        G = "git -c user.name=t -c user.email=t@t -c commit.gpgsign=false"
        # upstream: this repository's HEAD plus its working bootstrap.sh / leave_envs.sh / setup_autostart.sh
        up = os.path.join(t, "up.git")
        sh(f"git clone -q --bare {ROOT} {up}", t)
        pusher = os.path.join(t, "pusher")
        sh(f"git clone -q {up} {pusher}", t)
        for f in ("bootstrap.sh", "utilities/leave_envs.sh", "utilities/packages.sh", "setup_autostart.sh", "setup_server.sh"):
            shutil.copy(os.path.join(ROOT, f), os.path.join(pusher, f))
        sh(f"git add -A && {G} commit -qam 'the working scripts' --allow-empty && git push -q", pusher)

        def upstream(path, line, msg):
            with open(os.path.join(pusher, path), "a") as f:
                f.write(line)
            sh(f"{G} commit -qam {msg!r} && git push -q", pusher)

        # stand-ins: each logs its call; systemctl's answers come from env
        for name, body in {
            "sudo": 'echo "sudo $*" >> "$LOG"; [ "$1" = systemctl ] && exec "$@"; exit 0',
            "apt-get": 'echo "apt-get $*" >> "$LOG"',
            "systemctl": ('echo "systemctl $*" >> "$LOG"\n'
                          'case "$1" in\n'
                          '  is-active) for s in $ACTIVE; do [ "$s" = "${3:-$2}" ] && exit 0; done; exit 3 ;;\n'
                          '  show) case "$*" in *WorkingDirectory*) eval echo "\\${WD_${5//-/_}:-/elsewhere}" ;;\n'
                          '        *ExecStart*) echo "path=python ; argv[]=python web_player.py --movies /srv/films ;" ;; esac ;;\n'
                          '  cat) [ -n "$UNIT" ] && exit 0; exit 1 ;;\n'
                          'esac; exit 0'),
        }.items():
            with open(os.path.join(stubs, name), "w") as f:
                f.write("#!/bin/bash\n" + body + "\n")
            os.chmod(os.path.join(stubs, name), 0o755)

        def install(name):
            """A copy of the upstream, as an installation: its .venv (the
            system's python, a pip that logs), its movies/ with a channel."""
            w = os.path.join(t, name)
            sh(f"git clone -q {up} {w}", t)
            vb = os.path.join(w, ".venv", "bin")
            os.makedirs(vb)
            os.symlink("/usr/bin/python3", os.path.join(vb, "python"))
            with open(os.path.join(vb, "pip"), "w") as f:
                f.write('#!/bin/bash\necho "pip $*" >> "$LOG"\n')
            os.chmod(os.path.join(vb, "pip"), 0o755)
            with open(os.path.join(vb, "activate"), "w") as f:
                f.write(f'export VIRTUAL_ENV={w}/.venv; PATH={vb}:$PATH\ndeactivate() {{ :; }}\n')
            os.makedirs(os.path.join(w, "movies", "my channel"))
            return w

        def boot(w, *args, active="", unit=""):
            open(log, "w").close()
            env = {"HOME": home, "PATH": f"{stubs}:/usr/bin:/bin", "LOG": log, "ACTIVE": active, "UNIT": unit,
                   "WD_pytv_web": w, "WD_pytv_setup": w, "LANG": "C.UTF-8"}
            r = subprocess.run(["bash", os.path.join(w, "bootstrap.sh"), *args], cwd=t, capture_output=True,
                               text=True, env=env)
            return r.returncode, r.stdout + r.stderr, open(log).read()

        head = lambda w: sh("git rev-parse --short HEAD", w).stdout.strip()  # noqa: E731

        print("up to date")
        w = install("inst")
        code, out, calls = boot(w)
        check("up to date: said, dependencies checked, nothing restarted, run from elsewhere (it cds there)",
              code == 0 and "The code is up to date" in out and "PyTV is up to date" in out
              and "apt-get install" in calls and "pip install -r requirements.txt" in calls
              and "systemctl restart" not in calls, out)
        check("… an existing movies/: left as it is (no chan_NN folders made)",
              not os.path.exists(os.path.join(w, "movies", "chan_01"))
              and os.path.isdir(os.path.join(w, "movies", "my channel")), out)

        print("an update")
        upstream("README.MD", "\nan update\n", "an update upstream")
        before = head(w)
        code, out, calls = boot(w, active="pytv-web pytv-setup")
        check("fast-forwarded to upstream, the summary lists the commit",
              code == 0 and head(w) != before and "an update upstream" in out and f"Updated {before} →" in out, out)
        check("… pytv-web and pytv-setup (running from this copy) restarted",
              "sudo systemctl restart pytv-web" in calls and "sudo systemctl restart pytv-setup" in calls
              and "pytv-web restarted" in out, calls + out)
        check("… a running local player told: the Save stamp in its movies folder",
              os.path.isfile(os.path.join(w, "movies", ".pytv-changed")) and "local player told" in out, out)
        upstream("README.MD", "\nthird\n", "third")
        open(log, "w").close()
        env = {"HOME": home, "PATH": f"{stubs}:/usr/bin:/bin", "LOG": log, "ACTIVE": "pytv-web",
               "WD_pytv_web": "/somewhere/else", "LANG": "C.UTF-8"}
        r = subprocess.run(["bash", "bootstrap.sh"], cwd=w, capture_output=True, text=True, env=env)
        calls = open(log).read()
        check("… pytv-web running another copy (/somewhere/else): left running", r.returncode == 0
              and "systemctl restart" not in calls, calls)

        print("bootstrap.sh itself updated")
        upstream("bootstrap.sh", '\necho "NEW BOOTSTRAP RAN"\n', "bootstrap.sh changed")
        before = head(w)
        code, out, calls = boot(w)
        check("the new bootstrap.sh carries on (re-run), the update summed up from the old commit",
              code == 0 and "bootstrap.sh was updated – the new one carries on" in out
              and "NEW BOOTSTRAP RAN" in out and f"Updated {before} →" in out, out)

        print("setup_autostart.sh / setup_server.sh updated")
        r = sh("bash setup_autostart.sh --quality 480", w, env={"HOME": home, "PATH": "/usr/bin:/bin"})
        launcher = os.path.join(home, ".local", "bin", "pytv-autostart")
        os.remove(os.path.join(home, ".config", "autostart", "pytv.desktop"))      # rewritten: back again
        upstream("setup_autostart.sh", "\n# a change\n", "autostart changed")
        upstream("setup_server.sh", "\n# a change\n", "server changed")
        code, out, calls = boot(w, unit="yes")
        check("autostart: rewritten, its quality kept",
              code == 0 and "autostart rewritten (quality 480)" in out
              and os.path.isfile(os.path.join(home, ".config", "autostart", "pytv.desktop"))
              and "PYTV_LOCAL_QUALITY=480" in open(launcher).read(), out)
        check("setup_server.sh changed (pytv-web set up): says how to apply it, with its movies folder",
              "setup_server.sh changed – to apply it:  bash setup_server.sh --movies /srv/films" in out, out)

        print("in the way")
        upstream("README.MD", "\nupstream edit\n", "edits the README")
        with open(os.path.join(w, "README.MD"), "a") as f:
            f.write("\na local edit\n")
        before = head(w)
        code, out, calls = boot(w)
        check("local changes in the update's way: stops, says how (stash / checkout), nothing changed",
              code == 1 and "local changes are in its way" in out and "git stash" in out and head(w) == before
              and "apt-get" not in calls, out)
        sh("git checkout -- README.MD", w)
        sh(f"{G} commit -q --allow-empty -m 'a local commit'", w)
        code, out, calls = boot(w)
        check("diverged (a local commit, upstream ahead too): stops, says how", code == 1
              and "gone different ways" in out and "a local commit" in out, out)
        sh("git reset -q --hard @{u}", w)

        print("no network, --no-pull, fresh")
        upstream("README.MD", "\nyet another\n", "yet another")
        sh(f"git remote set-url origin {t}/gone.git", w)
        before = head(w)
        code, out, calls = boot(w)
        check("no network (fetch fails): says so, sets up the code here", code == 0
              and "git fetch failed" in out and head(w) == before and "pip install" in calls, out)
        sh(f"git remote set-url origin {up}", w)
        code, out, calls = boot(w, "--no-pull")
        check("--no-pull: the code as it is", code == 0 and head(w) == before and "--no-pull" in out, out)
        f = install("fresh")
        shutil.rmtree(os.path.join(f, "movies"))
        shutil.rmtree(os.path.join(f, ".venv"))
        # (a whole fresh run would build a real .venv and pip-install into it: its step 3 alone)
        env = {"HOME": home, "PATH": f"{stubs}:/usr/bin:/bin", "LOG": log, "LANG": "C.UTF-8"}
        r = subprocess.run(["bash", "-c", "set -e; eval \"$(sed -n '/^# --- 3/,/^# --- 4/p' bootstrap.sh)\""],
                           cwd=f, capture_output=True, text=True, env=env)
        check("a fresh install: movies/ with chan_01 … chan_57", r.returncode == 0
              and os.path.isdir(os.path.join(f, "movies", "chan_01"))
              and os.path.isdir(os.path.join(f, "movies", "chan_57")), r.stdout + r.stderr)
    finally:
        shutil.rmtree(t, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
