#!/usr/bin/env python3
"""
test_web_ladder.py – the sizes the browser player is offered and the line
each needs (web_player.web_copies: each size's kbps is its costliest copy):
the change-over's static_video.mp4 never counts – the browser draws its
snow live, and noise compresses worst of all (its 720p copy here ran at
4.3 Mbit/s against the clips' 2.0, so a step up to 720p wanted a 12.8
Mbit/s line instead of 6.1).

    python3 utilities/test_web_ladder.py      Exit code 0 = all pass.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import web_player  # noqa: E402

fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    fails += 0 if ok else 1
    print(f"  {'ok  ' if ok else 'FAIL'} {what}" + (f"  ({detail})" if detail else ""))


def main() -> int:
    t = tempfile.mkdtemp()
    try:
        mv = os.path.join(t, "movies")
        os.makedirs(os.path.join(mv, "chan_01"))
        os.makedirs(os.path.join(mv, ".web"))
        index = {}
        for real, k720, k480 in ((os.path.join(mv, "chan_01", "a.mp4"), 2000, 1100),
                                 (os.path.join(mv, "chan_01", "b.mp4"), 1500, 900),
                                 (os.path.join(mv, "static_video.mp4"), 4273, 1754)):
            open(real, "wb").write(b"x")
            s = os.stat(real)
            rungs = {}
            for rung, kb in (("720", k720), ("480", k480)):
                name = f"{os.path.basename(real)} [{rung}p].mp4"
                open(os.path.join(mv, ".web", name), "wb").write(b"x")
                rungs[rung] = {"file": name, "kbps": kb, "height": int(rung)}
            index[real] = {"src": {"size": s.st_size, "mtime_ns": s.st_mtime_ns}, "rungs": rungs}
        json.dump(index, open(os.path.join(mv, ".web", "index.json"), "w"))
        w = web_player.web_copies(mv)
        kb = {r["name"]: r["kbps"] for r in w["rungs"]}
        check("each size: its costliest clip's kbps", kb == {"720": 2000, "480": 1100}, str(kb))
        check("the static video's copies left out", all("static_video" not in k for k in w["map"]),
              str(sorted(os.path.basename(k) for k in w["map"])))
    finally:
        shutil.rmtree(t, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
