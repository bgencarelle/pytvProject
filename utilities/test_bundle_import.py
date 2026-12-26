#!/usr/bin/env python3
"""
test_bundle_import.py – channel_bundle import: a channel is in step whatever
videos are here, the ones that aren't are named, and names in an export can't
lead outside the folders they belong in.

Builds throw-away movies folders from test_movies/chan_01's videos:
exports, removes some videos on the "other machine", imports, and checks
what the import reports – a hidden channel and a numbered one, with
none, some and all of their videos missing.

    python3 utilities/test_bundle_import.py

Exit code 0 = all pass.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))

import channel_bundle as cb  # noqa: E402
from channels_bed import channel, edit  # noqa: E402
from channels_file import load  # noqa: E402

SRC = os.path.join(ROOT, "test_movies", "chan_01")
VIDS = sorted(f for f in os.listdir(SRC) if f.endswith(".mp4"))
fails = 0


def check(what: str, ok: bool) -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what)
    fails += not ok


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


def machines(chan: str, n: int):
    """(tmp, machine a, empty machine b, library) – *chan* on a: *n* videos
    in the library."""
    t = tempfile.mkdtemp()
    a, b, lib = (os.path.join(t, x) for x in ("a", "b", "lib"))
    for d in (a, b, lib):
        os.makedirs(d)
    for f in VIDS[:n]:
        shutil.copy(os.path.join(SRC, f), lib)
    channel(a, chan, *(os.path.join(lib, f) for f in VIDS[:n]))
    return t, a, b, lib


def import_with_missing(chan: str, n: int, missing: int) -> None:
    t, a, b, lib = machines(chan, n)
    try:
        with quiet():
            data = cb.export_bundle(a)
            for f in VIDS[:missing]:
                os.remove(os.path.join(lib, f))
            plan = cb.apply_import(b, data, [lib])
        c = next(c for c in plan["channels"] if c["key"] == chan)
        # (the time of the ones not here is held: cards.HOLDER)
        check(f"{chan}: {missing} of {n} missing → in step all the same", c["same"] is True)
        check(f"{chan}: … and said to be missing", len(c["missing"]) == missing)
        check(f"{chan}: … the ones here are found", sum(os.path.isfile(load(b).at(e["file"])) for e in load(b).get(chan)["play"] if "file" in e) == n - missing)
        text = cb.report(plan)
        check(f"{chan}: the report says so", "✓ same timeline" in text and ("missing" in text) is (missing > 0))
    finally:
        shutil.rmtree(t)


def zip_with(data: bytes, change, name="channels.json") -> bytes:
    """The export *data* with its file *name* changed by *change(contents)*."""
    zin = zipfile.ZipFile(io.BytesIO(data))
    man = json.loads(zin.read(name))
    change(man)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in zin.namelist():
            z.writestr(n, json.dumps(man) if n == name else zin.read(n))
    return buf.getvalue()


def refused(what: str, fn) -> None:
    try:
        fn()
    except ValueError:
        check(what, True)
    else:
        check(what, False)


def bad_names() -> None:
    t, a, b, lib = machines("1", 1)
    try:
        with quiet():
            data = cb.export_bundle(a)

        def outside(d):
            d["videos"]["../../escaped.mp4"] = d["videos"].pop(next(iter(d["videos"])))
            d["channels"]["1"]["play"][0]["file"] = "../../escaped.mp4"
        refused("a video leading outside is refused", lambda: cb.read_bundle(zip_with(data, outside)))
        refused("an export of another version is refused", lambda: cb.read_bundle(zip_with(data, lambda m: m.update(version=1), "manifest.json")))
        pic = os.path.join(t, "card.png")
        with open(pic, "wb") as f:
            f.write(b"a picture")
        with edit(a) as s:
            s.get("1")["card"] = s.add_picture(pic)
        channel(b, "7", os.path.join(lib, VIDS[0]), name="Seven")
        with quiet():
            plan = cb.apply_import(b, cb.export_bundle(a), [lib])
        check("its card picture comes along", os.path.isfile(load(b).picture(load(b).get("1")["card"])))
        check("a channel the export doesn't have stays, unless asked", plan["others"] == ["7"] and load(b).get("7")["name"] == "Seven")
        with quiet():
            cb.apply_import(b, cb.export_bundle(a), [lib], remove_others=True)
        check("… and goes when asked, its video stays", load(b).get("7") is None and os.path.isfile(os.path.join(lib, VIDS[0])))

        out = os.path.join(t, "export")
        with quiet():
            cb.export_folder(a, out, videos="source")
        cj = json.load(open(os.path.join(out, cb.COPIES_JSON)))
        check("an export folder with originals reads back", cb.read_source(out)[2] is not None)
        for bad in ("../../escaped.mp4", "/etc/escaped.mp4"):
            for ent in cj["videos"].values():
                ent["original"] = bad
            with open(os.path.join(out, cb.COPIES_JSON), "w") as f:
                json.dump(cj, f)
            refused(f"copies.json original {bad!r} is refused", lambda: cb.read_source(out))
        check("nothing was written outside", not os.path.exists(os.path.join(t, "escaped.mp4")))
    finally:
        shutil.rmtree(t)


def main() -> int:
    print("import: in step, with or without every video")
    for chan in ("~EMC", "4"):
        import_with_missing(chan, 2, 0)
        import_with_missing(chan, 2, 1)
        import_with_missing(chan, 2, 2)
        import_with_missing(chan, 1, 1)
    print("import: names in an export")
    bad_names()
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
