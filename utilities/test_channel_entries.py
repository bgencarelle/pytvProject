#!/usr/bin/env python3
"""
test_channel_entries.py – ChannelManager.offset() next to locate(): the
same offset, a card's own length, and chan.play (which play of which
entry) changing exactly at each entry – also each time round a channel
of one video – so what is kept per entry (app.py) is asked again then.

    python3 utilities/test_channel_entries.py

Exit code 0 = all pass.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from channel_manager import PAUSE_SENTINEL, Channel, ChannelManager  # noqa: E402

fails = 0


def check(what: str, ok: bool) -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what)
    fails += not ok


def main() -> int:
    cm = ChannelManager("/nonexistent")
    # a video of 10 s, a card of 4.5 s, a video of 7 s; one video of 5 s; one shifted 2 s
    cm.channels = {
        1: Channel(["a.mp4", PAUSE_SENTINEL, "b.mp4"], [10_000_000, 4_500_000, 7_000_000],
                   [0, 10_000_000, 14_500_000], 21_500_000),
        2: Channel(["only.mp4"], [5_000_000], [0], 5_000_000),
        3: Channel(["a.mp4", "b.mp4"], [3_000_000, 3_000_000], [0, 3_000_000], 6_000_000,
                   shift_us=2_000_000),
    }
    ref = 1000.0
    plays = []
    for t10 in range(500):                            # 50 s, every 0.1 s
        cm.offset(1, ref + t10 / 10, ref)
        plays.append(cm.channels[1].play)
    changes = sum(a != b for a, b in zip(plays, plays[1:]))
    check(f"a new play at each entry: {changes} in 50 s (want 6)", changes == 6)

    cm.offset(1, ref + 12, ref)
    check("a card's length is its own (4.5 s)", cm.channels[1].duration_us == 4_500_000)

    p = []
    for t in (0.1, 4.9, 5.1, 9.9, 10.1):
        cm.offset(2, ref + t, ref)
        p.append(cm.channels[2].play)
    check("one video: a new play each time round", p[0] == p[1] != p[2] == p[3] != p[4])

    cm.offset(3, ref + 0.5, ref)                      # shifted 2 s: 2.5 s into a.mp4
    check("the shift counts", cm.channels[3].path == "a.mp4" and cm.channels[3].play[1] == 0)
    cm.offset(3, ref + 1.5, ref)                      # 3.5 s: b.mp4
    check("the shift moves the entry", cm.channels[3].path == "b.mp4")

    for ch in (1, 2, 3):
        for t in (0.0, 3.3, 12.0, 20.0, -7.25, 1e9):
            off_us = cm.locate(ch, ref + t, ref)[1]
            check(f"ch {ch}: offset() = locate() at {t} s", abs(cm.offset(ch, ref + t, ref) - off_us / 1e6) < 1e-9)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
