"""Write a fragmented copy's length into its header (mvhd, mehd), in place.

ffmpeg writes the copies' header before their pieces (delay_moov), so it
says 0 for the length.  That is allowed in fragmented MP4 – but Firefox's
own player then takes the length of what it has loaded so far: a seek past
that (tuning in mid-clip, a step up, on a slow device or line) lands on
"the end", the clip counts as ended, and play() starts it again from the
beginning.  The length comes from the piece table (sidx); the header keeps its size,
nothing after it moves (set_length).

    python utilities/copy_length.py FILE...            (prints what it set)
    python utilities/copy_length.py --all [MOVIES]     every copy (web_copies.py's lock)
"""
from __future__ import annotations

import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hls  # noqa: E402


def _child(b: bytes, i: int, size: int, head: int, kind: bytes):
    """(offset, size, head) of the first *kind* box inside box (i, size, head)."""
    for j, s, k, h in hls._boxes(b[i + head:i + size]):
        if k == kind:
            return i + head + j, s, h
    return None


def set_length(fp: str) -> tuple[float, float] | None:
    """Set *fp*'s length from its pieces, in mvhd and in a mehd (the one
    Firefox reads): (was, now) in seconds, or None when it was right
    already.  The mehd goes into mvex, and the encoder tag after it (udta,
    nothing needs it) shrinks into padding by as much – the header keeps its
    size, nothing after it moves.  Raises hls.NotPieces when it can't."""
    header, ps = hls.pieces(fp)
    total = sum(d for _o, _l, d in ps)
    with open(fp, "r+b") as f:
        b = bytearray(f.read(header))
        orig = bytes(b)
        moov = next(((i, s, h) for i, s, k, h in hls._boxes(b) if k == b"moov"), None)
        if moov is None:
            raise hls.NotPieces("no moov")
        mvhd, mvex = _child(b, *moov, b"mvhd"), _child(b, *moov, b"mvex")
        if mvhd is None or mvex is None:
            raise hls.NotPieces("no mvhd / mvex")
        at = mvhd[0]
        ts = struct.unpack(">I", b[at + (20 if b[at + 8] == 0 else 28):][:4])[0]
        want = round(total * ts)
        # mvhd: its duration field, in place
        if b[at + 8] == 0:
            was = struct.unpack(">I", b[at + 24:at + 28])[0]
            if want >= 1 << 32:
                raise hls.NotPieces("too long for a version 0 mvhd")
            b[at + 24:at + 28] = struct.pack(">I", want)
        else:
            was = struct.unpack(">Q", b[at + 32:at + 40])[0]
            b[at + 32:at + 40] = struct.pack(">Q", want)
        mehd = _child(b, *mvex, b"mehd")
        if mehd is not None:                       # there already: its value
            j = mehd[0]
            if b[j + 8] == 0:
                b[j + 12:j + 16] = struct.pack(">I", min(want, (1 << 32) - 1))
            else:
                b[j + 12:j + 20] = struct.pack(">Q", want)
        else:
            mi, ms, mh = moov
            xi, xs, _xh = mvex
            udta = _child(b, *moov, b"udta")
            new = struct.pack(">I4sB3xQ", 20, b"mehd", 1, want)   # version 1: 64-bit
            if (udta is None or udta[0] != xi + xs or udta[0] + udta[1] != mi + ms
                    or udta[1] < len(new) + 8):
                raise hls.NotPieces("no room for mehd (no encoder tag after mvex)")
            pad = udta[1] - len(new)
            region = (struct.pack(">I4s", xs + len(new), b"mvex") + b[xi + 8:xi + xs] + new
                      + struct.pack(">I4s", pad, b"free") + bytes(pad - 8))
            assert len(region) == xs + udta[1]
            b[xi:mi + ms] = region
        if bytes(b) == orig:                       # all right already
            return None
        f.seek(0)
        f.write(b)
    # a new date: browsers holding the old header fetch it again (ETag)
    return was / ts, want / ts


def main() -> int:
    """FILE…: those; --all MOVIES: every copy in MOVIES/.web/index.json
    (under web_copies.py's lock: not while it is making copies)."""
    args = sys.argv[1:]
    if args[:1] != ["--all"]:
        for a in args:
            print(a, set_length(a))
        return 0
    import web_copies
    movies = os.path.abspath(args[1] if len(args) > 1 else "movies")
    lock = web_copies.take_lock(movies)
    try:
        out_dir = os.path.join(movies, web_copies.WEB_DIR)
        index = web_copies.load_index(movies)
        done = right = bad = 0
        for ent in index.values():
            for r, e in (ent.get("rungs") or {}).items():
                if e.get("fmt") != web_copies.FMT:
                    continue
                fp = os.path.join(out_dir, e["file"])
                try:
                    if set_length(fp) is None:
                        right += 1
                    else:
                        done += 1
                except (OSError, hls.NotPieces) as ex:
                    bad += 1
                    print(f"not changed: {e['file']}: {ex}")
        print(f"length set in {done} copies, {right} right already, {bad} not changed")
    finally:
        lock.close()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
