#!/usr/bin/env python3
"""
test_channel_fallback.py – a channel folder without playlist.json (or with a
broken one) must load as the very same channel as after the playlist
builder ran: same entries, lengths, start times, total, cards, shift and
timeline id.  (ChannelManager._load_playlist builds it with
playlist_builder.build_channel_playlist – this checks it stays that way.)

Builds throw-away movies folders from test_movies/ videos: a numbered
channel and a hidden one, pause cards on, one channel shifted.

    python3 utilities/test_channel_fallback.py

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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from channel_manager import ChannelManager, timeline_id  # noqa: E402
from playlist_builder import build_all_playlists  # noqa: E402

TM = os.path.join(ROOT, "test_movies")
fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def shape(chan) -> dict:
    return {"files": [os.path.basename(f) for f in chan.files], "durations_us": list(chan.durations_us),
            "start_us": list(chan.start_us), "total_us": chan.total_us, "cards": list(chan.cards),
            "shift_us": chan.shift_us, "tl": timeline_id(chan)}


def channels(root: str) -> dict:
    with contextlib.redirect_stdout(io.StringIO()):
        cm = ChannelManager(root)
    out = {f"chan_{n:02d}": shape(c) for n, c in cm.channels.items()}
    out.update({f"hidden/{k}": shape(c) for k, c in cm.hidden.items()})
    return out


def folder() -> str:
    t = tempfile.mkdtemp()
    root = os.path.join(t, "movies")
    for d, src in (("chan_01", "chan_01"), ("chan_02", "chan_02"), ("hidden/EMC", "chan_02")):
        os.makedirs(os.path.join(root, d))
        for f in sorted(os.listdir(os.path.join(TM, src))):
            if f.endswith(".mp4"):
                os.symlink(os.path.join(TM, src, f), os.path.join(root, d, f))
    with open(os.path.join(root, "pytv.json"), "w") as f:
        json.dump({"pause_cards": True}, f)
    with open(os.path.join(root, "chan_02", "channel.json"), "w") as f:
        json.dump({"shift": 3600}, f)
    return root


def playlists(root: str) -> list[str]:
    return [os.path.join(dp, "playlist.json") for dp, _, fs in os.walk(root) if "playlist.json" in fs]


def main() -> int:
    root = folder()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            build_all_playlists(root)
        built = channels(root)
        check("built: three channels with cards", len(built) == 3 and all(
            "__PAUSE__" in c["files"] for c in built.values()), ", ".join(built))
        check("built: chan_02 shifted", built["chan_02"]["shift_us"] == 3600 * 1_000_000)

        for case, spoil in (("no playlist.json", os.remove),
                            ("a broken playlist.json", lambda fp: open(fp, "w").write("{not json"))):
            for fp in playlists(root):
                spoil(fp)
            again = channels(root)
            for k in built:
                a, b = built[k], again.get(k)
                diff = [f for f in a if b is None or a[f] != b[f]]
                check(f"{case}: {k} the same", not diff, ", ".join(diff))
            check(f"{case}: playlists written again", len(playlists(root)) == 3)
    finally:
        shutil.rmtree(os.path.dirname(root))
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
