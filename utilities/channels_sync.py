#!/usr/bin/env python3
"""
channels_sync.py – export the channels of one PyTV machine and import them
on another (the web server ↔ a local player), so both play the same
channel at the same moment.  No browser needed: a local player can stay
offline (the export goes over on a USB disk, scp, rsync …).

    python3 utilities/channels_sync.py export channels.zip                 # the channels, no videos
    python3 utilities/channels_sync.py export /media/usb/pytv --videos 480 # … and their 480p copies
    python3 utilities/channels_sync.py export DIR --videos 720,480 --channels 1,2,hidden/EMC
    python3 utilities/channels_sync.py export DIR --videos source          # … and the originals
    python3 utilities/channels_sync.py import DIR|ZIP [--library DIR …]    # dry run
    python3 utilities/channels_sync.py import DIR|ZIP [--library DIR …] --apply
    python3 utilities/channels_sync.py import DIR --quality 480 --apply  # only what a 480 machine plays
    python3 utilities/channels_sync.py diff DIR|ZIP     # what plays differently here
    python3 utilities/channels_sync.py missing /media/usb/videos --bundle DIR|ZIP --quality 480
    python3 utilities/channels_sync.py missing /media/a /media/b --quality source --json
    python3 utilities/channels_sync.py sizes [--channels …]   # what each --videos choice weighs
    python3 utilities/channels_sync.py ids [--movies movies]  # timeline ids, to compare by eye
    python3 utilities/channels_sync.py compare A B   # two playlist.json (or channel folders): the first difference

--channels: all (the default), some or one: numbers (1 or 01), folder
names (chan_01, hidden/EMC) or a hidden channel's name (EMC).

--videos: none (the default: the zip alone), source (the originals), one
or more copy sizes (480, or 720,480: utilities/web_copies.py's copies),
copies (every size there is), all (every size and the originals) or web
(what the browser player sends: the copies up to the site's best picture,
the originals only where it sends them – see channel_bundle.web_needs).
--static: the local player's static video too.  --list: every file.  With
videos the export is a folder – channels.zip, copies.json, pytv-copies/,
originals/ – since the files are big: on the same disk they are hard
links, else copies, and a file already there with the same size is
skipped, so an interrupted export can be run again.  A size some videos
haven't got is reported, not made up.

import: from a zip, as before; from a folder, its copies also go into this
machine's movies/.web (and its index), its originals into --originals-to
(default movies/library), and a video whose original is nowhere here
becomes "copy only": it plays from its copies, with the exported length,
as an original deleted after its copies were made.  Set LOCAL_QUALITY in
config.py to the size you brought (e.g. "480" on a Pi).

import --quality 480 (or source …) brings only what a machine set to that
plays: the 480p copy (else the next smaller), or the original where it is
no bigger than 480; --quality source: the originals.  The originals are
copied to --originals-to, or with --originals-in-place linked where they
are in the export folder (keep that disk mounted).

missing: which files the channels need at --quality (default this
machine's LOCAL_QUALITY) and which of them some plain folders – a USB disk
of videos, not an export – haven't got: every missing file, its size and
the channels that need it.  The channels are an export's (--bundle) or
this movies folder's.  A file is matched by its path's tail, else by name
and size if only one file has them (more: "ambiguous").  It writes
nothing.  Exit 0 complete, 1 missing or ambiguous, 2 bad input.

--library: where this machine keeps the videos (as configure.py --library),
searched for each video by the tail of its old path, then by name and size.
--no-site keeps this machine's site settings (movies/pytv.json); the remote
key is never carried over.  --remove-others empties channels here that the
export doesn't have (their links and settings; real files stay).

After an import every channel says "same timeline" or "timeline differs":
a difference means a video is missing or is not the same file (another
length).  diff (and the import's report) lists, per channel, what each
video plays here and on the exporting machine (e.g. "595 × 480p copy here
(original there)"), and the videos missing here or of another length.
The two machines also need the same reference time (config.py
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
    ap.add_argument("what", choices=["export", "import", "diff", "sizes", "ids", "missing", "compare"])
    ap.add_argument("paths", nargs="*", help="the export (a .zip, or a folder); missing: the folders to search")
    ap.add_argument("--movies", default=os.path.join(ROOT, getattr(config, "MOVIES_PATH", "movies")))
    ap.add_argument("--channels", action="append", help="only these channels (1,2,hidden/EMC; repeatable)")
    ap.add_argument("--videos", default="none", help="none, source, 480 / 720,480, copies, all, web")
    ap.add_argument("--static", action="store_true", help="export: the local player's static video too")
    ap.add_argument("--list", action="store_true", help="export: list every file")
    ap.add_argument("--links", action="store_true",
                    help="export: a file on another disk as a symlink, not a copy (for rsync --copy-links)")
    ap.add_argument("--move", action="store_true",
                    help="import: a file on another disk moved out of the export, not copied (a staging folder)")
    ap.add_argument("--library", action="append", default=[], help="a folder of videos here (repeatable)")
    ap.add_argument("--originals-to", help="import: where the export's originals go (movies/library)")
    ap.add_argument("--originals-in-place", action="store_true",
                    help="import: link the export's originals where they are, not copied")
    ap.add_argument("--quality", help="import: only what this quality plays; missing: what it needs "
                                      "(480, source …; missing's default: LOCAL_QUALITY)")
    ap.add_argument("--bundle", help="missing: the channels of this export (a .zip or folder), not --movies")
    ap.add_argument("--json", action="store_true", help="missing, compare: the result as JSON")
    ap.add_argument("--apply", action="store_true", help="import for real (else: show what it would do)")
    ap.add_argument("--no-site", action="store_true", help="keep this machine's site settings")
    ap.add_argument("--remove-others", action="store_true", help="empty channels the export doesn't have")
    a = ap.parse_args()
    movies = os.path.abspath(a.movies)
    if a.what == "missing":
        return missing(a, movies)
    if a.what == "compare":
        return compare(a)
    if not os.path.isdir(movies):
        sys.exit(f"no movies folder at {movies}")
    if len(a.paths) > 1:
        sys.exit("give one export (a .zip, or a folder)")
    a.zip = a.paths[0] if a.paths else None
    try:
        chans = cb.pick_channels(movies, a.channels)
        sizes, source = cb.parse_videos(a.videos)
    except ValueError as e:
        sys.exit(f"⚠ {e}")

    if a.what == "ids":
        for k, v in cb.timeline_ids(movies).items():
            print(f"{k:<24} {v}")
        return 0
    if a.what == "sizes":
        for k, (n, b) in sorted(cb.export_sizes(movies, chans).items(),
                                key=lambda x: (x[0] != "source", -int(x[0]) if x[0].isdigit() else 0)):
            print(f"{('originals' if k == 'source' else k + 'p copies'):<14} {n:>5} files  {b / 1e9:7.2f} GB")
        return 0
    if not a.zip:
        sys.exit("give the export (a .zip, or a folder)")
    if a.what == "export":
        if not sizes and not source and not a.static and a.zip.lower().endswith(".zip"):
            data = cb.export_bundle(movies, chans)
            with open(a.zip, "wb") as f:
                f.write(data)
            print(f"wrote {a.zip} ({len(data) // 1024} KB)")
        else:
            if os.path.isfile(a.zip):
                sys.exit(f"{a.zip} is a file: with videos the export is a folder")
            s = cb.export_folder(movies, a.zip, chans, a.videos, log=print, static=a.static, links=a.links)
            t = s["tally"]
            print(f"wrote {a.zip}: {len(s['channels'])} channel(s), {s['videos']} video(s); "
                  f"{t['files']} file(s) put there ({t['bytes'] / 1e9:.2f} GB), {t['skipped']} already there")
            total = sum(b for _, b in s["kinds"].values())
            for kind, (n, b) in sorted(s["kinds"].items(), key=lambda x: -x[1][1]):
                print(f"  {kind:<16} {n:>6} file(s)  {b / 1e9:8.2f} GB")
            if s["kinds"]:
                print(f"  {'in all':<16} {sum(n for n, _ in s['kinds'].values()):>6} file(s)  {total / 1e9:8.2f} GB")
            if a.list:
                for rel, b in s["files"]:
                    print(f"    {b / 1e6:9.1f} MB  {rel}")
            for k in s["missing"]:
                print(f"  ⚠ missing here (no original, no copy): {k}")
            for r, n in sorted(s["lack"].items()):
                print(f"  ⚠ {n} video(s) have no {r}p copy (utilities/web_copies.py --rungs {r} makes them)")
            if s["no_copies"]:
                print(f"  ⚠ {s['no_copies']} video(s) have no copies at all")
            if s["no_original"]:
                print(f"  ⚠ {s['no_original']} video(s) have no original here (only copies)")
        ids = cb.timeline_ids(movies)
        for k in (chans or ids):
            if k in ids:
                print(f"  {k:<24} {ids[k]}")
        return 0
    try:
        if a.what == "diff":
            data, _, _ = cb.read_source(a.zip)
            print(cb.plays_report(cb.plays(movies, data)))
            return 0
        plan = cb.import_folder(movies, a.zip, a.library, apply=a.apply, site=not a.no_site,
                                remove_others=a.remove_others, originals_to=a.originals_to,
                                originals_in_place=a.originals_in_place, quality=a.quality, move=a.move)
    except (ValueError, OSError) as e:
        sys.exit(f"⚠ {e}")
    print(cb.report(plan))
    if not a.apply:
        t = plan.get("incoming") or {}
        if t.get("files") or t.get("skipped"):
            print(f"would put {t['files']} file(s) here ({t['bytes'] / 1e9:.2f} GB), {t['skipped']} already here")
        if plan.get("originals"):
            print(f"originals: {'linked where they are in the export' if plan['originals'] == 'in place' else 'copied to ' + plan['originals']}"
                  " (--originals-to DIR or --originals-in-place to choose)")
        print("\n(a dry run – nothing changed; --apply to import)")
        return 0
    return 0 if all(c.get("same") and not c["missing"] for c in plan["channels"]) else 1


def compare(a) -> int:
    """The compare command: 0 the same timeline, 1 different, 2 bad input."""
    import json
    if len(a.paths) != 2:
        print("⚠ give two playlists (playlist.json files or channel folders)", file=sys.stderr)
        return 2
    try:
        r = cb.compare_playlists(*a.paths)
    except (ValueError, OSError) as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 2
    print(json.dumps(r, indent=1) if a.json else cb.compare_report(r))
    return 0 if r["same"] else 1


def missing(a, movies: str) -> int:
    """The missing command: 0 complete, 1 missing or ambiguous, 2 bad input."""
    import json
    if not a.paths:
        print("⚠ give the folder(s) to search", file=sys.stderr)
        return 2
    if not a.bundle and not os.path.isdir(movies):
        print(f"⚠ no movies folder at {movies}", file=sys.stderr)
        return 2
    try:
        r = cb.missing(movies, a.paths, a.bundle, a.channels, a.quality)
    except (ValueError, OSError) as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 2
    print(json.dumps(r, indent=1) if a.json else cb.missing_report(r))
    return 0 if r["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
