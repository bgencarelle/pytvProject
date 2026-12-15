#!/usr/bin/env python3
"""
playlist_builder.py – pause-card aware

• Adds a 3-second pause sentinel (“__PAUSE__”) after every movie and after the
  last one.  If `config.SINGLE_VID_PAUSE` is True, single-clip channels get
  the pause too.
• Can be run as a script **or** imported and called via
      build_all_playlists(path=None)
"""

from __future__ import annotations
import argparse, json, os, re, sys
from typing import List, Tuple

import av                               # PyAV
import config
from ordering import channel_videos, copy_info, stand_in

# ── constants ──────────────────────────────────────────────────────────────
CHAN_RE        = re.compile(r"^chan_(\d+)$", re.IGNORECASE)
VIDEO_RE       = re.compile(r"\.(mkv|mp4|mov|avi|webm|flv)$", re.IGNORECASE)
PAUSE_SENTINEL = "__PAUSE__"
PAUSE_US       = 3_000_000              # 3-second nominal gap


# ── low-level helpers ──────────────────────────────────────────────────────
def _probe_duration_us(fp: str) -> int:
    try:
        with av.open(fp) as c:
            s   = next((s for s in c.streams if s.type == "video"), None)
            dur = (
                s.duration * s.time_base if s and s.duration
                else c.duration / av.time_base if c.duration else 0
            )
            return max(0, int(dur * 1_000_000))
    except Exception:
        return 0


def video_duration_us(fp: str) -> int:
    """Length of *fp*; for an original deleted after its copies were made,
    the length measured from it back then (so the schedule doesn't move)."""
    if os.path.isfile(fp):
        return _probe_duration_us(fp)
    d = int(copy_info(fp).get("dur_us") or 0)
    if d:
        return d
    s = stand_in(fp)
    return _probe_duration_us(s) if s else 0


def pause_cards_on(root: str) -> bool:
    """Pause cards between videos?  movies/pytv.json, else config."""
    try:
        with open(os.path.join(root, "pytv.json"), encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and "pause_cards" in st:
            return bool(st["pause_cards"])
    except (OSError, ValueError):
        pass
    return bool(getattr(config, "PAUSE_CARDS", True))


def _signature(fp: str) -> list | None:
    """Size and change time of the file *fp* points at (None: not there)."""
    try:
        st = os.stat(fp)
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns]


def _old_playlist(dir_path: str) -> dict:
    try:
        with open(os.path.join(dir_path, "playlist.json"), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _build_channel(dir_path: str, pauses: bool = True,
                   known: dict | None = None, stats: dict | None = None
                   ) -> Tuple[List[str], List[int], dict]:
    """Return (files, durations_us) including pause sentinels, and each
    video's {rel: [size, mtime_ns, duration_us]}.  A video whose file is
    unchanged since *known* (the last playlist's) keeps its length without
    being opened again."""
    files, durs, probe = [], [], {}
    known = known if isinstance(known, dict) else {}
    # videos, and folders of videos (sub-folders too), in natural order
    for rel in channel_videos(dir_path):
        fp = os.path.join(dir_path, rel)
        sig = _signature(fp)
        old = known.get(rel)
        if sig and isinstance(old, list) and len(old) == 3 and old[:2] == sig and old[2]:
            dur = int(old[2])
            if stats is not None:
                stats["reused"] = stats.get("reused", 0) + 1
        else:
            dur = video_duration_us(fp)
            if stats is not None:
                stats["measured"] = stats.get("measured", 0) + 1
        if dur:
            files.append(rel)
            durs.append(dur)
            if sig:
                probe[rel] = sig + [dur]

    add_pause = pauses and (len(files) > 1 or getattr(config, "SINGLE_VID_PAUSE", False))
    if not add_pause:
        return files, durs, probe

    out_f, out_d = [], []
    for fn, dur in zip(files, durs):
        out_f.extend([fn, PAUSE_SENTINEL])
        out_d.extend([dur, PAUSE_US])

    return out_f, out_d, probe


def _write_playlist(dir_path: str, files: List[str], durs: List[int],
                    probe: dict | None = None, old: dict | None = None) -> None:
    if not files:
        print(f"  └─ No playable videos in {os.path.basename(dir_path)} – skipped")
        return

    start_us = [0]
    for d in durs[:-1]:
        start_us.append(start_us[-1] + d)
    total_us = start_us[-1] + durs[-1]

    data = {
        "files":        files,
        "durations_us": durs,
        "start_us":     start_us,
        "total_us":     total_us,
        "probe":        probe or {},          # lengths, so the next build skips unchanged files
    }

    out_fp = os.path.join(dir_path, "playlist.json")
    if old == data:                           # the same as before: leave it be
        print(f"  └─ unchanged {out_fp}")
        return
    try:
        with open(out_fp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        print(f"  └─ wrote {out_fp}")
    except Exception as exc:
        print(f"  └─ ERROR writing {out_fp}: {exc}", file=sys.stderr)


# ── public API ─────────────────────────────────────────────────────────────
def build_all_playlists(root: str | None = None, fresh: bool = False) -> None:
    """
    Build / refresh playlist.json in every chan_<n> folder under *root*.

    Parameters
    ----------
    root : str | None
        Root directory that contains the channel sub-folders.
        Defaults to config.MOVIES_PATH.
    fresh : bool
        Measure every video again, even unchanged ones.
    """
    root = os.path.abspath(root or getattr(config, "MOVIES_PATH", "movies"))
    if not os.path.isdir(root):
        sys.exit(f"Movies path not found: {root}")

    pauses = pause_cards_on(root)
    print(f"Scanning {root}" + ("" if pauses else "  (no pause cards)"))
    stats: dict = {}

    def one(path: str) -> None:
        old = _old_playlist(path)
        known = None if fresh else old.get("probe")
        files, durs, probe = _build_channel(path, pauses, known, stats)
        _write_playlist(path, files, durs, probe, old)

    for ent in os.scandir(root):
        if ent.is_dir() and CHAN_RE.match(ent.name):
            ch = int(CHAN_RE.match(ent.name).group(1))
            print(f"· Channel {ch:02d} ({ent.path})")
            one(ent.path)

    hidden = os.path.join(root, "hidden")          # link-only channels
    if os.path.isdir(hidden):
        for ent in sorted(os.scandir(hidden), key=lambda e: e.name):
            if ent.is_dir() and not ent.name.startswith("."):
                print(f"· Hidden channel {ent.name} ({ent.path})")
                one(ent.path)
    print(f"Lengths: {stats.get('measured', 0)} measured, "
          f"{stats.get('reused', 0)} unchanged files reused")


# ── CLI entry-point ────────────────────────────────────────────────────────
def _cli() -> None:
    ap = argparse.ArgumentParser(description="Generate playlist.json caches.")
    ap.add_argument(
        "movies_path",
        nargs="?",
        default=None,
        help="Root dir containing chan_<n> folders "
             "(defaults to config.MOVIES_PATH)",
    )
    ap.add_argument("--fresh", action="store_true",
                    help="measure every video again, even unchanged ones")
    args = ap.parse_args()
    build_all_playlists(args.movies_path, fresh=args.fresh)


if __name__ == "__main__":
    _cli()
