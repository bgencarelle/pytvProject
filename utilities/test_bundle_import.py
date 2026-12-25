#!/usr/bin/env python3
"""
test_bundle_import.py – channel_bundle import: a channel is "the same
timeline" only when every one of its videos is here, and names in an
export can't lead outside the folders they belong in.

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

import channel_bundle as cb  # noqa: E402
from playlist_builder import build_all_playlists  # noqa: E402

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
    """(tmp, machine a, empty machine b, library) – *chan* on a: links to
    *n* videos in the library."""
    t = tempfile.mkdtemp()
    a, b, lib = (os.path.join(t, x) for x in ("a", "b", "lib"))
    os.makedirs(os.path.join(a, *chan.split("/")))
    os.makedirs(b)
    os.makedirs(lib)
    for f in VIDS[:n]:
        shutil.copy(os.path.join(SRC, f), lib)
        os.symlink(os.path.join(lib, f), os.path.join(a, *chan.split("/"), f))
    with quiet():
        build_all_playlists(a)
    return t, a, b, lib


def import_with_missing(chan: str, n: int, missing: int) -> None:
    t, a, b, lib = machines(chan, n)
    try:
        with quiet():
            data = cb.export_bundle(a)
            for f in VIDS[:missing]:
                os.remove(os.path.join(lib, f))
            plan = cb.apply_import(b, data, [lib])
        c = next(c for c in plan["channels"] if c["dir"] == chan)
        want = missing < n               # (the time of the ones not here is held: cards.HOLDER)
        check(f"{chan}: {missing} of {n} missing → same={want}", c["same"] is want)
        check(f"{chan}: … and said to be missing", len(c["missing"]) == missing)
        if missing == n:
            check(f"{chan}: all missing → no playlist left from the export",
                  not os.path.exists(os.path.join(b, *chan.split("/"), cb.PLAYLIST)))
        text = cb.report(plan)
        check(f"{chan}: report says {'✓' if want else '✗'}", ("✓ same timeline" in text) is want)
    finally:
        shutil.rmtree(t)


def zip_with(data: bytes, change) -> bytes:
    """The export *data* with its manifest changed by *change(man)*."""
    zin = zipfile.ZipFile(io.BytesIO(data))
    man = json.loads(zin.read("manifest.json"))
    change(man)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in zin.namelist():
            z.writestr(n, json.dumps(man) if n == "manifest.json" else zin.read(n))
    return buf.getvalue()


def refused(what: str, fn) -> None:
    try:
        fn()
    except ValueError:
        check(what, True)
    else:
        check(what, False)


def bad_names() -> None:
    t, a, b, lib = machines("chan_01", 1)
    try:
        with quiet():
            data = cb.export_bundle(a)

        def card(man):
            man["channels"][0]["card"] = "../../escaped.png"
        refused("a card name leading outside is refused", lambda: cb.read_bundle(zip_with(data, card)))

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
    print("import: same timeline only with every video here")
    for chan in ("hidden/EMC", "chan_04"):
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
