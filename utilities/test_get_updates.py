#!/usr/bin/env python3
"""
test_get_updates.py – get_updates.sh asks for everything: a new backup web
server and a kiosk set up by answering its questions, a wrong password, the
next run, changing one's mind.  Its own clone, home, crontab and services.

    .venv/bin/python utilities/test_get_updates.py      Exit code 0 = all pass.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import kiosks  # noqa: E402
import web_player  # noqa: E402
from channel_manager import ChannelManager, timeline_id  # noqa: E402
from playlist_builder import build_all_playlists  # noqa: E402

fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-900:]}]" if not ok else ""))
    fails += not ok


def main() -> int:
    top = tempfile.mkdtemp(prefix="pytv-getup-")
    kiosks.FILE = os.path.join(top, ".kiosks.json")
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
    for n, text in (("crontab", f'if [ "$1" = -l ]; then cat {tab} 2>/dev/null || {{ echo "no crontab" >&2; exit 1; }}; else cat > {tab}; fi'),
                    ("sudo", f'echo "$@" >> {top}/sudo'), ("git", "true"),
                    # every package is there but the ones named in the file "lacks"
                    ("dpkg-query", f'for p; do :; done; grep -qxF "$p" {top}/lacks 2>/dev/null || echo "install ok installed"')):
        with open(os.path.join(bin_, n), "w") as f:
            f.write("#!/bin/sh\n" + text + "\n")
        os.chmod(os.path.join(bin_, n), 0o755)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    threading.Thread(target=lambda: web_player.serve(port, ChannelManager(mov), False, "127.0.0.1"), daemon=True).start()
    time.sleep(1)
    site = f"http://127.0.0.1:{port}"

    def run(home, *answers, args=()):
        env = {**os.environ, "HOME": os.path.join(top, home), "PATH": bin_ + os.pathsep + os.environ["PATH"],
               "PYTV_UNITS": units, "PYTV_MOVIES_PATH": os.path.join(top, home, "movies")}
        os.makedirs(env["HOME"], exist_ok=True)
        r = subprocess.run(["bash", os.path.join(repo, "get_updates.sh"), *args], input="".join(a + "\n" for a in answers),
                           capture_output=True, text=True, env=env, timeout=40)
        return r.returncode, r.stdout + r.stderr

    def plays(home):
        return timeline_id(ChannelManager(os.path.join(top, home, "movies"), write=False).channels[1])
    want = timeline_id(ChannelManager(mov, write=False).channels[1])

    pw = kiosks.add("backup")
    print("a backup web server")
    # Enter for each default; a mistyped address first; then "no, ask again"
    rc, out = run("srv", "", "not an address", site, "", "", "no", "", "", "", "yes", "", "wrong", pw, "yes")
    check("set up by answering, in step", rc == 0 and "ready: every video is here" in out and plays("srv") == want, out)
    check("a wrong password: said why, asked again", "name or password is wrong" in out, out)
    check("the password never shows", pw not in out, out)
    check("it offered the web server, with its setup page", "setup_server.sh --setup-always" in open(os.path.join(top, "sudo")).read(), out)
    conf = json.load(open(os.path.join(top, "srv", ".config", "pytv", "update.json")))
    check("fetches what a web server needs", (conf["quality"], conf["name"]) == ("web", "backup"), conf)
    check("every night, as answered", "0 4 * * *" in open(tab).read())
    rc, out = run("srv", "")
    check("next time: Enter, and it is up to date", rc == 0 and "up to date" in out, out)
    rc, out = run("srv", args=("--now",))
    check("--now: no question", rc == 0 and "up to date" in out and "What would" not in out, out)
    rc, out = run("srv", "night", "no")
    check("every night: off again", rc == 0 and "every night: off" in out and "kiosk_update" not in open(tab).read(), out)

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
    os.remove(os.path.join(top, "sudo"))
    pw = kiosks.add("foyer")
    rc, out = run("kio", "kiosk", "all", site, "foyer", "", "", pw)
    check("set up by answering, in step", rc == 0 and plays("kio") == want, out)
    check("no web server offered, nothing every night unless asked", not os.path.exists(os.path.join(top, "sudo")) and "kiosk_update" not in open(tab).read(), out)
    cf = os.path.join(top, "kio", ".config", "pytv", "update.json")
    rc, out = run("kio", "change", "", "480", "", "", "yes", "")
    check("settings changed: no password asked for again", rc == 0 and "Password for" not in out
          and json.load(open(cf))["quality"] == "480" and json.load(open(cf))["password"] == pw, out)
    check("… every night now on", "0 4 * * *" in open(tab).read(), out)
    rc, out = run("kio", "change", "", "", "", "", "", "")
    check("Enter keeps everything, every night too", rc == 0 and "Password for" not in out and json.load(open(cf))["quality"] == "480"
          and "0 4 * * *" in open(tab).read(), out)
    rc, out = run("kio", "change", "", "", f"http://localhost:{port}", "", "", "", pw)
    check("another address: the old password isn't sent there, it asks", rc == 0 and 'Password for "foyer"' in out, out)
    pw = kiosks.add("foyer")
    rc, out = run("kio", "change", "", "", "", "", "", "", pw)
    check("not accepted any more: said, and asked", rc == 0 and "name or password is wrong" in out and "Password for" in out
          and json.load(open(cf))["password"] == pw and pw not in out, out)
    rc, out = run("none", "", site, "", "", "stop")
    check("stopped: nothing changed", rc == 2 and not os.path.exists(os.path.join(top, "none", "movies")) and not os.path.exists(os.path.join(top, "none", ".config")), out)
    shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
