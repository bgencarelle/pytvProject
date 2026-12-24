"""HLS playlists for the web copies – no new files.

The copies are fragmented MP4 (utilities/web_copies.py): a header (ftyp +
moov), a table of the pieces (sidx), then a piece (moof + mdat) per second,
each starting on a keyframe.  An iPhone's own player reads an MP4 like that
from end to end before it plays (it doesn't use the table), but it plays HLS
from the first piece.  HLS can name parts of one file – the header as the
map, groups of pieces as byte ranges – so the playlist points into the copy
as it is:

    #EXT-X-MAP:URI="<copy>",BYTERANGE="<header bytes>@0"
    #EXTINF:2.000,
    #EXT-X-BYTERANGE:<bytes>@<offset>
    <copy>

Segments of about SEG_S seconds: Apple's usual 6 s would mean fetching up
to 6 s before the scheduled moment when tuning in mid-clip.
"""
from __future__ import annotations

import math
import os
import struct
import threading

SEG_S = 2.0                   # seconds per segment, about (pieces are 1 s)
READ = 1 << 18                # the header and piece table: well inside this
_CACHE: dict = {}             # (path, size, mtime, uri) → playlist bytes
_LOCK = threading.Lock()
_KEEP = 256


class NotPieces(ValueError):
    """Not a fragmented copy with a piece table (an original, an old copy)."""


def _boxes(b: bytes, start: int = 0):
    i = start
    while i + 8 <= len(b):
        size, kind = struct.unpack(">I4s", b[i:i + 8])
        head = 8
        if size == 1:
            size = struct.unpack(">Q", b[i + 8:i + 16])[0]
            head = 16
        if size < head:
            return
        yield i, size, kind, head
        i += size


def pieces(fp: str) -> tuple[int, list[tuple[int, int, float]]]:
    """(header bytes, [(offset, bytes, seconds)] per piece) of copy *fp*."""
    with open(fp, "rb") as f:
        b = f.read(READ)
    try:
        return _pieces(b)
    except (struct.error, IndexError) as e:      # cut short, or damaged
        raise NotPieces(f"a damaged header ({e})") from None


def _pieces(b: bytes) -> tuple[int, list[tuple[int, int, float]]]:
    header = None
    for i, size, kind, head in _boxes(b):
        if kind == b"moov":
            header = i + size                    # ftyp + moov: the map
        elif kind == b"sidx":
            if header is None:
                raise NotPieces("a piece table before the header")
            p = i + head
            version = b[p]
            ts = struct.unpack(">I", b[p + 8:p + 12])[0]
            p += 12
            if version == 0:
                _ept, first = struct.unpack(">II", b[p:p + 8]); p += 8
            else:
                _ept, first = struct.unpack(">QQ", b[p:p + 16]); p += 16
            n = struct.unpack(">H", b[p + 2:p + 4])[0]; p += 4
            if not n or not ts:                  # before dur / ts: a bad copy, not a crash
                raise NotPieces("an empty piece table")
            at = i + size + first                # the first piece
            out = []
            for _ in range(n):
                ref, dur = struct.unpack(">II", b[p:p + 8]); p += 12
                if ref >> 31:
                    raise NotPieces("a nested piece table")
                length = ref & 0x7FFFFFFF
                out.append((at, length, dur / ts))
                at += length
            return header, out                   # the first table: the picture's
        elif kind == b"moof":
            break
    raise NotPieces("no piece table")


def playlist(fp: str, uri: str, start: float = 0.0) -> bytes:
    """The HLS playlist of copy *fp*, its pieces fetched from *uri*; with
    *start* (s) a player begins there (EXT-X-START), nothing before it
    fetched and no seek needed."""
    body = _playlist(fp, uri)
    if not start > 0:
        return body
    head, rest = body.split(b"\n", 1)
    return head + f"\n#EXT-X-START:TIME-OFFSET={start:.3f},PRECISE=YES\n".encode() + rest


def _playlist(fp: str, uri: str) -> bytes:
    st = os.stat(fp)
    key = (fp, st.st_size, st.st_mtime_ns, uri)
    with _LOCK:
        hit = _CACHE.get(key)
    if hit is not None:
        return hit
    header, ps = pieces(fp)
    segs, cur = [], None
    for off, length, dur in ps:                  # group the pieces into ~SEG_S
        if cur and cur[2] + dur > SEG_S + 0.01:
            segs.append(cur)
            cur = None
        if cur is None:
            cur = [off, 0, 0.0]
        elif cur[0] + cur[1] != off:
            raise NotPieces(f"pieces not back to back at {off}")
        cur[1] += length
        cur[2] += dur
    if cur:
        segs.append(cur)
    q = uri.replace('"', "%22")
    lines = ["#EXTM3U", "#EXT-X-VERSION:7",
             f"#EXT-X-TARGETDURATION:{math.ceil(max(s[2] for s in segs))}",
             "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS",
             f'#EXT-X-MAP:URI="{q}",BYTERANGE="{header}@0"']
    for off, length, dur in segs:
        lines += [f"#EXTINF:{dur:.5f},", f"#EXT-X-BYTERANGE:{length}@{off}", uri]
    lines.append("#EXT-X-ENDLIST")
    out = ("\n".join(lines) + "\n").encode()
    with _LOCK:
        while len(_CACHE) >= _KEEP:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = out
    return out
