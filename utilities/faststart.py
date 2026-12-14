#!/usr/bin/env python3
"""
faststart.py – move the index (moov box) of MP4/MOV files to the front.

Many files keep their index after the video data.  Chrome copes, but
Safari has to fetch the end of the file before it can start playing or
seek, for every clip.  This rewrites such files with the index first.  It
is lossless (ffmpeg -c copy: no re-encode, same frames, same duration), so
playlists and sync are unchanged.

    python3 utilities/faststart.py                 # check config.MOVIES_PATH
    python3 utilities/faststart.py movies --fix    # rewrite the slow ones
    python3 utilities/faststart.py /srv/library --fix

Folders are searched recursively; links are followed to their files, and
each file is rewritten once.  A file is replaced only after its new copy
was written completely (same folder, then an atomic rename), so an
interrupted run leaves the original as it was.
"""
from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MP4_EXT = (".mp4", ".m4v", ".mov")


def box_order(fp: str) -> list[str]:
    """Top-level box types in file order (only headers are read)."""
    order = []
    with open(fp, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        pos = 0
        while pos + 8 <= size and len(order) < 64:
            f.seek(pos)
            n, t = struct.unpack(">I4s", f.read(8))
            if n == 1:
                n = struct.unpack(">Q", f.read(8))[0]
            elif n == 0:
                n = size - pos
            if n < 8:
                break
            order.append(t.decode("latin-1"))
            pos += n
    return order


def is_faststart(fp: str) -> bool | None:
    """True/False for MP4/MOV; None if it is not one (or unreadable)."""
    if not fp.lower().endswith(MP4_EXT):
        return None
    try:
        order = box_order(fp)
    except (OSError, struct.error):
        return None
    if "moov" not in order or "mdat" not in order:
        return None
    return order.index("moov") < order.index("mdat")


def fix(fp: str) -> None:
    d, name = os.path.split(fp)
    tmp = os.path.join(d, f".{name}.faststart.tmp{os.path.splitext(name)[1]}")
    try:
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", fp,
                        "-map", "0", "-c", "copy", "-movflags", "+faststart",
                        tmp], check=True)
        if is_faststart(tmp) is not True:
            raise RuntimeError("ffmpeg output is not faststart")
        shutil.copymode(fp, tmp)
        os.replace(tmp, fp)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _files(top: str):
    if os.path.isfile(top):
        yield top
        return
    for d, dirs, files in os.walk(top, followlinks=True):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        for name in sorted(files):
            if not name.startswith("."):
                yield os.path.join(d, name)


def scan(paths: list[str]):
    """(path, real path, faststart?) for each MP4/MOV, each file once."""
    seen = set()
    for top in paths:
        for fp in _files(top):
            real = os.path.realpath(fp)
            if real in seen:
                continue
            seen.add(real)
            ok = is_faststart(real)
            if ok is not None:
                yield fp, real, ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="folders or files "
                    "(default: config.MOVIES_PATH)")
    ap.add_argument("--fix", action="store_true",
                    help="rewrite the files that are not faststart")
    a = ap.parse_args()
    if not a.paths:
        sys.path.insert(0, ROOT)
        import config
        a.paths = [config.MOVIES_PATH if os.path.isabs(config.MOVIES_PATH)
                   else os.path.join(ROOT, config.MOVIES_PATH)]
    if a.fix and not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found (bootstrap.sh installs it)")

    slow = fixed = failed = good = 0
    for fp, real, ok in scan(a.paths):
        if ok:
            good += 1
            continue
        slow += 1
        if not a.fix:
            print(f"slow start: {fp}")
            continue
        print(f"fixing:     {fp}", flush=True)
        try:
            fix(real)
            fixed += 1
        except (subprocess.CalledProcessError, RuntimeError, OSError) as e:
            failed += 1
            print(f"  failed: {e}", file=sys.stderr)

    print(f"{good} already faststart, {slow} not"
          + (f"; fixed {fixed}, failed {failed}" if a.fix else ""))
    if slow and not a.fix:
        print("Run again with --fix to rewrite them (lossless).")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
