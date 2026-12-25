#!/usr/bin/env python3
"""
test_kiosk_update.py – a kiosk fetches its channels from the website with its
own password (kiosks.py, kiosk_update.py): nothing without one; the schedule
first, then only the videos it lacks, the smallest first, each playing once it
is here; on from where it was cut off.  Another web server likewise.

    .venv/bin/python utilities/test_kiosk_update.py      Exit code 0 = all pass.
"""
import base64
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
import kiosk_update as ku  # noqa: E402
import kiosks  # noqa: E402
import web_player  # noqa: E402
from channel_manager import ChannelManager, timeline_id  # noqa: E402
from playlist_builder import build_all_playlists  # noqa: E402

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
    kiosks.FILE = os.path.join(top, ".kiosks.json")
    lib, mov, there = (os.path.join(top, x) for x in ("lib", "movies", "kiosk"))
    for d in (lib, os.path.join(mov, "chan_01"), os.path.join(mov, "hidden", "secret")):
        os.makedirs(d)
    for i, n in enumerate(("a", "b", "c", "x")):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=320x240:r=25:d={4 + i}", "-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", os.path.join(lib, n + ".mp4")], check=True)
    link = lambda n, d="chan_01": os.symlink(os.path.join(lib, n), os.path.join(mov, d, n))     # noqa: E731
    link("a.mp4"), link("b.mp4"), link("x.mp4", "hidden/secret")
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
    quiet(build_all_playlists, mov)

    print("passwords")
    pw = kiosks.add("foyer")
    raw = open(kiosks.FILE).read()
    check("kept as a hash, readable by its owner alone", pw not in raw and os.stat(kiosks.FILE).st_mode & 0o77 == 0)
    head = lambda n, p: "Basic " + base64.b64encode(f"{n}:{p}".encode()).decode()     # noqa: E731
    check("the right one opens, nothing else does", kiosks.who(head("foyer", pw)) == "foyer" and not any(
        kiosks.who(h) for h in (None, "", "Basic", "Basic %%%", "Bearer " + pw, head("foyer", ""), head("foyer", pw[:-1]), head("bar", pw), head("", pw))))
    for bad in ("", "../x", "a b", "x" * 40):
        check(f"no such name: {bad[:8]!r}", isinstance(quiet(kiosks.add, bad)[0], ValueError))

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    threading.Thread(target=lambda: web_player.serve(port, ChannelManager(mov), False, "127.0.0.1"), daemon=True).start()
    time.sleep(1)
    site = f"http://127.0.0.1:{port}"

    def ask(path, auth=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(site + path, headers={"Authorization": auth} if auth else {}), timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    print("the website")
    check("no or a wrong password: 401, nothing said", [ask("/media/kiosk/" + p, a) for p, a in
          (("list?q=all", None), ("list?q=all", head("foyer", "x")), ("all/pytv-channels.zip", None))] == [(401, b"")] * 3)
    st, raw = ask("/media/kiosk/list?q=all", head("foyer", pw))
    ls = json.loads(raw)
    names = [f[0] for f in ls["files"]]
    check("with it: the list, without the hidden channel's video", st == 200 and sum(n.endswith(("a.mp4", "b.mp4")) for n in names) == 2
          and not any(n.endswith("x.mp4") for n in names), names)
    ok = head("foyer", pw)
    check("only what is on the list", [ask("/media/kiosk/" + p, ok)[0] for p in
          ("all/../../../.kiosks.json", "all/%2e%2e/%2e%2e/pytv.json", "all/etc/passwd", "999/x", "nonsense")] == [404] * 5)

    print("the kiosk")
    # (it is on this machine too, but mustn't find the website's own files here)
    same, away = ku.cb._Finder._same, os.path.realpath(lib) + os.sep
    ku.cb._Finder._same = staticmethod(lambda e, p: not os.path.realpath(p).startswith(away) and same(e, p))
    check("a password never goes over the open internet", isinstance(quiet(ku.site_url, "http://example.org")[0], ku.Stop)
          and ku.site_url("example.org/") == "https://example.org" and ku.site_url("http://192.168.1.5:8080") == "http://192.168.1.5:8080")
    ku.CONF = os.path.join(top, "conf", "update.json")
    os.environ["PYTV_UPDATE_PASSWORD"] = pw

    c, out = quiet(ku.setup, types.SimpleNamespace(kept=False, site=[site], name="foyer", quality="all"))
    check("set up, its password for itself alone", isinstance(c, dict) and os.stat(ku.CONF).st_mode & 0o77 == 0, (c, out))
    check("a look: something new, nothing fetched", quiet(ku.update, c, there, True)[0] == 10 and not os.path.exists(os.path.join(there, "chan_01")))
    # cut off in the middle of a video
    rel = next(f for f in ls["files"] if f[0].endswith("a.mp4"))
    part = ku.here(os.path.realpath(there), rel[0]) + ku.PART
    os.makedirs(os.path.dirname(part))
    with open(os.path.join(lib, "a.mp4"), "rb") as f, open(part, "wb") as g:
        g.write(f.read(1000))
    stage = os.path.join(os.path.realpath(there), ku.STAGE)
    site_ch = ChannelManager(mov).channels[1]
    asked, seen, came = [], [], []
    get, fetch = ku.get, ku.fetch
    ku.get = lambda c, url, h=None, timeout=30: (asked.append((url, h or {})), get(c, url, h, timeout))[1]
    ku.AT_ONCE, ku.TELL = 1, 0

    def look(c, site, rel, size, mtime_ns, dst):
        """Before each video: what the kiosk plays by then."""
        if "/" in rel:
            m = ChannelManager(there)
            ch = m.channels.get(1)
            seen.append((ch and timeline_id(ch), [os.path.basename(f) for f in ch.files if m.missing(f)] if ch else None))
            came.append((rel, size))
        fetch(c, site, rel, size, mtime_ns, dst)
    ku.fetch = look
    rc, out = quiet(ku.update, c, there, False)
    kiosk_ch = ChannelManager(there).channels.get(1)
    check("the schedule first: in step before the first video is here", seen and seen[0] == (timeline_id(site_ch), ["a.mp4", "b.mp4"]), (seen[:1], out))
    check("in step all the way", len({t for t, _ in seen}) == 1, seen)
    check("the smallest first", [n for _, n in came] == sorted(n for _, n in came) and len(came) == 5, came)
    check("each plays once it is here, not only at the end", [len(g) for _, g in seen] == sorted((len(g) for _, g in seen), reverse=True) and len(seen[2][1]) < 2, seen)
    check("done: the same timeline as the website, every video here", rc == 0 and timeline_id(kiosk_ch) == timeline_id(site_ch)
          and not any(ChannelManager(there).missing(f) for f in kiosk_ch.files), (rc, out))
    check("the cut-off video went on where it was", any(u.endswith("a.mp4") and h.get("Range") == "bytes=1000-" for u, h in asked), asked)
    check("… and is whole", open(os.path.realpath(kiosk_ch.files[0]), "rb").read() == open(os.path.join(lib, "a.mp4"), "rb").read())
    site_json = open(os.path.join(there, "pytv.json")).read() if os.path.exists(os.path.join(there, "pytv.json")) else ""
    check("the site's remote key stays there; no staging left", "do-not-give-away" not in site_json and not os.path.exists(stage))
    asked.clear()
    rc, out = quiet(ku.update, c, there, False)
    check("again: up to date, one question", rc == 0 and "up to date" in out and len(asked) == 1, (out, asked))

    print("every night by itself")
    # (a crontab of the test's own: this machine's is never touched)
    bin_, tab = os.path.join(top, "bin"), os.path.join(top, "tab")
    os.makedirs(bin_)
    with open(os.path.join(bin_, "crontab"), "w") as f:
        f.write(f'#!/bin/sh\n[ -e {top}/broken ] && {{ echo "cannot read" >&2; exit 1; }}\n'
                f'if [ "$1" = -l ]; then [ -e {tab} ] && cat {tab} || {{ echo "no crontab for you" >&2; exit 1; }}; else cat > {tab}; fi\n')
    os.chmod(os.path.join(bin_, "crontab"), 0o755)
    path = os.environ["PATH"]
    os.environ["PATH"] = bin_ + os.pathsep + path
    read = lambda: open(tab).read() if os.path.exists(tab) else ""      # noqa: E731
    check("off to begin with, and setting up didn't turn it on", "off" in quiet(ku.nightly, "", there)[1] and not read())
    with open(tab, "w") as f:
        f.write("5 5 * * * backup\n")
    out = quiet(ku.nightly, "4:00", there)[1]
    check("on: one line, at that time, the others kept", "at 04:00" in out and read().startswith("5 5 * * * backup\n0 4 * * * ")
          and read().count("\n") == 2, (out, read()))
    out = quiet(ku.nightly, "00:30", there)[1]
    check("another time: still one line", "at 00:30" in out and read().count("\n") == 2 and "\n30 0 * * * " in read(), (out, read()))
    check("not a time: refused, nothing changed", isinstance(quiet(ku.nightly, "25:00", there)[0], ku.Stop) and "\n30 0 * * * " in read())
    open(os.path.join(top, "broken"), "w").close()
    was = read()
    check("a crontab that can't be read is not written over", isinstance(quiet(ku.nightly, "off", there)[0], ku.Stop) and read() == was)
    os.remove(os.path.join(top, "broken"))
    check("off: only ours goes", "off" in quiet(ku.nightly, "off", there)[1] and read() == "5 5 * * * backup\n", read())
    os.environ["PATH"] = path

    link("c.mp4")
    quiet(build_all_playlists, mov)
    asked.clear()
    c2 = {**c, "sites": ["http://127.0.0.1:9", site]}        # the first address is dead
    rc, out = quiet(ku.update, c2, there, False)
    got = [u for u, _ in asked if u.endswith(".mp4")]
    check("a video more: only that one comes, from the address that answers", rc == 0 and len(got) == 1 and got[0].endswith("c.mp4"), (rc, out, got))
    check("in step again", timeline_id(ChannelManager(there).channels[1]) == timeline_id(ChannelManager(mov).channels[1]))
    check("the setup page sees when it asked", "foyer" in kiosks.SEEN)

    print("broken off, and changed meanwhile")
    os.remove(os.path.join(mov, "chan_01", "a.mp4"))
    quiet(build_all_playlists, mov)
    link("a.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=9", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", os.path.join(lib, "c.mp4")], check=True)        # c: another video by the same name
    quiet(build_all_playlists, mov)

    def broken(c, site, rel, size, mtime_ns, dst):
        if "/" in rel:
            raise ku.Stop("the line is down")
        fetch(c, site, rel, size, mtime_ns, dst)
    ku.fetch = broken
    rc, out = quiet(ku.update, c, there, False)
    m = ChannelManager(there)
    check("no video comes: in step all the same, a card in its place", rc == 1 and timeline_id(m.channels[1]) == timeline_id(ChannelManager(mov).channels[1])
          and [os.path.basename(f) for f in m.channels[1].files if m.missing(f)] == ["c.mp4"], (rc, out))
    ku.fetch = fetch
    rc, out = quiet(ku.update, c, there, False)
    m = ChannelManager(there)
    check("run again: the rest, and no new schedule", rc == 0 and "schedule" not in out and not any(m.missing(f) for f in m.channels[1].files), (rc, out))
    check("a file lost here comes again", (os.remove(os.path.join(there, ".web", "b-480.mp4")), quiet(ku.update, c, there, False)[0])[1] == 0
          and os.path.isfile(os.path.join(there, ".web", "b-480.mp4")))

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
    w, out = quiet(ku.setup, types.SimpleNamespace(kept=False, site=[site], name="foyer", quality="web"))
    os.rename(lib, lib + ".away")               # the originals are nowhere for it
    seen.clear()
    ku.fetch = look
    there = other
    rc, out = quiet(ku.update, w, other, False)
    ku.fetch = fetch
    check("the schedule first here too, then a video at a time", seen and len(seen[0][1]) == 3 and len(seen[-1][1]) < 2 and len({t for t, _ in seen}) == 1, (seen, out))
    m, have = ChannelManager(other), web_player.web_copies(os.path.realpath(other))["map"]
    check("in step, the hidden channel too, every video here", rc == 0 and timeline_id(m.channels[1]) == timeline_id(ChannelManager(mov).channels[1])
          and not os.path.exists(os.path.join(other, "library")) and "secret" in m.hidden and not web_player._missing_now(m), (rc, out))
    check("every size for its viewers", sorted(len(v) for v in have.values()) == [1, 1, 1, 2], have)
    room = ku.shutil.disk_usage
    ku.shutil.disk_usage = lambda p: types.SimpleNamespace(free=1000)
    rc, out = quiet(ku.update, w, os.path.join(top, "small"), False)
    ku.shutil.disk_usage = room
    check("no room: said, the schedule is there all the same", rc == 1 and "no room" in out and 1 in ChannelManager(os.path.join(top, "small")).channels, (rc, out))

    os.rename(lib + ".away", lib)
    there = os.path.join(top, "kiosk")
    kiosks.remove("foyer")
    rc, out = quiet(ku.update, c, there, False)
    check("withdrawn: refused, and it plays on as it is", isinstance(rc, ku.Stop) and "withdrawn" in out
          and len(ChannelManager(there).channels[1].files) == len(ChannelManager(mov).channels[1].files), (rc, out))
    shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
