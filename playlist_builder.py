#!/usr/bin/env python3
"""
playlist_builder.py – card aware

• Puts a card (the pause sentinel “__PAUSE__”) after a video wherever the
  channel's rules want one (cards.py: every gap, the end of a sub-folder, a
  new person or question, every nth video), as long as its template says,
  and writes the template's name beside it (playlist.json "cards").  If
  `config.SINGLE_VID_PAUSE` is True, single-clip channels get cards too.
• A channel that follows another (channel.json "follow") has no playlist of
  its own: it plays its source's.
• Can be run as a script **or** imported and called via
      build_all_playlists(path=None)
"""

from __future__ import annotations
import argparse, json, os, re, sys
from typing import List, Tuple

import av                               # PyAV
import cards
import config
from ordering import channel_videos, copy_info, natural_key, stand_in

# ── constants ──────────────────────────────────────────────────────────────
CHAN_RE        = re.compile(r"^chan_(\d+)$", re.IGNORECASE)
VIDEO_RE       = re.compile(r"\.(mkv|mp4|mov|avi|webm|flv)$", re.IGNORECASE)
PAUSE_SENTINEL = "__PAUSE__"
SETTINGS_FILE  = "channel.json"


# ── low-level helpers ──────────────────────────────────────────────────────
def _probe_duration_us(fp: str) -> int:
    """Length of *fp* in whole µs (truncated), exactly: the video stream's
    duration × time_base is a Fraction, the container's is in
    av.time_base units – integer maths either way, never a float, so two
    machines measuring the same file always get the same number."""
    try:
        with av.open(fp) as c:
            s = next((s for s in c.streams if s.type == "video"), None)
            if s and s.duration and s.time_base:
                return max(0, int(s.duration * s.time_base * 1_000_000))
            if c.duration:
                return max(0, c.duration * 1_000_000 // av.time_base)
            return 0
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


def _read_json(fp: str) -> dict:
    try:
        with open(fp, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _held(dir_path: str, was: dict, rels: list) -> list[str]:
    """Videos of the last playlist whose link is still in the folder but leads
    nowhere – a clone that lacks some, a disk not there: they keep their place
    and length (a card holds it: cards.HOLDER), or everything after them would
    play at another time than everywhere else.  A link taken out is taken out."""
    out, there = [], set(rels)
    for rel in was:
        if rel in there or rel == PAUSE_SENTINEL:
            continue
        at = dir_path
        for part in rel.split("/"):
            at = os.path.join(at, part)
            if not os.path.exists(at):
                if os.path.islink(at):
                    out.append(rel)
                break
    return out


def _build_channel(dir_path: str, rules: dict | None = None,
                   known: dict | None = None, stats: dict | None = None,
                   tpls: dict | None = None, names: dict | None = None,
                   was: dict | None = None) -> Tuple[List[str], List[int], dict, List[str]]:
    """Return (files, durations_us) including cards, each video's
    {rel: [size, mtime_ns, duration_us]} and each entry's card template
    ("" for a video).  A video whose file is unchanged since *known* (the
    last playlist's) keeps its length without being opened again.  *was*: the
    last playlist's lengths, for the ones not here now (_held)."""
    files, durs, probe = [], [], {}
    known = known if isinstance(known, dict) else {}
    # videos, and folders of videos (sub-folders too), in natural order
    rels = channel_videos(dir_path)
    held = set(_held(dir_path, was or {}, rels))
    if held:
        rels = sorted([*rels, *held], key=lambda r: [natural_key(p) for p in r.split("/")])
        print(f"  └─ {len(held)} video(s) not here: a “{cards.HOLDER}” card holds their time")
    for rel in rels:
        if rel in held:
            files.append(rel)
            durs.append(int(was[rel]))
            continue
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

    rules = rules if rules is not None else dict(cards.RULES_DEFAULT)
    if not files or not (len(files) > 1 or getattr(config, "SINGLE_VID_PAUSE", False)):
        return files, durs, probe, [""] * len(files)
    tpls = tpls or cards.templates({}, _positions())
    from channel_manager import file_words
    info = []
    for rel in files:
        fp = os.path.join(dir_path, rel)
        # its folder: where the video really is (a channel of links to
        # single videos still knows which folder each came from)
        info.append({"dir": os.path.dirname(os.path.realpath(fp)), **file_words(fp, names)})

    out_f, out_d, out_c = [], [], []
    n = len(files)
    for i, (fn, dur) in enumerate(zip(files, durs)):
        out_f.append(fn)
        out_d.append(dur)
        out_c.append("")
        name = cards.card_after(rules, i, n, info[i], info[(i + 1) % n])
        if name:
            tpl = tpls.get(name) or tpls[cards.DEFAULT_TEMPLATE]
            out_f.append(PAUSE_SENTINEL)
            out_d.append(int(round(tpl["sec"] * 1_000_000)))
            out_c.append(tpl["name"])
    return out_f, out_d, probe, out_c


def _positions():
    from channel_manager import TITLE_POS
    return TITLE_POS


def _playlist_data(files: List[str], durs: List[int], probe: dict | None = None,
                   card_names: List[str] | None = None) -> dict | None:
    """playlist.json's contents (None: no playable videos)."""
    if not files:
        return None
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
        "cards":        card_names or [""] * len(files),   # each card's template
    }
    return data


def _write_playlist(dir_path: str, files: List[str], durs: List[int],
                    probe: dict | None = None, old: dict | None = None,
                    card_names: List[str] | None = None) -> None:
    data = _playlist_data(files, durs, probe, card_names)
    if data is None:
        print(f"  └─ No playable videos in {os.path.basename(dir_path)} – skipped")
        return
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
def _channel(path: str, root: str, stats, fresh, tpls, pauses, site_names):
    """(settings, the old playlist, _build_channel()'s result – None for a
    channel that follows another) – the one set of rules."""
    from channel_manager import normalize_file_text, normalize_meta
    if pauses is None or tpls is None or site_names is None:
        site = _read_json(os.path.join(root, "pytv.json"))
        pauses = pause_cards_on(root) if pauses is None else pauses
        tpls = tpls or cards.templates(site, _positions())
        site_names = normalize_file_text(site.get("file_text"))["names"] if site_names is None else site_names
    st = _read_json(os.path.join(path, SETTINGS_FILE))
    old = _old_playlist(path)
    hold = cards.hold_name(st)
    if hold and not st.get("follow") and not channel_videos(path):   # no videos, on purpose: one long card
        tpl = tpls.get(hold) or tpls[cards.HOLD]
        fp = os.path.join(root, cards.CARD_SOUND_DIR, tpl["sound"])
        song = video_duration_us(fp) if tpl["sound"] and tpl["loop"] and os.path.isfile(fp) else 0
        return st, old, ([PAUSE_SENTINEL], [cards.hold_us(song)], {}, [tpl["name"]])
    if st.get("follow"):                      # plays its source's timeline
        return st, old, None
    known = None if fresh else old.get("probe")
    rules = cards.channel_rules(st, pauses, tpls)
    names = {**site_names, **normalize_meta(st.get("meta"))["names"]}
    try:
        was = {f: int(d) for f, d in zip(old["files"], old["durations_us"]) if int(d) > 0}
    except (KeyError, TypeError, ValueError):
        was = {}
    return st, old, _build_channel(path, rules, known, stats, tpls, names, was)


def channel_playlist(path: str, root: str, **kw) -> dict | None:
    """What build_channel_playlist() would write to *path*/playlist.json,
    nothing written (None: a follower, or no playable videos) – for
    callers that must not change the folder."""
    _, _, built = _channel(path, root, kw.get("stats"), kw.get("fresh", False), kw.get("tpls"),
                           kw.get("pauses"), kw.get("site_names"))
    return None if built is None else _playlist_data(*built)


def build_channel_playlist(path: str, root: str, stats: dict | None = None, fresh: bool = False,
                           tpls: dict | None = None, pauses: bool | None = None,
                           site_names: dict | None = None) -> None:
    """Build / refresh one channel folder's playlist.json (*root*: the
    movies folder, for the site's settings) – the one set of rules."""
    st, old, built = _channel(path, root, stats, fresh, tpls, pauses, site_names)
    if built is None:
        # plays its source's timeline: no playlist of its own
        if os.path.isfile(os.path.join(path, "playlist.json")):
            os.remove(os.path.join(path, "playlist.json"))
        print(f"  └─ follows channel {st['follow']}")
        return
    files, durs, probe, card_names = built
    _write_playlist(path, files, durs, probe, old, card_names)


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
    site = _read_json(os.path.join(root, "pytv.json"))
    tpls = cards.templates(site, _positions())
    from channel_manager import normalize_file_text, normalize_meta
    site_names = normalize_file_text(site.get("file_text"))["names"]
    print(f"Scanning {root}" + ("" if pauses else "  (no pause cards unless a channel has its own)"))
    stats: dict = {}

    def one(path: str) -> None:
        build_channel_playlist(path, root, stats=stats, fresh=fresh, tpls=tpls,
                               pauses=pauses, site_names=site_names)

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
