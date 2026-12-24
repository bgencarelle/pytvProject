#!/usr/bin/env python3
"""A playlist begun at a place (?t=, EXT-X-START) and a ?debug player's
video requests in its log (?d=).  Makes a small clip; no browser.

    python utilities/test_hls_start.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import hls  # noqa: E402
import web_player as wp  # noqa: E402

FAILS = []


def check(what: str, ok, note: str = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'}  {what}" + (f"  [{note}]" if note and not ok else ""))
    if not ok:
        FAILS.append(what)


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        fp = os.path.join(t, "a.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=160x90:r=25:d=8", "-g", "25",
                        "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov+default_base_moof+global_sidx", fp],
                       check=True)
        plain = hls.playlist(fp, "/media/1/a.mov?q=360").decode()
        at = hls.playlist(fp, "/media/1/a.mov?q=360", 5.25).decode()
        tag = "#EXT-X-START:TIME-OFFSET=5.250,PRECISE=YES"
        check("no place: no start tag", "EXT-X-START" not in plain)
        check("a place: the tag, before the first piece", tag in at and at.index(tag) < at.index("#EXTINF"))
        check("… the first line still #EXTM3U, all else the same",
              at.startswith("#EXTM3U\n") and at.replace(tag + "\n", "") == plain)
        check("asked plain again: plain (nothing kept from the other)",
              hls.playlist(fp, "/media/1/a.mov?q=360").decode() == plain)
    for q, want in (("?t=12.5", 12.5), ("?q=360", 0), ("?t=", 0), ("?t=x", 0), ("?t=nan", 0), ("?t=inf", 0),
                    ("?t=-3", 0), ("?t=1e9", 0)):
        check(f"place asked {q}: {want}", wp._start_at("/hls/1/a.mov" + q) == want)

    log = []
    wp._log_lines = lambda sess, who, lines: log.extend((sess, who, ln) for ln in lines)
    h = types.SimpleNamespace(path="/media/1/a%20b.mov?q=360&d=ab12cd", headers={"Range": "bytes=0-9"})
    with wp._request_log(h, "video"):
        pass
    check("a ?debug player's request: when asked, when sent",
          len(log) == 2 and log[0][:2] == ("ab12cd", "S") and "asked: video a b.mov bytes=0-9" in log[0][2]
          and "sent: video" in log[1][2], str(log))
    log.clear()
    with wp._request_log(h, "video"):
        h.cut_off = True
    check("… cut off by the browser: said so", "cut off: video" in log[1][2], str(log))
    log.clear()
    h.path = "/media/1/a.mov?q=360"
    with wp._request_log(h, "video"):
        pass
    check("anyone else's: nothing logged", not log, str(log))
    h.path = "/media/1/a.mov?d=%0Aevil%22%3C"
    check("an id: letters and digits only", wp._debug_id(h) == "evil", wp._debug_id(h))
    h.path, h.headers = "/media/1/a%0AFAKE%20line.mov?d=ab", {}
    with wp._request_log(h, "video"):
        pass
    check("a name can't break the log's lines", not any("\n" in x[2] for x in log), str(log))
    print(f"{len(FAILS)} FAILED" if FAILS else "PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
