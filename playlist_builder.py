#!/usr/bin/env python3
"""
playlist_builder.py – what each channel plays, worked out: the length of
every video, and the cards between them.

• Puts a card after a video wherever the channel's rules want one (cards.py:
  every gap, the end of a sub-folder, a new person or question, every nth
  video), as long as its template says.  If `config.SINGLE_VID_PAUSE` is
  True, single-clip channels get cards too.
• A channel that follows another has nothing of its own: it plays its source's.
• Run at every Save on the setup page (configure.py), on the machine whose
  channels they are.  A machine that fetches its channels takes them as they
  come: it never measures or decides anything here.
• By hand: .venv/bin/python playlist_builder.py [MOVIES] [--fresh]
"""
from __future__ import annotations
import argparse
import json
import os
import sys
import time

import av                               # PyAV
import cards
import config
from ordering import copy_info, stand_in

# ── constants ──────────────────────────────────────────────────────────────
PAUSE_SENTINEL = "__PAUSE__"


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


def video_duration_us(fp: str, root: str | None = None) -> int:
    """Length of *fp*; for an original deleted after its copies were made,
    the length measured from it back then (so the schedule doesn't move)."""
    if os.path.isfile(fp):
        return _probe_duration_us(fp)
    d = int(copy_info(fp, root).get("dur_us") or 0)
    if d:
        return d
    s = stand_in(fp, root)
    return _probe_duration_us(s) if s else 0


# ── the channels ──────────────────────────────────────────────────────────
def _positions():
    from channel_manager import TITLE_POS
    return TITLE_POS


def build(store, only=None, fresh: bool = False) -> dict:
    """Every channel of *store* (channels_file.Store; *only*: these keys): its
    videos' lengths and its cards, in place, nothing written.  A video of
    the size it was measured at, or one that isn't here, keeps its length
    (*fresh*: measured again if it is here).  → {"measured", "kept",
    "unreadable": [the videos left out: no length can be found]}."""
    from channel_manager import file_words, normalize_file_text, normalize_meta
    try:
        with open(os.path.join(store.movies, "pytv.json"), encoding="utf-8") as f:
            site = json.load(f)
    except (OSError, ValueError):
        site = {}
    site = site if isinstance(site, dict) else {}
    pauses = bool(site.get("pause_cards", getattr(config, "PAUSE_CARDS", True)))
    tpls = cards.templates(site, _positions())
    site_names = normalize_file_text(site.get("file_text"))["names"]
    done, out = {}, {"measured": 0, "kept": 0, "unreadable": []}
    videos = store.data["videos"]

    def length(file: str) -> int:
        if file in done:
            return done[file]
        v, fp = videos.setdefault(file, {"us": 0, "size": None}), store.at(file)
        try:
            size = os.stat(fp).st_size
        except OSError:
            size = None
        if v["us"] and (size is None or size == v.get("size") and not fresh):
            out["kept"] += 1
        else:
            out["measured"] += 1
            us = video_duration_us(fp, store.movies)
            if us:                              # (unreadable just now: as it was)
                v.update(us=us, size=size)
        if not v["us"]:
            out["unreadable"].append(file)
        done[file] = v["us"]
        return v["us"]

    for key, st in store.items():
        if only is not None and key not in only or st.get("follow"):
            continue
        play = [e for e in st.get("play", []) if "file" in e and length(e["file"])]
        for e in play:
            e.pop("us", None)
        hold = cards.hold_name(st)
        if not play:
            st["play"] = []
            if hold:                            # no videos, on purpose: one long card
                tpl = tpls.get(hold) or tpls[cards.HOLD]
                fp = os.path.join(store.movies, cards.CARD_SOUND_DIR, tpl["sound"])
                song = video_duration_us(fp) if tpl["sound"] and tpl["loop"] and os.path.isfile(fp) else 0
                st["play"] = [{"card": tpl["name"], "us": cards.hold_us(song)}]
            continue
        rules = cards.channel_rules(st, pauses, tpls)
        if len(play) > 1 or getattr(config, "SINGLE_VID_PAUSE", False):
            names = {**site_names, **normalize_meta(st.get("meta"))["names"]}
            info = []
            for e in play:
                fp = store.at(e["file"])
                info.append({"dir": os.path.dirname(os.path.realpath(fp)), **file_words(fp, names)})
            mixed, n = [], len(play)
            for i, e in enumerate(play):
                mixed.append(e)
                name = cards.card_after(rules, i, n, info[i], info[(i + 1) % n])
                if name:
                    tpl = tpls.get(name) or tpls[cards.DEFAULT_TEMPLATE]
                    mixed.append({"card": tpl["name"], "us": int(round(tpl["sec"] * 1_000_000))})
            play = mixed
        st["play"] = play
    for f in out["unreadable"]:
        videos.pop(f, None)
    return out


def build_all_playlists(root: str | None = None, fresh: bool = False) -> dict:
    """Every channel of the movies folder *root* (config.MOVIES_PATH) worked
    out again and saved, if anything changed."""
    import channels_file
    root = os.path.abspath(root or config.MOVIES_PATH)
    if not os.path.isdir(root):
        sys.exit(f"Movies path not found: {root}")
    store = channels_file.load(root, write=False)
    out = build(store, fresh=fresh)
    if store.items() or os.path.exists(os.path.join(root, channels_file.FILE)):
        store.save()
    print(f"{len(store.items())} channels; lengths: {out['measured']} measured, {out['kept']} as they were"
          + "".join(f"\n  ⚠ can't be read, left out: {f}" for f in out["unreadable"]))
    return out


# ── CLI entry-point ────────────────────────────────────────────────────────
def _cli() -> None:
    ap = argparse.ArgumentParser(description="Work out every channel's lengths and cards again (movies/channels.json).")
    ap.add_argument("movies_path", nargs="?", default=None, help="the movies folder (config.MOVIES_PATH)")
    ap.add_argument("--fresh", action="store_true", help="measure every video again, even unchanged ones")
    args = ap.parse_args()
    root = os.path.abspath(args.movies_path or config.MOVIES_PATH)
    build_all_playlists(root, fresh=args.fresh)
    with open(os.path.join(root, ".pytv-changed"), "w") as f:      # running players reload
        f.write(f"{time.time()}\n")


if __name__ == "__main__":
    _cli()
