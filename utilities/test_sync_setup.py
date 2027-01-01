#!/usr/bin/env python3
"""
test_sync_setup.py – sync.sh asks for everything: a new backup web
server and a kiosk set up by answering its questions, let in by a login on
the main server or a line pasted there, the next run, changing one's mind.
Its own clone, home, crontab, services and main server (sync_bed.py).

    .venv/bin/python utilities/test_sync_setup.py      Exit code 0 = all pass.
"""
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
from channel_manager import ChannelManager, timeline_id  # noqa: E402
from playlist_builder import build_all_playlists  # noqa: E402
from sync_bed import Bed  # noqa: E402

fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-900:]}]" if not ok else ""))
    fails += not ok


def main() -> int:
    top = tempfile.mkdtemp(prefix="pytv-getup-")
    mov, repo, units, bin_ = (os.path.join(top, x) for x in ("site", "pytv", "units", "bin"))
    for d in (os.path.join(mov, "chan_01"), units, bin_, os.path.join(top, "lib")):
        os.makedirs(d)
    fp = os.path.join(top, "lib", "a.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=4", "-c:v", "libx264", "-preset", "ultrafast", fp], check=True)
    os.symlink(fp, os.path.join(mov, "chan_01", "a.mp4"))
    build_all_playlists(mov)
    # the working tree as it is, with stand-ins for what needs root
    shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns(".venv", ".git", "movies", "test_movies", "*.log", "__pycache__"))
    os.symlink(os.path.join(ROOT, ".venv"), os.path.join(repo, ".venv"))
    tab = os.path.join(top, "tab")
    with open(os.path.join(top, "head"), "w") as f:
        f.write("1\n")
    for n, text in (("crontab", f'if [ "$1" = -l ]; then cat {tab} 2>/dev/null || {{ echo "no crontab" >&2; exit 1; }}; else cat > {tab}; fi'),
                    ("sudo", f'echo "$@" >> {top}/sudo; case "$*" in *machines.sh*) exec "$@" ;; esac'),
                    ("systemctl", f"echo {repo}"), ("git", f'case "$1" in rev-parse) cat {top}/head ;; pull) [ ! -e {top}/newer ] || mv {top}/newer {top}/head ;; esac'),
                    # every package is there but the ones named in the file "lacks"
                    ("dpkg-query", f'for p; do :; done; grep -qxF "$p" {top}/lacks 2>/dev/null || echo "install ok installed"')):
        with open(os.path.join(bin_, n), "w") as f:
            f.write("#!/bin/sh\n" + text + "\n")
        os.chmod(os.path.join(bin_, n), 0o755)
    bed = Bed(top, mov, repo)
    os.environ["PYTV_SYNC_USER"] = bed.user
    port = str(bed.port)

    def run(home, *answers, args=()):
        env = {**os.environ, "HOME": os.path.join(top, home), "PATH": bin_ + os.pathsep + os.environ["PATH"],
               "PYTV_UNITS": units, "PYTV_MOVIES_PATH": os.path.join(top, home, "movies")}
        os.makedirs(env["HOME"], exist_ok=True)
        r = subprocess.run(["bash", os.path.join(repo, "sync.sh"), *args], input="".join(a + "\n" for a in answers),
                           capture_output=True, text=True, env=env, timeout=70)
        return r.returncode, r.stdout + r.stderr

    def plays(home):
        return timeline_id(ChannelManager(os.path.join(top, home, "movies"), write=False).channels[1])
    want = timeline_id(ChannelManager(mov, write=False).channels[1])

    print("a backup web server")
    # what the web download left: settings with a password, and its line in the crontab
    old = os.path.join(top, "srv", ".config", "pytv", "update.json")
    os.makedirs(os.path.dirname(old))
    with open(old, "w") as f:
        json.dump({"sites": ["https://tv.example.org"], "name": "backup", "password": "hunter2", "quality": "web"}, f)
    with open(tab, "w") as f:
        f.write("1 1 * * * mine\n0 4 * * * python utilities/kiosk_update.py # pytv kiosk_update\n")
    # Enter for each default; a mistyped address first; then "no, ask again"
    rc, out = run("srv", "", "not an address", "127.0.0.1", port, "", "", "no", "", "", "", "", "yes", "", "", "", "yes")
    check("set up by answering, let in by one login there, in step", rc == 0 and "ready: every video is here" in out and plays("srv") == want, out)
    check("let in once, by name", bed.keys().count("\n") == 1 and " pytv-backup" in bed.keys(), bed.keys())
    check("the old password is gone, the old nightly line replaced", "hunter2" not in open(old).read() and "kiosk_update.py" not in open(tab).read()
          and open(tab).read().startswith("1 1 * * * mine\n") and open(tab).read().count("\n") == 2, open(tab).read())
    check("it offered the web server, with its setup page", "setup_server.sh --setup-always" in open(os.path.join(top, "sudo")).read(), out)
    conf = json.load(open(os.path.join(top, "srv", ".config", "pytv", "update.json")))
    check("fetches what a web server needs", (conf["quality"], conf["name"]) == ("web", "backup"), conf)
    check("every night, as answered", "0 4 * * *" in open(tab).read())
    rc, out = run("srv", "")
    check("next time: Enter, and it is up to date", rc == 0 and "up to date" in out, out)
    rc, out = run("srv", args=("--now",))
    check("--now: no question", rc == 0 and "up to date" in out and "What would" not in out, out)
    rc, out = run("srv", "night", "often")
    check("every 5 minutes instead", rc == 0 and "every 5 minutes" in out and "*/5 * * * *" in open(tab).read() and "0 4 * * *" not in open(tab).read(), (out, open(tab).read()))
    # what cron would run
    line = next(x for x in open(tab).read().splitlines() if "sync_client" in x).split(" * * * * ", 1)[1].split(" # ")[0]
    log = os.path.join(repo, "pytv-update.log")
    cron = lambda: subprocess.run(["sh", "-c", line], cwd="/", env={**os.environ, "HOME": os.path.join(top, "srv"), "PATH": bin_ + ":/usr/bin:/bin"}, capture_output=True, text=True, timeout=60)   # noqa: E731
    r = cron()
    check("cron's line works and leaves its words", r.returncode == 0 and "up to date" in open(log).read(), (r, os.path.exists(log) and open(log).read()))
    with open(os.path.join(top, "srv", "movies", ".pytv-update.lock"), "w") as held, open(log, "w") as f:
        fcntl.flock(held, fcntl.LOCK_EX)
        f.write("of a long one\n")
        f.flush()
        cron()
        check("while a long one runs: its words stay", open(log).read() == "of a long one\n")
    rc, out = run("srv", "night", "")
    check("asked again: Enter keeps it", "*/5 * * * *" in open(tab).read(), out)
    rc, out = run("srv", "night", "no")
    check("every night: off again", rc == 0 and "every night: off" in out and "sync_client" not in open(tab).read(), out)

    stamp = os.path.join(top, "srv", "movies", ".pytv-changed")
    was = os.stat(stamp).st_mtime_ns
    rc, out = run("srv", args=("--now",))
    check("no new code: nothing is told to start again", "is updated" not in out and os.stat(stamp).st_mtime_ns == was, out)
    with open(os.path.join(top, "newer"), "w") as f:
        f.write("2\n")
    rc, out = run("srv", args=("--now",))
    check("new code, no new channels: the website is told", rc == 0 and "PyTV itself is updated" in out and "up to date" in out and os.stat(stamp).st_mtime_ns > was, out)

    print("programs missing here")
    os.remove(os.path.join(top, "sudo"))
    with open(os.path.join(top, "lacks"), "w") as f:
        f.write("cron\nrsync\n")
    rc, out = run("srv", args=("--now",))
    check("--now: said, not installed", rc == 0 and "not installed: rsync cron" in out and not os.path.exists(os.path.join(top, "sudo")), out)
    rc, out = run("srv", "yes", "")
    check("asked: only those installed, then on as ever", rc == 0 and "up to date" in out
          and "apt-get install -y rsync cron\n" in open(os.path.join(top, "sudo")).read(), out)
    os.remove(os.path.join(top, "lacks"))

    print("a kiosk")
    open(os.path.join(top, "sudo"), "w").close()
    # a name that is taken: another one asked for
    rc, out = run("kio", "kiosk", "all", "127.0.0.1", port, "backup", "", "", "login", "", "no", "foyer", "", "", "")
    check("set up by answering, in step", rc == 0 and plays("kio") == want, out)
    check("a name in use stays with its machine", " pytv-backup" in bed.keys() and " pytv-foyer" in bed.keys() and bed.keys().count("\n") == 2, (out, bed.keys()))
    check("no web server offered, nothing every night unless asked", "setup_server" not in open(os.path.join(top, "sudo")).read() and "sync_client" not in open(tab).read(), out)
    cf = os.path.join(top, "kio", ".config", "pytv", "update.json")
    rc, out = run("kio", "change", "", "480", "", "", "", "yes", "", "", "")
    check("settings changed: no login asked for again", rc == 0 and "Logging in" not in out and "let this machine in" not in out
          and json.load(open(cf))["quality"] == "480", out)
    check("… every night now on", "0 4 * * *" in open(tab).read(), out)
    rc, out = run("kio", "change", "", "", "", "", "", "", "", "", "")
    check("Enter keeps everything, every night too", rc == 0 and "Logging in" not in out and "0 4 * * *" in open(tab).read()
          and {k: json.load(open(cf))[k] for k in ("host", "port", "name", "quality")}
          == {"host": "127.0.0.1", "port": int(port), "name": "foyer", "quality": "480"}, out)
    bed.machines(answers="foyer\nyes\n@end\n")
    rc, out = run("kio", "")
    check("taken off on the main server: gets nothing more, says so", rc != 0 and "⚠" in out and " pytv-foyer" not in bed.keys(), out)
    rc, out = run("kio", "change", "", "", "", "", "", "no", "", "login", "", "", "")
    check("… let in again by one login", rc == 0 and "Logging in" in out and " pytv-foyer" in bed.keys(), out)
    rc, out = run("pas", "kiosk", "all", "127.0.0.1", port, "hall", "", "", "paste", "", "stop")
    line = next((x for x in out.splitlines() if x.startswith("sudo bash machines.sh --add hall")), "")
    check("a line to run there instead; not run yet: said, nothing fetched", rc == 2 and "ssh-ed25519" in line and "didn't work yet" in out
          and not os.path.exists(os.path.join(top, "pas", ".config", "pytv", "update.json")), out)
    rc, out = bed.machines("--add", "hall", line.split("'")[1])
    check("the line works as it is", rc == 0 and " pytv-hall" in bed.keys(), (line, out))
    rc, out = run("pas", "kiosk", "all", "127.0.0.1", port, "hall", "", "", "", "")
    check("run there: straight on, no login", rc == 0 and plays("pas") == want and "Logging in" not in out, out)
    rc, out = run("none", "", "127.0.0.1", port, "", "", "stop")
    check("stopped: nothing changed", rc == 2 and not os.path.exists(os.path.join(top, "none", "movies")) and not os.path.exists(os.path.join(top, "none", ".config")), out)
    bed.close()
    shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
