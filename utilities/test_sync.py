#!/usr/bin/env python3
"""
test_sync.py – a kiosk fetches its channels from the main server over SSH with
a key of its own (machines.sh, sync_server.py, sync_client.py): the key does
nothing else; the schedule first, then only the videos it lacks, the smallest
first, each playing once it is here; on from where it was cut off.  Another
web server likewise.  A real sshd, on a port of its own.

    .venv/bin/python utilities/test_sync.py      Exit code 0 = all pass.
"""
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
import sync_client as ku  # noqa: E402
import sync_server  # noqa: E402
import web_player  # noqa: E402
from channel_manager import ChannelManager, timeline_id  # noqa: E402
from channels_bed import channel  # noqa: E402
from channels_file import load  # noqa: E402
from sync_bed import Bed  # noqa: E402

fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[:400]}]" if not ok else ""))
    fails += not ok


def quiet(f, *a, **k):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            got = f(*a, **k)
        except (ku.Stop, ValueError) as e:
            got = e
    return got, out.getvalue()


def main() -> int:
    top = tempfile.mkdtemp(prefix="pytv-kiosk-")
    lib, mov, there = (os.path.join(top, x) for x in ("lib", "movies", "kiosk"))
    for d in (lib, mov):
        os.makedirs(d)
    for i, n in enumerate(("a", "b", "c", "x")):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=320x240:r=25:d={4 + i}", "-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", os.path.join(lib, n + ".mp4")], check=True)
    with open(os.path.join(mov, "pytv.json"), "w") as f:
        json.dump({"remote_key": "do-not-give-away"}, f)
    # lighter copies of a and b, as web_copies.py leaves them (the hidden one's too)
    index = {}
    for n, sizes in (("a", (480, 360)), ("b", (480,)), ("x", (360,))):
        real = os.path.realpath(os.path.join(lib, n + ".mp4"))
        so, rungs = os.stat(real), {}
        for h in sizes:
            f = f"{n}-{h}.mp4"
            os.makedirs(os.path.join(mov, ".web"), exist_ok=True)
            with open(os.path.join(mov, ".web", f), "wb") as g:
                g.write((n + str(h)).encode() * h * (5 if n == "a" else 1))      # (a's are bigger than b's)
            rungs[str(h)] = {"file": f, "height": h, "kbps": h}
        index[real] = {"src": {"size": so.st_size, "mtime_ns": so.st_mtime_ns}, "orig": {"height": 1080, "kbps": 9000}, "rungs": rungs}
    with open(os.path.join(mov, ".web", "index.json"), "w") as f:
        json.dump(index, f)
    plays_ = lambda *ns: channel(mov, 1, *(os.path.join(lib, n + ".mp4") for n in ns))     # noqa: E731
    plays_("a", "b")
    channel(mov, "~secret", os.path.join(lib, "x.mp4"))

    print("the main server lets a machine in")
    # making the account needs root, so it isn't run here: its line is checked
    # (useradd refuses a ":" in a comment, and stops the first login there)
    line = [x for x in open(os.path.join(ROOT, "machines.sh"), encoding="utf-8") if x.strip().startswith("useradd ")]
    words = shlex.split(line[0].split("||")[0]) if len(line) == 1 else []
    check("the account's line: nothing useradd refuses", "--comment" in words and not any(":" in w or "\n" in w for w in words), line)
    bed = Bed(top, mov)
    os.environ["PATH"] = bed.bin + os.pathsep + os.environ["PATH"]
    ku.ACCOUNT = bed.user
    ku.CONF, ku.KEY = os.path.join(top, "conf", "update.json"), os.path.join(top, "conf", "sync_key")
    pub = ku.key()
    check("a key of its own, for itself alone, the same when asked again", pub.startswith("ssh-ed25519 ") and ku.key() == pub
          and os.stat(ku.KEY).st_mode & 0o77 == 0)
    want = types.SimpleNamespace(host="127.0.0.1", port=bed.port, name="foyer", quality="all")
    got, out = quiet(ku.setup, want)
    check("not let in yet: said, nothing kept", isinstance(got, ku.Stop) and "denied" in str(got) and not os.path.exists(ku.CONF), got)
    for name, key in (("a b", pub), ("../x", pub), ("", pub), ("-x", pub), ("x" * 40, pub), ("ok", "ssh-rsa AAAA"), ("ok", "ssh-ed25519 AA\"A"),
                      ("ok", 'command="sh" ' + pub)):
        rc, out = bed.machines("--add", name, key)
        check(f"refused: {name[:6]!r} {key[:14]}", rc == 1 and "⚠" in out and pub.split()[1] not in bed.keys(), out)
    rc, out = bed.machines("--add", "foyer", pub)
    check("let in: tied to the one program, no terminal, no forwarding", rc == 0 and bed.keys().startswith('restrict,command="') and bed.keys().count("\n") == 1, (out, bed.keys()))
    rc, out = bed.machines("--add", "foyer", pub)
    check("again: still one key", rc == 0 and "already" in out and bed.keys().count("\n") == 1, out)
    rule = open(os.path.join(bed.top, "sudoers")).read()
    check("sudo: that program alone, as PyTV's user, never root", "NOPASSWD: " in rule and "sync_server.py" in rule and f"ALL=({bed.user})" in rule
          and rule.count("NOPASSWD") == 1, rule)

    def ssh(*cmd, opts=()):
        r = subprocess.run([*ku.ssh({"port": bed.port}), *opts, f"{bed.user}@127.0.0.1", *cmd], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        return r.returncode, r.stdout, r.stderr.decode()
    rc, raw, err = ssh("pytv-channels all")
    ls = json.loads(raw)
    names = [f[1] for f in ls["files"]]
    check("with it: the list, without the hidden channel's video", rc == 0 and sum(n.endswith(("a.mp4", "b.mp4")) for n in names) == 2
          and not any(n.endswith("x.mp4") for n in names), names)

    print("the key does nothing else")
    some = ls["files"][0][0]
    base = "rsync --server --sender -tLe.LsfxCIvu . "
    secret = os.path.join(top, "secret.txt")
    with open(secret, "w") as f:
        f.write("private")
    for bad in ("", "sh", "id", "cat " + secret, "pytv-channels all; id", "pytv-channels all\nid", "pytv-channels $(id)", "pytv-channels 999", "scp -f " + secret, "/usr/lib/openssh/sftp-server",
                base + secret, base + "../../pytv.json", base + f"all/f/{some}/../../../../pytv.json", base + "all/f/", base + f"all/f/{some} /etc/passwd",
                f"rsync --server -tLe.LsfxCIvu . all/f/{some}", f"rsync --server --sender --daemon . all/f/{some}", f"rsync --server --sender -tL --rsh=id . all/f/{some}",
                f"rsync --server --sender -rtL . all/f/{some}", f"rsync --server --sender -tL --log-file=/tmp/x . all/f/{some}", f"rsync --server --sender -tL --files-from=/etc/passwd . all/f/{some}",
                f"rsync --server --sender -stL . all/f/{some}", f"rsync --server --sender -tL --remove-source-files . all/f/{some}"):
        rc, o, e = ssh(*([bad] if bad else []))
        check(f"refused: {bad[:70]!r}", rc != 0 and not o and "only fetches" in e, (rc, o[:80], e))
    rc, o, e = ssh("sftp", opts=("-s",))
    check("refused: sftp", rc != 0 and not o, (rc, o, e))
    r_ = subprocess.run(["rsync", "-t", "-e", ku.shlex.join(ku.ssh({"port": bed.port})), secret, f"{bed.user}@127.0.0.1:{mov}/put"], capture_output=True, stdin=subprocess.DEVNULL)
    check("nothing can be put there", r_.returncode != 0 and not os.path.exists(os.path.join(mov, "put")))
    p = subprocess.run([*ku.ssh({"port": bed.port}), "-o", "ClearAllForwardings=no", "-W", f"127.0.0.1:{bed.port}", f"{bed.user}@127.0.0.1"], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    check("no way through to other ports", b"SSH-2.0" not in p.stdout, p)

    print("the kiosk")
    c, out = quiet(ku.setup, want)
    check("set up", c is None and "lets this machine" in out, (c, out))
    c = json.load(open(ku.CONF))
    check("a look: something new, nothing fetched", quiet(ku.update, c, there, True)[0] == 10 and not os.path.exists(os.path.join(there, "channels.json")))
    # cut off in the middle of a video
    cut = next(f for f in ls["files"] if f[1].endswith("a.mp4"))
    coming = os.path.join(os.path.realpath(there), ku.COMING)
    os.makedirs(coming)
    with open(os.path.join(lib, "a.mp4"), "rb") as f, open(os.path.join(coming, cut[0]), "wb") as g:
        g.write(f.read(cut[2] * 9 // 10))
    open(os.path.join(coming, "0" * 28), "w").close()       # … and one nobody wants any more
    stage = os.path.join(os.path.realpath(there), ku.STAGE)
    site_ch = ChannelManager(mov).channels[1]
    seen, came, kept = [], [], []
    fetch, ku.TELL = ku.fetch, 0

    def plays():
        m = ChannelManager(there)
        ch = m.channels.get(1)
        return ch and timeline_id(ch), [os.path.basename(f) for f in ch.files if m.missing(f)] if ch else None

    def look(c, files, movies, arrived):
        """What the kiosk plays before the first video and after each."""
        if any("/" in f[1] for f in files):
            seen.append(plays())
            kept.extend(os.listdir(os.path.join(movies, ku.COMING)))

        def one(f):
            arrived(f)
            if "/" in f[1]:
                came.append((f[1], f[2]))
                seen.append(plays())
        return fetch(c, files, movies, one)
    ku.fetch = look
    rc, out = quiet(ku.update, c, there, False)
    kiosk_ch = ChannelManager(there).channels.get(1)
    check("the schedule first: in step before the first video is here", seen and seen[0] == (timeline_id(site_ch), ["a.mp4", "b.mp4"]), (seen[:1], out))
    check("in step all the way", len({t for t, _ in seen}) == 1, seen)
    check("the smallest first", [n for _, n in came] == sorted(n for _, n in came) and len(came) == 5, came)
    check("each plays once it is here, not only at the end", [len(g) for _, g in seen] == sorted((len(g) for _, g in seen), reverse=True) and len(seen[2][1]) < 2, seen)
    check("done: the same timeline as the website, every video here", rc == 0 and timeline_id(kiosk_ch) == timeline_id(site_ch)
          and not any(ChannelManager(there).missing(f) for f in kiosk_ch.files), (rc, out))
    check("the cut-off video was kept to go on with, the other begun one not", kept == [cut[0]], kept)
    check("… and is whole", open(os.path.realpath(kiosk_ch.files[0]), "rb").read() == open(os.path.join(lib, "a.mp4"), "rb").read())
    site_json = open(os.path.join(there, "pytv.json")).read() if os.path.exists(os.path.join(there, "pytv.json")) else ""
    check("the site's remote key stays there; no staging left", "do-not-give-away" not in site_json and not os.path.exists(stage) and not os.path.exists(coming))
    open(bed.calls, "w").close()
    rc, out = quiet(ku.update, c, there, False)
    check("again: up to date, one question", rc == 0 and "up to date" in out and open(bed.calls).read().count("\n") == 1, out)

    print("every night by itself")
    # (a crontab of the test's own: this machine's is never touched)
    bin_, tab = bed.bin, os.path.join(top, "tab")
    with open(os.path.join(bin_, "crontab"), "w") as f:
        f.write(f'#!/bin/sh\n[ -e {top}/broken ] && {{ echo "cannot read" >&2; exit 1; }}\n'
                f'if [ "$1" = -l ]; then [ -e {tab} ] && cat {tab} || {{ echo "no crontab for you" >&2; exit 1; }}; else cat > {tab}; fi\n')
    os.chmod(os.path.join(bin_, "crontab"), 0o755)
    read = lambda: open(tab).read() if os.path.exists(tab) else ""      # noqa: E731
    check("off to begin with, and setting up didn't turn it on", "off" in quiet(ku.nightly, "", there)[1] and not read())
    with open(tab, "w") as f:
        f.write("5 5 * * * backup\n")
    out = quiet(ku.nightly, "4:00", there)[1]
    check("on: one line, at that time, the others kept", "at 04:00" in out and read().startswith("5 5 * * * backup\n0 4 * * * ")
          and read().count("\n") == 2, (out, read()))
    out = quiet(ku.nightly, "00:30", there)[1]
    check("another time: still one line", "at 00:30" in out and read().count("\n") == 2 and "\n30 0 * * * " in read(), (out, read()))
    out = quiet(ku.nightly, "5m", there)[1]
    check("every 5 minutes: one line, said so", "every 5 minutes" in out and "\n*/5 * * * * " in read() and read().count("sync_client") == 1 and "every 5 minutes" in quiet(ku.nightly, "", there)[1], (out, read()))
    check("7m doesn't fit into an hour: refused", isinstance(quiet(ku.nightly, "7m", there)[0], ku.Stop))
    quiet(ku.nightly, "00:30", there)
    check("not a time: refused, nothing changed", isinstance(quiet(ku.nightly, "25:00", there)[0], ku.Stop) and "\n30 0 * * * " in read())
    open(os.path.join(top, "broken"), "w").close()
    was = read()
    check("a crontab that can't be read is not written over", isinstance(quiet(ku.nightly, "off", there)[0], ku.Stop) and read() == was)
    os.remove(os.path.join(top, "broken"))
    check("off: only ours goes", "off" in quiet(ku.nightly, "off", there)[1] and read() == "5 5 * * * backup\n", read())

    plays_("a", "b", "c")
    came.clear()
    rc, out = quiet(ku.update, c, there, False)
    check("a video more: only that one comes", rc == 0 and len(came) == 1 and came[0][0].endswith("c.mp4"), (rc, out, came))
    check("in step again", timeline_id(ChannelManager(there).channels[1]) == timeline_id(ChannelManager(mov).channels[1]))

    print("broken off, and changed meanwhile")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=9", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", os.path.join(lib, "c.mp4")], check=True)        # c: another video by the same name
    plays_("b", "a", "c")

    def broken(c, files, movies, arrived):
        """The line goes down once the schedule is here."""
        if any("/" in f[1] for f in files):
            open(os.path.join(top, "down"), "w").close()
        return fetch(c, files, movies, arrived)
    ku.fetch, ku.TRIES = broken, 1
    ku.time = types.SimpleNamespace(**{**vars(time), "sleep": lambda s: time.sleep(min(s, .3))})
    rc, out = quiet(ku.update, c, there, False)
    m = ChannelManager(there)
    check("no video comes: in step all the same, with the one it had", rc == 1 and timeline_id(m.channels[1]) == timeline_id(ChannelManager(mov).channels[1])
          and [os.path.basename(f) for f in m.channels[1].files if m.missing(f)] == [], (rc, out))
    check("… and what was wrong", "no line" in out, out)
    got = quiet(ku.update, c, there, False)[0]
    check("no line at all: said, it plays on", isinstance(got, ku.Stop) and "no line" in str(got) and 1 in ChannelManager(there).channels, got)
    os.remove(os.path.join(top, "down"))
    ku.fetch = fetch
    rc, out = quiet(ku.update, c, there, False)
    m = ChannelManager(there)
    check("run again: the rest, and no new schedule", rc == 0 and "schedule" not in out and not any(m.missing(f) for f in m.channels[1].files), (rc, out))
    check("a file lost here comes again", (os.remove(os.path.join(there, ".web", "b-480.mp4")), quiet(ku.update, c, there, False)[0])[1] == 0
          and os.path.isfile(os.path.join(there, ".web", "b-480.mp4")))

    print("a kiosk from before channels.json")
    old, away = os.path.join(top, "old"), os.path.realpath(lib)[1:]
    os.makedirs(os.path.join(old, "chan_01")), os.makedirs(os.path.join(old, "library", away)), os.makedirs(os.path.join(old, ".web"))
    now = load(mov)
    pl = [(e["name"], now.length(e)) for e in now.get("1")["play"]]
    for n, _ in pl:                              # its originals where they came to then; b's only as a copy, its link leads nowhere
        at = os.path.join(old, "library", away, n)
        if n != "b.mp4":
            shutil.copy2(os.path.join(lib, n), at)
        os.symlink(at if n != "b.mp4" else "/nowhere/" + n, os.path.join(old, "chan_01", n))
    with open(os.path.join(old, "chan_01", "playlist.json"), "w") as f:
        json.dump({"files": [n for n, _ in pl], "durations_us": [us for _, us in pl], "cards": ["", "", ""]}, f)
    m = ChannelManager(old)
    check("updated, not synced yet: plays the same as ever", timeline_id(m.channels[1]) == timeline_id(ChannelManager(mov).channels[1])
          and [m.missing(f) for f in m.channels[1].files] == [n == "b.mp4" for n in m.channels[1].names], m.channels[1].files)
    ls = quiet(ku.ask, c)[0]["files"]
    for _, rel, size, ns in ls:
        if rel.startswith("pytv-copies/"):
            shutil.copy2(os.path.join(mov, ".web", rel.split("/", 1)[1]), os.path.join(old, ".web"))
    came.clear()
    ku.fetch = look
    was, there = there, old
    rc, out = quiet(ku.update, c, old, False)
    there, ku.fetch = was, fetch
    m = ChannelManager(old)
    check("synced: only the video it never had comes, the others are taken over", rc == 0 and [n for n, _ in came] == [f[1] for f in ls if f[1].endswith("/b.mp4")], (rc, came, out))
    check("in step, all here", timeline_id(m.channels[1]) == timeline_id(ChannelManager(mov).channels[1]) and not any(m.missing(f) for f in m.channels[1].files))
    r_ = subprocess.run([*ku.ssh({"port": bed.port}), f"{bed.user}@127.0.0.1", "pytv-list 480"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    check("one that wasn't updated is told so, and gets nothing", r_.returncode == 1 and not r_.stdout and "update it here" in r_.stderr, r_)
    own = os.path.join(top, "own")               # a server with the originals in a folder of its own
    os.makedirs(os.path.join(own, "library"))
    shutil.copytree(lib, os.path.join(top, "ours"))
    os.symlink(os.path.join(top, "ours"), os.path.join(own, "library", "lib"))
    with open(os.path.join(top, "ours", "a.mp4"), "ab") as f:
        f.write(b"!")
    mine = {n: os.stat(os.path.join(top, "ours", n)).st_mtime_ns for n in os.listdir(os.path.join(top, "ours"))}
    came.clear()
    ku.fetch, there = look, own
    rc, out = quiet(ku.update, c, own, False)
    ku.fetch, there = fetch, was
    check("originals in a folder of its own: used, not fetched, nothing there replaced", rc == 0 and not any(n.endswith((".mp4")) and n.startswith("originals/") for n, _ in came)
          and "left as it is" in out and mine == {n: os.stat(os.path.join(top, "ours", n)).st_mtime_ns for n in mine}, (rc, came, out))

    disk, whole = os.path.join(top, "disk"), os.path.join(top, "whole")     # … and one whose library is a link to a disk
    os.makedirs(os.path.join(disk, "mine")), os.makedirs(whole)
    shutil.copy2(os.path.join(lib, "a.mp4"), os.path.join(disk, "mine"))
    os.symlink(disk, os.path.join(whole, "library"))
    rc, out = quiet(ku.update, c, whole, False)
    m = ChannelManager(whole)
    check("a library that is a link to a disk: the videos go there, its own stay", rc == 0 and not any(m.missing(f) for f in m.channels[1].files)
          and os.path.isfile(os.path.join(disk, "mine", "a.mp4")) and os.path.islink(os.path.join(whole, "library")), (rc, out))

    asks = set(re.findall(r'SSH_ORIGINAL_COMMAND="([^"$]+)"', open(os.path.join(ROOT, "machines.sh")).read()))
    check("what machines.sh tries out when it is set up is answered", len(asks) == 1 and all(subprocess.run(
        [*ku.ssh({"port": bed.port}), f"{bed.user}@127.0.0.1", x], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.startswith('{"version"') for x in asks), asks)

    print("another web server")
    other = os.path.join(top, "server")
    # its best picture is 480p and every video has copies: the copies alone go over
    with open(os.path.join(mov, ".web", "index.json")) as f:
        index = json.load(f)
    so = os.stat(os.path.join(lib, "c.mp4"))
    with open(os.path.join(mov, ".web", "c-360.mp4"), "wb") as f:
        f.write(b"c" * 999)
    index[os.path.realpath(os.path.join(lib, "c.mp4"))] = {"src": {"size": so.st_size, "mtime_ns": so.st_mtime_ns}, "orig": {"height": 1080, "kbps": 9000},
                                                           "rungs": {"360": {"file": "c-360.mp4", "height": 360, "kbps": 360}}}
    with open(os.path.join(mov, ".web", "index.json"), "w") as f:
        json.dump(index, f)
    with open(os.path.join(mov, "pytv.json"), "w") as f:
        json.dump({"remote_key": "do-not-give-away", "max_quality": "480"}, f)
    _, out = quiet(ku.setup, types.SimpleNamespace(host="127.0.0.1", port=bed.port, name="foyer", quality="web"))
    w = json.load(open(ku.CONF))
    os.rename(lib, lib + ".away")               # the originals are nowhere for it
    seen.clear()
    ku.fetch = look
    there = other
    rc, out = quiet(ku.update, w, other, False)
    ku.fetch = fetch
    check("the schedule first here too, then a video at a time", seen and len(seen[0][1]) == 3 and len(seen[-1][1]) < 2 and len({t for t, _ in seen}) == 1, (seen, out))
    m, have = ChannelManager(other), web_player.web_copies(os.path.realpath(other))["map"]
    check("in step, the hidden channel too, every video here", rc == 0 and timeline_id(m.channels[1]) == timeline_id(ChannelManager(mov).channels[1])
          and not os.listdir(os.path.join(other, "library")) and "secret" in m.hidden and not web_player._missing_now(m), (rc, out))
    check("every size for its viewers", sorted(len(v) for v in have.values()) == [1, 1, 1, 2], have)
    room = ku.shutil.disk_usage
    ku.shutil.disk_usage = lambda p: types.SimpleNamespace(free=1000)
    rc, out = quiet(ku.update, w, os.path.join(top, "small"), False)
    ku.shutil.disk_usage = room
    check("no room: said, the schedule is there all the same", rc == 1 and "no room" in out and 1 in ChannelManager(os.path.join(top, "small")).channels, (rc, out))

    os.rename(lib + ".away", lib)
    there = os.path.join(top, "kiosk")
    # changed there between the list and the videos
    os.remove(os.path.join(there, ".web", "b-480.mp4"))
    n = []

    def late(c, files, movies, arrived):
        if any("/" in f[1] for f in files):
            n.append(1)
            if len(n) == 1:
                for d in os.listdir(os.path.join(mov, sync_server.STAGE, "all", "f")):
                    os.remove(os.path.join(mov, sync_server.STAGE, "all", "f", d))
                os.remove(os.path.join(mov, sync_server.STAGE, "all.json"))
        return fetch(c, files, movies, arrived)
    ku.fetch = late
    first, again = quiet(ku.update, c, there, False)[0], quiet(ku.update, c, there, False)[0]
    ku.fetch = fetch
    check("changed there meanwhile: noticed, the new list has it", (first, again) == (3, 0), (first, again))

    print("a web server that makes copies too")
    # (setup_server.sh: web_copies.py --auto runs after every Save and update, there and here)
    def copier(m, *a):
        return subprocess.run([sys.executable, os.path.join(ROOT, "utilities", "web_copies.py"), "--auto", "--min-free", "0", "--movies", m, *a],
                              capture_output=True, text=True).stdout
    names = lambda m: sorted(os.path.relpath(os.path.join(d, f), os.path.join(m, ".web")) for d, _, fs in os.walk(os.path.join(m, ".web") + "/") for f in fs if f.endswith(".mp4"))   # noqa: E731
    copier(mov)
    twin = os.path.join(top, "twin")
    rc, out = quiet(ku.update, w, twin, False)
    got = names(twin)
    check("set up", rc == 0 and got and got == names(mov), (rc, out, got, names(mov)))
    os.rename(lib, lib + ".away")
    copier(twin)
    check("its copy maker leaves the fetched names", names(twin) == got, names(twin))
    came.clear()
    ku.fetch, there = look, twin
    rc, out = quiet(ku.update, w, twin, False)
    check("so the next update fetches nothing", rc == 0 and "up to date" in out, out)
    # as they were left by the versions before: every copy in another folder, the index too
    ix = os.path.join(twin, ".web", "index.json")

    def shift(to, keep):
        with open(ix) as f:
            d = json.load(f)
        for e in [e for v in d.values() for e in v["rungs"].values()]:
            new = os.path.join(to, e["file"].split("/", 1)[-1])
            if new != e["file"] and os.path.isfile(os.path.join(twin, ".web", e["file"])):
                os.makedirs(os.path.dirname(os.path.join(twin, ".web", new)), exist_ok=True)
                (shutil.copy2 if keep else os.rename)(os.path.join(twin, ".web", e["file"]), os.path.join(twin, ".web", new))
            e["file"] = new
        with open(ix, "w") as f:
            json.dump(d, f)
    shift("mnt/x", False)
    check("(moved away)", not set(got) & set(names(twin)), names(twin))
    rc, out = quiet(ku.update, w, twin, False)
    have = web_player.web_copies(os.path.realpath(twin))["map"]
    m = ChannelManager(twin)
    check("copies here under other names are used, not fetched", rc == 0 and "here already" in out and not came and set(got) <= set(names(twin)), (rc, out, came))
    check("… and played by their new names", not web_player._missing_now(m) and all("mnt/x" not in str(x) for v in have.values() for x in v.values()), have)
    shift("library/y", True)                    # … and more than one set of them
    n = len(names(twin))
    out = copier(twin, "--clean")
    check("--clean: one set is left, every video plays", "removed" in out and len(names(twin)) == len(got) < n and not web_player._missing_now(ChannelManager(twin)), (out, n, names(twin)))
    rc, out = quiet(ku.update, w, twin, False)
    check("… and still nothing to fetch", rc == 0 and not came and not web_player._missing_now(ChannelManager(twin)), (rc, out, came))
    # its originals, lying in another folder of the library, moved to where the channels name them
    def rows():
        with open(ix) as f:
            return {k: {r: (e["file"], os.stat(os.path.join(twin, ".web", e["file"])).st_mtime_ns) for r, e in v["rungs"].items()} for k, v in json.load(f).items()}
    top_ = list(load(twin).data["videos"])[0].split("/")[0]
    far = os.path.join(twin, "library", "mnt", "x", top_)
    shutil.copytree(lib + ".away", far)
    for x in os.listdir(far):                   # (their date not to the last digit)
        os.utime(os.path.join(far, x), (time.time(), os.stat(os.path.join(far, x)).st_mtime // 1))
    copies = {n: os.stat(os.path.join(twin, ".web", n)).st_mtime_ns for n in names(twin)}
    os.rename(far, os.path.join(twin, "library", top_))
    os.remove(os.path.join(twin, ku.STATE))
    rc, out = quiet(ku.update, w, twin, False)
    said = copier(twin)
    now = {n: os.stat(os.path.join(twin, ".web", n)).st_mtime_ns for n in names(twin)}
    print("   ", out.replace("\n", " | "), "\n   ", said.replace("\n", " | "))
    check("originals moved into place: used, their copies kept, nothing fetched or made again", rc == 0 and not came and now == copies and " 0 to check/make" in said
          and "deleted" not in said and all(os.path.isfile(load(twin).at(x)) for x in load(twin).data["videos"]), (rc, out, came, said, set(now.items()) ^ set(copies.items())))
    check("… and they play", not web_player._missing_now(ChannelManager(twin)) and all(web_player.web_copies(os.path.realpath(twin))["map"].get(os.path.realpath(load(twin).at(x))) for x in load(twin).data["videos"]))
    shutil.rmtree(os.path.join(twin, "library", top_))

    # the copy maker at work while an update comes
    lock = ku.cb._IndexLock(twin)
    lock.__enter__()
    ku.cb._IndexLock.WAIT = 0
    for x in names(twin):                       # (one copy gone, under each of its names)
        if os.path.basename(x) == os.path.basename(got[0]):
            os.remove(os.path.join(twin, ".web", x))
    first = quiet(ku.update, w, twin, False)
    lock.__exit__()
    again = quiet(ku.update, w, twin, False)
    ku.cb._IndexLock.WAIT = 20
    ku.fetch, there = fetch, os.path.join(top, "kiosk")
    check("the copy maker busy: said, and put right the next time", first[0] == 1 and "running here" in first[1] and again[0] == 0
          and not web_player._missing_now(ChannelManager(twin)), (first, again))
    os.rename(lib + ".away", lib)

    print("taken off")
    other_key = pub.replace(pub.split()[1][-6:], "AAAAAA")
    bed.machines("--add", "attic", other_key)
    rc, out = bed.machines("--add", "foyer", other_key[:-6] + "BBBBBB", answers="no\n")
    check("a name in use: asked first, nothing changed", rc == 3 and pub.split()[1] in bed.keys(), out)
    rc, out = bed.machines(answers="foyer\nyes\n@end\n")
    check("the menu: who, and when last; one taken off, the other stays", "last asked: 20" in out and pub.split()[1] not in bed.keys() and " pytv-attic" in bed.keys(), out)
    rc, out = quiet(ku.update, c, there, False)
    check("refused, and it plays on as it is", isinstance(rc, ku.Stop) and "denied" in str(rc)
          and len(ChannelManager(there).channels[1].files) == len(ChannelManager(mov).channels[1].files), (rc, out))
    rc, out = bed.machines(answers="@off\nyes\n")
    check("all off: keys, program and sudo rule gone", not bed.keys() and not os.path.exists(os.path.join(bed.top, "sudoers")) and not os.path.exists(os.path.join(bed.top, "sync-gate")), out)
    bed.close()
    shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
