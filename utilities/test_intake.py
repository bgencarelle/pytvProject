#!/usr/bin/env python3
"""
test_intake.py – new videos and the one place for them, movies/library: copied
in or used where they are, as asked on the setup page; nothing written over,
originals left alone; a library that is a link to another disk.

    .venv/bin/python utilities/test_intake.py      Exit code 0 = all pass.
"""
import contextlib
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
import channels_backup  # noqa: E402
import channels_file as cf  # noqa: E402
import intake  # noqa: E402
from channel_manager import ChannelManager, timeline_id  # noqa: E402
from channels_bed import channel  # noqa: E402

SRC = os.path.join(ROOT, "test_movies", "chan_01")
CLIP = os.path.join(SRC, sorted(n for n in os.listdir(SRC) if n.endswith(".mp4"))[0])
fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-500:]}]" if not ok else ""))
    fails += not ok


def put(fp, text=None):
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    if text is None:
        shutil.copy(CLIP, fp)
    else:
        with open(fp, "w") as f:
            f.write(text)
    return fp


def said(f, *a):
    try:
        f(*a)
    except ValueError as e:
        return str(e)
    return ""


class Far:
    """A file's stat, as if on another disk."""
    st_dev = 99

    def __init__(self, st):
        self.st = st

    def __getattr__(self, n):
        return getattr(self.st, n)


def copying(top):
    print("copied in")
    m, usb = os.path.join(top, "m1"), os.path.join(top, "usb", "films", "Talks")
    a, b = put(os.path.join(usb, "a.mp4")), put(os.path.join(usb, "Part 2", "b.mp4"))
    put(os.path.join(usb, "a.srt"), "x"), put(os.path.join(usb, "subs", "a.de.srt"), "y"), put(os.path.join(usb, "ab.srt"), "not a's")
    os.makedirs(m)
    s = cf.load(m)
    was = {fp: os.stat(fp).st_mtime_ns for fp in (a, b)}
    look = intake.look(s, [a, b, a])
    check("what is asked: how many, how big, from where", (look["n"], look["bytes"]) == (2, 2 * os.path.getsize(CLIP)) and look["folders"] == sorted({usb, os.path.dirname(b)}), look)
    n = intake.bring(s, [a, b])
    lib = os.path.join(m, "library")
    have = sorted(os.path.relpath(os.path.join(d, f), lib) for d, _, fs in os.walk(lib) for f in fs)
    check("in their folder's name, captions too, nothing else", n == 4 and have == ["Talks/Part 2/b.mp4", "Talks/a.mp4", "Talks/a.srt", "Talks/subs/a.de.srt"], have)
    check("the originals are where they were", {fp: os.stat(fp).st_mtime_ns for fp in was} == was)
    check("on one disk: no more room taken", os.stat(a).st_ino == os.stat(os.path.join(lib, "Talks/a.mp4")).st_ino)
    check("again: nothing to do", intake.bring(s, [a, b]) == 0)
    check("in the library: not asked about", intake.look(s, [os.path.join(lib, "Talks/a.mp4")])["n"] == 0)
    other = put(os.path.join(top, "else", "where", "Talks", "a.mp4"))
    with open(other, "ab") as f:
        f.write(b"!")
    p = intake.places(s, [other])[other]
    check("another file by that name: a folder of its own, nothing written over", p.endswith("/library/Talks (2)/a.mp4"), p)
    at = os.path.join(m, "library", "linked")
    os.symlink(os.path.dirname(other), at)
    x = put(os.path.join(top, "else", "linked", "x.mp4"))
    check("never into a folder the library only links to", "/library/linked (2)/" in intake.places(s, [x])[x])
    link, os.link = os.link, lambda *a: (_ for _ in ()).throw(OSError())
    disk, shutil.disk_usage = shutil.disk_usage, lambda p: types.SimpleNamespace(free=1000)
    dev = os.stat
    y = put(os.path.join(top, "far", "disk", "y", "y.mp4"))
    try:
        os.stat = lambda p, *a, **k: Far(dev(p, *a, **k)) if p == y else dev(p, *a, **k)
        no = said(intake.bring, s, [y])
        shutil.disk_usage = lambda p: types.SimpleNamespace(free=10 ** 12)
        seen = []
        n = intake.bring(s, [y], lambda d, a: seen.append((d, a)))
        got = os.path.join(m, "library", "y", "y.mp4")
        check("no room: said, nothing begun", "no room" in no, no)
        check("from another disk: a copy, with how far it is", n == 1 and open(got, "rb").read() == open(y, "rb").read() and seen[-1] == (os.path.getsize(CLIP),) * 2 and intake.same(y, got), seen)

        def cut(d, a):
            if d:
                raise OSError("pulled out")
        z = put(os.path.join(top, "far", "disk", "z", "z.mp4"))
        with contextlib.suppress(OSError):
            intake.bring(s, [z], cut)
        check("broken off: no half file left", not any("z" in f for d, _, f in os.walk(os.path.join(m, "library", "z"))))
    finally:
        os.link, os.stat, shutil.disk_usage = link, dev, disk


def linked(top):
    print("the library a link to a folder on another disk")
    big, m = os.path.join(top, "disk2", "videos"), os.path.join(top, "m2")
    a = put(os.path.join(big, "Show", "a.mp4"))
    os.makedirs(m)
    os.symlink(big, os.path.join(m, "library"))
    channel(m, 1, a)
    check("a video there is named by its place, no link made", list(cf.load(m).data["videos"]) == ["Show/a.mp4"] and os.listdir(big) == ["Show"])
    n = put(os.path.join(top, "home", "me", "New", "n.mp4"))
    s = cf.load(m)
    intake.bring(s, [n])
    check("new ones are copied to it", os.path.isfile(os.path.join(big, "New", "n.mp4")))
    # the folders of before, with this link made first: the same names
    old = os.path.join(top, "m3")
    os.makedirs(os.path.join(old, "chan_01"))
    os.symlink(a, os.path.join(old, "chan_01", "a.mp4"))
    os.symlink(big, os.path.join(old, "library"))
    with contextlib.redirect_stdout(io.StringIO()):
        cf.load(old)
    check("moved over with it: the videos by the same names", list(cf.load(old).data["videos"]) == ["Show/a.mp4"] and os.listdir(big) == ["New", "Show"] or sorted(os.listdir(big)) == ["New", "Show"])
    want = timeline_id(ChannelManager(m).channels[1])
    os.rename(big, big + ".away")
    with contextlib.redirect_stdout(io.StringIO()):
        s = cf.load(m)
        s.get("1")["name"] = "Named"
        s.save()
        c = ChannelManager(m).channels[1]
    check("its disk not there: channels keep, and can be saved", timeline_id(c) == want and c.name == "Named")
    check("… copying in says why not", "plugged in" in said(intake.bring, cf.load(m), [n]))
    os.rename(big + ".away", big)
    # a backup of it, unpacked (as backup.sh does)
    x = os.path.join(top, "x")
    os.makedirs(x)
    shutil.copy(os.path.join(m, "channels.json"), x)
    os.symlink(big, os.path.join(x, "library"))
    for what, ready in (("nothing there yet", lambda d: None), ("a library of its own", lambda d: put(os.path.join(d, "library", "Own", "o.mp4")))):
        d = os.path.join(top, "b" + str(len(what)))
        os.makedirs(d)
        ready(d)
        with contextlib.redirect_stdout(io.StringIO()):
            channels_backup.put(d, x, False)
        check(f"a backup of it brought back, {what}: it plays", not [f for f in cf.load(d).data["videos"] if not os.path.isfile(cf.load(d).at(f))]
              and (what[0] == "n" or os.path.isfile(os.path.join(d, "library", "Own", "o.mp4"))))
    check("… and nothing was made in the videos' folder", sorted(os.listdir(big)) == ["New", "Show"], os.listdir(big))


def page(top):
    print("the setup page")
    from playwright.sync_api import sync_playwright
    m, out = os.path.join(top, "m4"), os.path.join(top, "outside", "of", "it")
    channel(m, 1, put(os.path.join(m, "library", "In", "i.mp4")))
    for n in ("one", "two", "three"):
        put(os.path.join(out, n, n + ".mp4"))
    put(os.path.join(m, "library", "new", "fresh.mp4"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cp = subprocess.Popen([sys.executable, "-u", "configure.py", "--movies", m, "--library", out, "--port", str(port)], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        token = ""
        while not token:
            token = (re.search(r"[?&]t=([\w-]+)", cp.stdout.readline()) or [0, ""])[1]
        with sync_playwright() as p:
            b = p.chromium.launch()
            g = b.new_page(viewport={"width": 1200, "height": 900})
            errs = []
            g.on("pageerror", lambda e: errs.append(str(e)))
            g.goto(f"http://127.0.0.1:{port}/?t={token}")
            g.wait_for_function("document.querySelectorAll('#files .row').length > 0")

            def add(root, rel):
                name = os.path.basename(rel)
                g.evaluate("([root, rel, name]) => { S.ch = '1'; addFile({ name, real: '/x/' + rel, src: { root, rel } }); }", [root, rel, name])
                g.click("#save")

            def saved():
                g.wait_for_function("document.querySelector('#status').textContent.startsWith('Saved')", timeout=20000)
                g.evaluate("status('')")
                return {e["name"]: e["file"] for e in cf.load(m).get("1")["play"] if "file" in e}
            add(1, "one/one.mp4")
            g.wait_for_selector("#ask[open]")
            text = g.inner_text("#ask")
            if os.environ.get("SHOTS"):
                g.screenshot(path=os.path.join(os.environ["SHOTS"], "intake.png"))
            check("asked, with the size and the folder", "1 new video" in text or "A new video" in text and "MB" in text and out in text, text)
            g.click("#bringno")
            g.wait_for_timeout(500)
            check("not now: nothing saved or copied", "one.mp4" not in str(cf.load(m).get("1")) and not os.path.exists(os.path.join(m, "library", "one")) and g.evaluate("S.dirty") and g.is_enabled("#save"))
            g.click("#save")
            g.click("#bringyes")
            got = saved()
            check("copied in and played from there", got.get("one.mp4") == "one/one.mp4" and os.path.isfile(os.path.join(m, "library", "one", "one.mp4")) and not os.path.islink(os.path.join(m, "library", "one"))
                  and os.path.isfile(os.path.join(out, "one", "one.mp4")), got)
            add(1, "two/two.mp4")
            g.click("#bringlink")
            got = saved()
            check("used where it is: a link in the library, no copy", got.get("two.mp4") == "two/two.mp4" and os.path.islink(os.path.join(m, "library", "two")), got)
            add(0, "library/new/fresh.mp4")
            got = saved()
            check("one put into the library: no question", got.get("fresh.mp4") == "new/fresh.mp4" and not g.query_selector("#ask[open]"), got)
            g.evaluate("S.siteLook = { ...S.siteLook }; markDirty()")
            g.click("#save")
            check("a Save without new videos: no question", saved() == got)
            check("no page errors", not errs, errs)
            b.close()
    finally:
        cp.terminate()
        cp.wait()


def main() -> int:
    top = os.path.realpath(tempfile.mkdtemp(prefix="pytv-intake-"))
    try:
        copying(top)
        linked(top)
        page(top)
    finally:
        shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
