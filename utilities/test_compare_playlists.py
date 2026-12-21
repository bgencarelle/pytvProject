#!/usr/bin/env python3
"""
test_compare_playlists.py – `utilities/channels_sync.py compare A B`: the
first difference between two playlists, as the timeline id sees them.

    python3 utilities/test_compare_playlists.py

Exit code 0 = all pass.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
CLI = [sys.executable, os.path.join(ROOT, "utilities", "channels_sync.py"), "compare"]
fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def playlist(files, durs, cards=None) -> dict:
    start = [0]
    for d in durs[:-1]:
        start.append(start[-1] + d)
    return {"files": files, "durations_us": durs, "start_us": start, "total_us": sum(durs),
            "cards": cards or [""] * len(files)}


def write(path: str, data) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))
    return path


def run(*args) -> tuple[int, dict | None, str]:
    r = subprocess.run(CLI + list(args) + ["--json"], capture_output=True, text=True)
    try:
        return r.returncode, json.loads(r.stdout), r.stderr
    except ValueError:
        return r.returncode, None, r.stdout + r.stderr


def main() -> int:
    t = tempfile.mkdtemp()
    try:
        base = playlist(["a.mp4", "__PAUSE__", "b.mp4", "c.mp4"], [10_000_000, 3_000_000, 7_000_000, 5_000_000],
                        ["", "Classic", "", ""])
        a = write(os.path.join(t, "a.json"), base)

        code, r, _ = run(a, write(os.path.join(t, "same.json"), base))
        check("identical → exit 0, same timeline id", code == 0 and r and r["same"] and r["tl"][0] == r["tl"][1],
              f"exit {code}")

        longer = dict(base, durations_us=[10_000_000, 3_000_000, 7_000_001, 5_000_000])
        code, r, _ = run(a, write(os.path.join(t, "dur.json"), longer))
        d = (r or {}).get("diff") or {}
        check("1 µs longer → exit 1, entry 2, durations_us",
              code == 1 and d.get("index") == 2 and d.get("field") == "durations_us"
              and d.get("a") == 7_000_000 and d.get("b") == 7_000_001, str(d))
        check("… and the timeline ids differ", r and r["tl"][0] != r["tl"][1])

        code, r, _ = run(a, write(os.path.join(t, "card.json"), dict(base, cards=["", "Quiz", "", ""])))
        d = (r or {}).get("diff") or {}
        check("another card template → entry 1, cards", code == 1 and d.get("index") == 1 and d.get("field") == "cards",
              str(d))

        swapped = dict(base, files=["a.mp4", "__PAUSE__", "c.mp4", "b.mp4"])
        code, r, _ = run(a, write(os.path.join(t, "order.json"), swapped))
        d = (r or {}).get("diff") or {}
        check("another order → entry 2, files", code == 1 and d.get("index") == 2 and d.get("field") == "files"
              and d.get("a") == "b.mp4" and d.get("b") == "c.mp4", str(d))

        more = playlist(base["files"] + ["d.mp4"], base["durations_us"] + [1_000_000], base["cards"] + [""])
        code, r, _ = run(a, write(os.path.join(t, "more.json"), more))
        d = (r or {}).get("diff") or {}
        check("one more entry → entry 4, files, A at its end", code == 1 and d.get("index") == 4
              and d.get("field") == "files" and "end" in str(d.get("a")), str(d))

        nfd = dict(base, files=[unicodedata.normalize("NFD", "é.mp4"), "__PAUSE__", "b.mp4", "c.mp4"])
        nfc = dict(base, files=[unicodedata.normalize("NFC", "é.mp4"), "__PAUSE__", "b.mp4", "c.mp4"])
        code, r, _ = run(write(os.path.join(t, "nfd.json"), nfd), write(os.path.join(t, "nfc.json"), nfc))
        check("é spelled NFD (macOS) vs NFC (Linux) → the same", code == 0 and r and r["same"], f"exit {code}")

        sub = dict(base, files=["shows/a.mp4", "__PAUSE__", "b.mp4", "c.mp4"])
        code, r, _ = run(a, write(os.path.join(t, "sub.json"), sub))
        check("a/ sub-folder in the name: the timeline sees the name → the same", code == 0 and r and r["same"],
              f"exit {code}")

        # channel folders: their shift counts
        fa, fb = os.path.join(t, "chan_a"), os.path.join(t, "chan_b")
        write(os.path.join(fa, "playlist.json"), base)
        write(os.path.join(fb, "playlist.json"), base)
        write(os.path.join(fb, "channel.json"), {"shift": 3600})
        code, r, _ = run(fa, fb)
        d = (r or {}).get("diff") or {}
        check("folders, one shifted 1 h → shift_us", code == 1 and d.get("field") == "shift_us"
              and d.get("a") == 0 and d.get("b") == 3_600_000_000, str(d))
        code, r, _ = run(os.path.join(fa, "playlist.json"), os.path.join(fb, "playlist.json"))
        check("the same two as playlist.json files: no shift → the same", code == 0, f"exit {code}")

        # the timeline id is the one the players use
        import channel_bundle as cb
        from playlist_builder import build_all_playlists
        movies = os.path.join(t, "movies")
        os.makedirs(os.path.join(movies, "chan_01"))
        tm = os.path.join(ROOT, "test_movies", "chan_02")
        for n in sorted(os.listdir(tm)):
            if n.endswith(".mp4"):
                os.symlink(os.path.join(tm, n), os.path.join(movies, "chan_01", n))
        write(os.path.join(movies, "chan_01", "channel.json"), {"shift": 90})
        with contextlib.redirect_stdout(io.StringIO()):
            build_all_playlists(movies)
            ids = cb.timeline_ids(movies)
        code, r, _ = run(os.path.join(movies, "chan_01"), os.path.join(movies, "chan_01"))
        check("a built channel folder: its id is channels_sync ids'", r and r["tl"][0] == ids.get("chan_01"),
              f"{(r or {}).get('tl')} vs {ids.get('chan_01')}")

        print("bad input → exit 2")
        check("one path", run(a)[0] == 2)
        check("no such file", run(a, os.path.join(t, "nope.json"))[0] == 2)
        check("not JSON", run(a, write(os.path.join(t, "bad.json"), "{not json"))[0] == 2)
        check("JSON, not a playlist", run(a, write(os.path.join(t, "x.json"), {"files": 3}))[0] == 2)
        check("lengths missing", run(a, write(os.path.join(t, "y.json"), {"files": ["a.mp4"], "durations_us": [],
                                                                            "start_us": [], "total_us": 0}))[0] == 2)
    finally:
        shutil.rmtree(t)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
