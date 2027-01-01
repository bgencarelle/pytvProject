#!/usr/bin/env python3
"""
test_kiosk.py – kiosk.sh: a clone, in any folder, plays a server's channels;
and the backup server it asks when the main one is down – never for channels
older than those it has.  Two servers of its own (sync_bed.py), its own home.

    .venv/bin/python utilities/test_kiosk.py      Exit code 0 = all pass.
"""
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
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-1200:]}]" if not ok else ""), flush=True)
    fails += not ok


def main() -> int:
    top = tempfile.mkdtemp(prefix="pytv-kiosk-")
    mov, src, bin_, kio, srv = (os.path.join(top, x) for x in ("site", "src", "bin", "kio", "srv"))
    for d in (os.path.join(mov, "chan_01"), bin_, os.path.join(top, "lib"), kio, srv):
        os.makedirs(d)
    for n, secs in (("a", 4), ("b", 3)):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=320x240:r=25:d={secs}", "-c:v", "libx264",
                        "-preset", "ultrafast", os.path.join(top, "lib", n + ".mp4")], check=True)
    os.symlink(os.path.join(top, "lib", "a.mp4"), os.path.join(mov, "chan_01", "a.mp4"))
    build_all_playlists(mov)
    shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns(".venv", ".git", "movies", "test_movies", "*.log", "__pycache__"))
    os.symlink(os.path.join(ROOT, ".venv"), os.path.join(src, ".venv"))
    kdir = os.path.join(kio, "some where", "tv")               # the clone: any folder
    os.makedirs(os.path.dirname(kdir))
    shutil.copytree(src, kdir, symlinks=True)
    with open(os.path.join(kdir, "runPytv.sh"), "w") as f:
        f.write(f"echo playing > {top}/plays\n")
    # no git, crontab, sudo, systemctl of this machine
    for n, text in (("git", 'case "$1" in rev-parse) echo 1 ;; esac'),
                    ("crontab", f'if [ "$1" = -l ]; then cat {top}/tab 2>/dev/null || {{ echo "no crontab" >&2; exit 1; }}; else cat > {top}/tab; fi'),
                    ("sudo", f'echo "$@" >> {top}/sudo; case "$*" in *machines.sh*) exec "$@" ;; esac'),
                    ("systemctl", f"echo {src}"), ("dpkg-query", 'echo "install ok installed"')):
        with open(os.path.join(bin_, n), "w") as f:
            f.write("#!/bin/sh\n" + text + "\n")
        os.chmod(os.path.join(bin_, n), 0o755)
    bed = Bed(top, mov, src)
    os.makedirs(os.path.join(top, "two"))
    two = Bed(os.path.join(top, "two"), os.path.join(srv, "movies"), src)
    os.environ["PYTV_SYNC_USER"] = bed.user

    def env(home):
        return {**os.environ, "HOME": home, "PATH": bin_ + os.pathsep + os.environ["PATH"],
                "PYTV_UNITS": os.path.join(top, "none"), "PYTV_MOVIES_PATH": os.path.join(home, "movies")}

    def sh(home, *cmd, answers=(), screen=""):
        r = subprocess.run(["bash", *cmd], input="".join(a + "\n" for a in answers), capture_output=True, text=True, cwd="/",
                           env={**env(home), "DISPLAY": screen, "WAYLAND_DISPLAY": ""}, timeout=70)
        return r.returncode, r.stdout + r.stderr

    def client(home, *args):
        r = subprocess.run([os.path.join(ROOT, ".venv", "bin", "python"), os.path.join(src, "utilities", "sync_client.py"),
                            "--movies", os.path.join(home, "movies"), *args],
                           capture_output=True, text=True, env=env(home), timeout=70)
        return r.returncode, r.stdout + r.stderr

    def tl(movies):
        return timeline_id(ChannelManager(movies, write=False).channels[1])

    state = lambda: json.load(open(os.path.join(kio, "movies", ".pytv-update.json")))  # noqa: E731
    try:
        # the backup server, in step with the main one
        bed.machines("--add", "backup", client(srv, "--key")[1].strip())
        rc, out = client(srv, "--setup", "--host", "127.0.0.1", "--port", str(bed.port), "--name", "backup", "--quality", "web")
        rc2, out2 = client(srv)
        check("a backup server, in step", rc == rc2 == 0 and tl(os.path.join(srv, "movies")) == tl(mov), out + out2)

        print("kiosk.sh in a clone")
        two.machines("--add", "foyer", client(kio, "--key")[1].strip())     # let in there beforehand
        # size, address and port (given: Enter), name, by itself, right; login, its name; backup: yes, address, port; autostart: Enter; play: Enter
        rc, out = sh(kio, os.path.join(kdir, "kiosk.sh"), "--from", "127.0.0.1", "--port", str(bed.port),
                     answers=("all", "", "", "foyer", "", "", "login", "", "yes", "localhost", str(two.port), "", ""), screen=":9")
        check("a kiosk, in step", rc == 0 and "ready: every video is here" in out and tl(os.path.join(kio, "movies")) == tl(mov), out)
        check("not asked what it is, nor whether to install", "What is this machine" not in out and "Install it now" not in out, out)
        conf = json.load(open(os.path.join(kio, ".config", "pytv", "update.json")))
        check("both servers are known", (conf["host"], conf["port"], conf.get("backup")) ==
              ("127.0.0.1", bed.port, {"host": "localhost", "port": two.port}), conf)
        auto, size = (os.path.join(kio, *x) for x in ((".local", "bin", "pytv-autostart"), (".config", "pytv", "machine.json")))
        check("and it plays, the size that was fetched", os.path.exists(os.path.join(top, "plays")) and json.load(open(size))["quality"] == "source", out)
        check("somebody's own computer: nothing starts by itself unless asked", not os.path.exists(auto), out)
        os.remove(os.path.join(top, "plays"))
        rc, out = sh(kio, os.path.join(kdir, "kiosk.sh"), answers=("", ""), screen=":9")
        check("after that: Enter, Enter, and it plays", rc == 0 and "up to date" in out and os.path.exists(os.path.join(top, "plays")), out)
        os.remove(os.path.join(top, "plays"))
        with open(os.path.join(bin_, "raspi-config"), "w") as f:          # a Raspberry Pi
            f.write("#!/bin/sh\n")
        os.chmod(os.path.join(bin_, "raspi-config"), 0o755)
        rc, out = sh(kio, os.path.join(kdir, "kiosk.sh"), answers=("change", "480", "", "", "", "", "", "", "", "", "yes"))
        check("another size, and by itself: everything else by Enter", rc == 0 and "is in" in out
              and "PYTV_LOCAL_QUALITY=480" in open(auto).read() and "some\\ where/tv" in open(auto).read() and json.load(open(size))["quality"] == "480"
              and "do_boot_behaviour B4" in open(os.path.join(top, "sudo")).read()
              and json.load(open(os.path.join(kio, ".config", "pytv", "update.json"))).get("backup") == conf["backup"], out)

        check("no screen (over SSH): says how to play", "on this computer's own screen" in out and not os.path.exists(os.path.join(top, "plays")), out)
        rc, out = sh(srv, os.path.join(src, "kiosk.sh"))
        check("a web server isn't made a kiosk", rc == 1 and "web server" in out and "Nothing done" in out
              and json.load(open(os.path.join(srv, ".config", "pytv", "update.json")))["quality"] == "web", out)
        fp = os.path.join(srv, "movies", ".pytv-update.json")      # a backup server set up before this was kept
        st = json.load(open(fp))
        with open(fp, "w") as f:
            json.dump({k: v for k, v in st.items() if k != "as_of"}, f)
        sys.path.insert(0, src)
        import sync_server
        unknown = sync_server.as_of(os.path.join(srv, "movies"))
        rc, out = client(srv)
        check("how new they are: unknown until it asked the main server again", unknown is None and rc == 0 and "up to date" in out
              and sync_server.as_of(os.path.join(srv, "movies")) == sync_server.as_of(mov) == st["as_of"], (unknown, out))

        print("the main server is down")
        as_main, stamp = state(), os.path.join(kio, "movies", ".pytv-changed")
        was = os.stat(stamp).st_mtime_ns
        bed.close()
        rc, out = client(kio)
        check("the same channels on the backup: nothing starts again", rc == 0 and "asking the backup server" in out and "up to date" in out
              and os.stat(stamp).st_mtime_ns == was and state() == as_main, out)
        fp = next(os.path.join(d, n) for d, _, ns in os.walk(os.path.join(kio, "movies", "library")) for n in ns if n == "a.mp4")
        os.remove(fp)
        rc, out = client(kio)
        check("a video missing here comes from the backup", rc == 0 and os.path.isfile(fp), out)
        with open(os.path.join(kio, "movies", ".pytv-update.json"), "w") as f:
            json.dump({**as_main, "as_of": as_main["as_of"] + 60}, f)
        rc, out = client(kio)
        check("the backup's channels are older: kept", rc == 0 and ": kept" in out and os.stat(stamp).st_mtime_ns == was, out)
        with open(os.path.join(kio, "movies", ".pytv-update.json"), "w") as f:
            json.dump({**as_main, "as_of": as_main["as_of"] - 60, "version": "x"}, f)
        rc, out = client(kio)
        check("the backup's are newer: taken", rc == 0 and "a new schedule" in out and state()["as_of"] == as_main["as_of"]
              and state()["from"] == "localhost", out)
        new = os.path.join(top, "new")
        two.machines("--add", "new", client(new, "--key")[1].strip())
        rc, out = client(new, "--setup", "--host", "localhost", "--port", str(two.port), "--name", "new", "--quality", "all")
        rc2, out2 = client(new)
        check("a new kiosk from the backup server alone", rc == rc2 == 0 and tl(os.path.join(new, "movies")) == tl(mov), out + out2)

        print("refused is not down")
        two.machines(answers="foyer\nyes\n@end\n")
        rc, out = client(kio)
        check("both gone: says so, plays on", rc == 2 and "plays on as it is" in out, out)
        with open(os.path.join(kio, ".config", "pytv", "update.json"), "w") as f:      # taken off there, the other still lets it in
            json.dump({**conf, "host": "localhost", "port": two.port, "backup": {"host": "127.0.0.1", "port": two.port}}, f)
        rc, out = client(kio)
        check("taken off on the main server: the backup isn't asked", rc == 2 and "asking the backup" not in out, out)
        rc, out = client(kio, "--no-backup")
        check("--no-backup", rc == 0 and "backup" not in json.load(open(os.path.join(kio, ".config", "pytv", "update.json"))), out)
    finally:
        for b in (bed, two):
            b.close()
        shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
