#!/usr/bin/env python3
"""
test_channels_file.py – movies/channels.json (channels_file.py): the channel
folders of before read into it give the very same channels, however they were
made; the folders stay as they are; a damaged file is never written over or
taken for other channels; versions before are kept; two machines compared.

    .venv/bin/python utilities/test_channels_file.py      Exit code 0 = all pass.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
import channel_bundle as cb  # noqa: E402
import channels_file as cf  # noqa: E402
from channel_manager import ChannelManager, timeline_id  # noqa: E402
from channels_bed import channel, edit  # noqa: E402

TM = os.path.join(ROOT, "test_movies")
CLIPS = [os.path.join(TM, d, n) for d in ("chan_01", "chan_02") for n in sorted(os.listdir(os.path.join(TM, d))) if n.endswith(".mp4")]
fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[:300]}]" if not ok else ""))
    fails += not ok


def refused(f, *a):
    try:
        f(*a)
    except ValueError as e:
        return str(e)
    return ""


def tree(d):
    return {os.path.join(p, n): (os.lstat(os.path.join(p, n)).st_mtime_ns, os.readlink(os.path.join(p, n)) if os.path.islink(os.path.join(p, n)) else "")
            for p, ds, fs in os.walk(d) for n in ds + fs}


def shape(movies):
    cm = ChannelManager(movies, write=False)
    return {k: ([f if f == "__PAUSE__" else os.path.realpath(f) for f in c.files], c.names, c.durations_us, c.start_us, c.total_us, c.cards,
                c.shift_us, c.name, bool(c.card), timeline_id(c)) for k, c in [*cm.channels.items(), *cm.hidden.items()]}


def folders(top):
    """Channels as before channels.json: 1 – links, 2 – a linked folder with a
    folder in it, 3 – videos of its own and a card, 4 – follows 1, "x" hidden."""
    lib, m = os.path.join(top, "disk", "films", "talks"), os.path.join(top, "movies")
    os.makedirs(os.path.join(lib, "Part 2", "extra"))
    for i, fp in enumerate(CLIPS[:3]):
        shutil.copy(fp, os.path.join(lib, f"{i + 1}.mp4"))
        shutil.copy(fp, os.path.join(lib, "Part 2", *(["extra"] if i else []), f"p{i}.mp4"))
    for d in ("chan_01", "chan_02", "chan_03", "chan_04", "chan_05", "hidden/x"):
        os.makedirs(os.path.join(m, d))
    for i in (1, 2, 3):
        os.symlink(os.path.join(lib, f"{i}.mp4"), os.path.join(m, "chan_01", f"{4 - i} - {i}.mp4"))
    os.symlink(os.path.join(lib, "Part 2"), os.path.join(m, "chan_02", "Part 2"))
    os.symlink("../chan_03/own 10.mp4", os.path.join(m, "chan_02", "z.mp4"))
    for n in ("own 2.mp4", "own 10.mp4"):
        shutil.copy(CLIPS[0], os.path.join(m, "chan_03", n))
    with open(os.path.join(m, "chan_03", "card.png"), "wb") as f:
        f.write(b"a picture")
    os.symlink(os.path.join(lib, "1.mp4"), os.path.join(m, "hidden/x", "1.mp4"))
    for d, st in (("chan_03", {"card": "card.png", "name": "Three"}), ("chan_04", {"follow": "1", "shift": 60}), ("hidden/x", {"number": 7})):
        with open(os.path.join(m, d, "channel.json"), "w") as f:
            json.dump(st, f)
    with open(os.path.join(m, "pytv.json"), "w") as f:
        json.dump({"pause_cards": True}, f)
    return lib, m


def main() -> int:
    top = tempfile.mkdtemp(prefix="pytv-channels-")
    try:
        lib, m = folders(top)
        fp = os.path.join(m, cf.FILE)
        before = tree(m)

        print("the folders of before")
        read = shape(m)
        check("only read: the channels are there, nothing written", set(read) == {1, 2, 3, 4, "x"} and tree(m) == before, read.keys())
        cf.load(m)
        check("into the file: the same channels", os.path.isfile(fp) and shape(m) == read)
        check("the folders are as they were", {k: v for k, v in tree(m).items() if k in before} == {k: v for k, v in before.items()})
        names = read[1][1]
        check("the order: by the names there", [n for n in names if n != "__PAUSE__"] == ["1 - 3.mp4", "2 - 2.mp4", "3 - 1.mp4"], names)
        check("a folder: every video in it, the folders in it after", [n for n in read[2][1] if n != "__PAUSE__"]
              == ["Part 2/extra/p1.mp4", "Part 2/extra/p2.mp4", "Part 2/p0.mp4", "z.mp4"], read[2][1])
        check("2 before 10; its card picture is kept", [n for n in read[3][1] if n != "__PAUSE__"] == ["own 2.mp4", "own 10.mp4"] and read[3][8])
        links = {n: os.path.realpath(os.path.join(m, "library", n)) for n in os.listdir(os.path.join(m, "library"))}
        check("the library: one link for the videos' folder, one for a channel's own", sorted(links.values()) == [lib, os.path.join(m, "chan_03")], links)
        check("cards between the videos, as the site's rule says", read[1][5].count("") == 3 and len(read[1][5]) == 6, read[1][5])

        print("made again from the folders with their playlists")
        # (playlist.json as it was then: taken entry by entry, a video gone since holds its place)
        c1 = dict(cf.load(m).items())["1"]
        s = cf.load(m)
        with open(os.path.join(m, "chan_01", "playlist.json"), "w") as f:
            us = [s.length(e) if "file" in e else e["us"] for e in c1["play"]]
            us[0] += 1234                                    # (another length than now: that one counts)
            json.dump({"files": [e.get("name", "__PAUSE__") for e in c1["play"]], "durations_us": us, "start_us": [], "total_us": sum(us),
                       "cards": [e.get("card", "") for e in c1["play"]]}, f)
        os.rename(os.path.join(lib, "2.mp4"), os.path.join(lib, "2.away"))
        os.remove(fp)
        cf.load(m)
        now = shape(m)
        check("the lengths of the playlist, the video that is gone in its place", now[1][2] == us and now[1][1] == names, now[1][2])
        check("the same as the folders: said so", not [x for x in cf.same_as_folders(m) if x.startswith("1:")])
        os.rename(os.path.join(lib, "2.away"), os.path.join(lib, "2.mp4"))
        data = json.load(open(fp))
        data["channels"]["1"]["play"].reverse()
        with open(fp, "w") as f:
            json.dump(data, f)
        check("another order: noticed", any(x.startswith("1:") for x in cf.same_as_folders(m)))

        print("a damaged file")
        good = open(fp, encoding="utf-8").read()
        for what, text in (("cut off", good[:len(good) // 2]), ("another format", good.replace('"format": 1', '"format": 99')), ("empty", "")):
            with open(fp, "w", encoding="utf-8") as f:
                f.write(text)
            check(f"{what}: refused, left as it is, not made from the folders", bool(refused(cf.load, m)) and open(fp, encoding="utf-8").read() == text)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            none = refused(lambda: ChannelManager(m, start=True))
            os.makedirs(os.path.join(m, cf.HISTORY), exist_ok=True)
            with open(os.path.join(m, cf.HISTORY, "channels-2019.json"), "w", encoding="utf-8") as f:
                f.write(good)
            got = ChannelManager(m, start=True)
        check("a player that starts plays the last good version, and says so; one that runs keeps what it has", bool(none) and set(got.channels) == {1, 2, 3, 4}
              and "channels-2019.json" in err.getvalue() and open(fp).read() == "" and bool(refused(ChannelManager, m)))
        os.remove(os.path.join(m, cf.HISTORY, "channels-2019.json"))
        with open(fp, "w", encoding="utf-8") as f:
            f.write(good)
        base = {"format": 1, "videos": {"a/b.mp4": {"us": 5, "size": 1}}, "channels": {"1": {"play": [{"name": "b", "file": "a/b.mp4"}]}}, "hidden": {}}
        check("a good one is taken", cf.check(json.loads(json.dumps(base))) == base)
        for what, change in (("a path outside", lambda d: d["videos"].update({"../x.mp4": {"us": 1}})), ("a whole path", lambda d: d["videos"].update({"/x.mp4": {"us": 1}})),
                             ("no length", lambda d: d["videos"]["a/b.mp4"].update(us=0)), ("a video not in the list", lambda d: d["channels"]["1"]["play"][0].update(file="c.mp4")),
                             ("a name outside", lambda d: d["channels"]["1"]["play"][0].update(name="../b")), ("a channel's name", lambda d: d["hidden"].update({"../x": {}}))):
            d = json.loads(json.dumps(base))
            change(d)
            check(f"refused: {what}", bool(refused(cf.check, d)))

        print("saved")
        for i in range(cf.KEEP + 3):
            with edit(m) as s:
                s.get("3")["name"] = f"Three {i}"
            os.rename(os.path.join(m, cf.HISTORY, sorted(os.listdir(os.path.join(m, cf.HISTORY)))[-1]), os.path.join(m, cf.HISTORY, f"channels-2020-{i:03d}.json"))
        kept = os.listdir(os.path.join(m, cf.HISTORY))
        check(f"the last {cf.KEEP} versions are kept, no more", len(kept) in (cf.KEEP, cf.KEEP + 1), len(kept))
        stamp = os.stat(fp).st_mtime_ns
        with edit(m):
            pass
        check("nothing changed: not written", os.stat(fp).st_mtime_ns == stamp)
        check("one entry a line, and it reads back the same", json.loads(cf.dumps(cf.load(m).data)) == cf.load(m).data
              and open(fp, encoding="utf-8").read().count('"file":') == sum('"file":' in x for x in open(fp, encoding="utf-8")))

        print("two machines compared")
        o = os.path.join(top, "other")
        os.makedirs(o)
        shutil.copy(fp, o)
        check("the same", cb.compare(m, o) == [] and "the same" in cb.compare_report([]))
        for what, change, want in (("a length", lambda s: s.data["videos"][s.get("1")["play"][0]["file"]].update(us=1), ("1", 1, "length (µs)")),
                                   ("an order", lambda s: s.get("1")["play"].reverse(), ("1", 1, "card")),
                                   ("a shift", lambda s: s.get("4").update(shift=0), ("4", None, "shift")),
                                   ("no such channel", lambda s: s.put("~x", None), ("~x", None, "the channel")),
                                   ("one video less", lambda s: s.get("~x").update(play=[]), ("~x", 1, "video"))):
            s = cf.load(m)
            change(s)
            with open(os.path.join(o, cf.FILE), "w", encoding="utf-8") as f:
                f.write(cf.dumps(s.data))
            got = [(d["key"], d["entry"], d["what"]) for d in cb.compare(fp, o)]
            check(f"{what}: where", got and (got[0] == want or what == "an order" and got[0][:2] == want[:2]), got)

        print("videos from other places")
        far = os.path.join(top, "usb", "films", "talks")
        os.makedirs(far)
        shutil.copy(CLIPS[1], os.path.join(far, "1.mp4"))
        channel(m, 6, ("other 1.mp4", os.path.join(far, "1.mp4")), os.path.join(lib, "1.mp4"))
        files = [e["file"] for e in cf.load(m).get("6")["play"] if "file" in e]
        check("two folders of one name: two names, each its own video", len(set(files)) == 2 and {os.path.realpath(cf.load(m).at(f)) for f in files}
              == {os.path.join(far, "1.mp4"), os.path.join(lib, "1.mp4")}, files)
        bad = os.path.join(top, "junk.mp4")
        with open(bad, "wb") as f:
            f.write(b"not a video")
        with contextlib.redirect_stdout(io.StringIO()):
            channel(m, 6, os.path.join(lib, "1.mp4"), bad)
        check("one that can't be read is left out, the channel plays", len([e for e in cf.load(m).get("6")["play"] if "file" in e]) == 1)
    finally:
        shutil.rmtree(top)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
