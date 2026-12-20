#!/usr/bin/env python3
"""
channels_sync.py – export the channels of one PyTV machine and import them
on another (the web server ↔ a local player), so both play the same
channel at the same moment.  No browser needed: a local player can stay
offline (the zip goes over on a USB stick, scp, …).  The videos themselves
are copied separately (rsync, a disk); the import finds them again.

    python3 utilities/channels_sync.py export channels.zip [--movies movies]
    python3 utilities/channels_sync.py import channels.zip [--library DIR …]           # dry run
    python3 utilities/channels_sync.py import channels.zip [--library DIR …] --apply
    python3 utilities/channels_sync.py ids [--movies movies]       # timeline ids, to compare by eye

--library: where this machine keeps the videos (as configure.py --library),
searched for each video by the tail of its old path, then by name and size.
--no-site keeps this machine's site settings (movies/pytv.json); the remote
key is never carried over.  --remove-others empties channels here that the
export doesn't have (their links and settings; real files stay).

After an import every channel says "same timeline" or "timeline differs":
a difference means a video is missing or is not the same file (another
length).  The two machines also need the same reference time (config.py
REFERENCE_DATETIME / REFERENCE_TZ) and clocks kept together (chrony).
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config  # noqa: E402
import channel_bundle as cb  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["export", "import", "ids"])
    ap.add_argument("zip", nargs="?")
    ap.add_argument("--movies", default=os.path.join(ROOT, getattr(config, "MOVIES_PATH", "movies")))
    ap.add_argument("--library", action="append", default=[], help="a folder of videos here (repeatable)")
    ap.add_argument("--apply", action="store_true", help="import for real (else: show what it would do)")
    ap.add_argument("--no-site", action="store_true", help="keep this machine's site settings")
    ap.add_argument("--remove-others", action="store_true", help="empty channels the export doesn't have")
    a = ap.parse_args()
    movies = os.path.abspath(a.movies)
    if not os.path.isdir(movies):
        sys.exit(f"no movies folder at {movies}")

    if a.what == "ids":
        for k, v in cb.timeline_ids(movies).items():
            print(f"{k:<24} {v}")
        return 0
    if not a.zip:
        sys.exit("give the zip file")
    if a.what == "export":
        data = cb.export_bundle(movies)
        with open(a.zip, "wb") as f:
            f.write(data)
        print(f"wrote {a.zip} ({len(data) // 1024} KB)")
        for k, v in cb.timeline_ids(movies).items():
            print(f"  {k:<24} {v}")
        return 0
    with open(a.zip, "rb") as f:
        data = f.read()
    try:
        if a.apply:
            plan = cb.apply_import(movies, data, a.library, site=not a.no_site, remove_others=a.remove_others)
        else:
            plan = cb.plan_import(movies, data, a.library, a.remove_others)
    except ValueError as e:
        sys.exit(f"⚠ {e}")
    print(cb.report(plan))
    if not a.apply:
        print("\n(a dry run – nothing changed; --apply to import)")
        return 0
    return 0 if all(c.get("same") for c in plan["channels"]) else 1


if __name__ == "__main__":
    sys.exit(main())
