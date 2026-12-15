"""
channel_manager.py  – µ-second timeline, pause-aware
"""

from __future__ import annotations

import bisect
import json
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import av  # PyAV – thin FFmpeg bindings
import config
from ordering import channel_videos

# ── timing ────────────────────────────────────────────────────────────────
TICK_HZ = 1_000_000                    # µ-seconds / second

# ── sentinels & constants ─────────────────────────────────────────────────
PAUSE_SENTINEL = "__PAUSE__"
PAUSE_BASE_US  = 3_000_000             # nominal 3-second card

# ── regex helpers ────────────────────────────────────────────────────────
_VIDEO_RE = re.compile(r"\.(?:mkv|mp4|mov|avi|webm|flv)$", re.IGNORECASE)
_CHAN_RE  = re.compile(r"^chan_(\d+)$", re.IGNORECASE)
# hidden channels: movies/hidden/<name>/ – reachable only by name (a direct
# link in the browser player), never by channel up/down
HIDDEN_DIR = "hidden"
HIDDEN_RE  = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
# per-channel settings: chan folder/channel.json
#   {"up_next": false}        no "Just played / Coming up next" on pause cards
#   {"card": "card.png"}      pause cards show this image (file in the folder)
#   {"captions": {"on": false}}               no .srt captions
#   {"captions": {"font": "X.ttf", "size": 5}} caption font (in movies/fonts)
#   {"badge": {"text": "CH {n} · Questions", "font": "X.ttf", "size": 6.6,
#              "color": "#00ff00", "box": true, "box_color": "#000000",
#              "box_alpha": 0.7, "pos": "tr", "always": false}}
#                                             the channel badge ({n}: number)
#                                              and height in % of the screen
SETTINGS_FILE = "channel.json"
# the channel badge: what both players show on a channel change (and,
# with "always", the whole time); these defaults are the classic green box
BADGE_DEFAULT = {"text": "CH {n}", "font": None, "size": 6.6,
                 "color": "#00ff00", "box": True, "box_color": "#000000",
                 "box_alpha": 0.7, "pos": "tr", "always": False}
BADGE_POS = ("tl", "tc", "tr", "c", "bl", "bc", "br")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def normalize_badge(b) -> dict:
    """A channel.json "badge" with every key present and sane."""
    b = b if isinstance(b, dict) else {}
    out = dict(BADGE_DEFAULT)
    if isinstance(b.get("text"), str):
        out["text"] = b["text"].replace("\n", " ")[:80]
    if isinstance(b.get("font"), str) and b["font"]:
        out["font"] = os.path.basename(b["font"])
    for k, lo, hi in (("size", 1.0, 30.0), ("box_alpha", 0.0, 1.0)):
        try:
            out[k] = round(min(hi, max(lo, float(b.get(k, out[k])))), 3)
        except (TypeError, ValueError):
            pass
    for k in ("color", "box_color"):
        if isinstance(b.get(k), str) and _HEX.match(b[k]):
            out[k] = b[k].lower()
    for k in ("box", "always"):
        if k in b:
            out[k] = bool(b[k])
    if b.get("pos") in BADGE_POS:
        out["pos"] = b["pos"]
    return out


def badge_text(badge: dict, label: str) -> str:
    """The badge's words for a channel labelled *label* ("01", or a hidden
    channel's name)."""
    return badge["text"].replace("{n}", label)


GLOBAL_SETTINGS = "pytv.json"           # movies/pytv.json: site-wide settings
CHANGED_STAMP = ".pytv-changed"        # touched by configure.py after saving
CARD_RE       = re.compile(r"\.(png|jpe?g|webp)$", re.IGNORECASE)


# ── duration probe ───────────────────────────────────────────────────────
def _probe_duration_us(fp: str) -> int:
    try:
        with av.open(fp) as c:
            s = next((s for s in c.streams if s.type == "video"), c.streams[0])
            dur = (
                s.duration * s.time_base
                if s.duration
                else c.duration / av.time_base if c.duration else 0.0
            )
            return max(0, int(dur * 1_000_000))
    except Exception:
        return 0


# ── dataclass ────────────────────────────────────────────────────────────
@dataclass
class Channel:
    files:        List[str] = field(default_factory=list)
    durations_us: List[int] = field(default_factory=list)
    start_us:     List[int] = field(default_factory=list)   # cumulative
    total_us:     int      = 0

    # per-channel settings (channel.json)
    up_next:      bool          = True
    card:         Optional[str] = None      # image shown on pause cards
    captions:     bool          = True      # show .srt captions if found
    caption_font: Optional[str] = None      # font file (movies/fonts/…)
    caption_size: float         = 4.5       # % of the screen height
    badge:        dict          = field(default_factory=lambda: dict(BADGE_DEFAULT))
    badge_font:   Optional[str] = None      # badge font file (movies/fonts/…)

    dir:          Optional[str] = None      # the channel folder

    # convenience – refreshed by offset()
    path:         Optional[str] = None
    duration_us:  int          = 0
    duration:     float        = 0.0


# ── manager ──────────────────────────────────────────────────────────────
class ChannelManager:
    """
    Discovers chan_<n> folders and maps wall-clock → (file, intra-offset).
    Handles the PAUSE_SENTINEL as a synthetic clip.
    """

    # ---------------------------------------------------------------- init
    def __init__(self, root_dir: str | None = None) -> None:
        self.root_dir = os.path.abspath(root_dir or config.MOVIES_PATH)
        self.channels: Dict[int, Channel] = {}
        self.hidden:   Dict[str, Channel] = {}     # folder name → channel
        self._discover()
        # site-wide settings: movies/pytv.json (written by configure.py)
        try:
            with open(os.path.join(self.root_dir, GLOBAL_SETTINGS),
                      encoding="utf-8") as f:
                self.settings = json.load(f)
        except (OSError, ValueError):
            self.settings = {}
        if not isinstance(self.settings, dict):
            self.settings = {}

        self.min_ch = min(self.channels) if self.channels else None
        self.max_ch = max(self.channels) if self.channels else None

    @property
    def captions_default(self) -> bool:
        """Do players start with captions shown?"""
        return bool(self.settings.get("captions_default",
                                      getattr(config, "CAPTIONS_DEFAULT", True)))

    # ----------------------------------------------------------- discovery
    def _discover(self) -> None:
        if not os.path.isdir(self.root_dir):
            return
        for ent in os.scandir(self.root_dir):
            m = _CHAN_RE.match(ent.name) if ent.is_dir() else None
            if m:
                ch_num = int(m.group(1))
                chan   = self._load_channel(ent.path)
                if chan.files:
                    self.channels[ch_num] = chan
        hidden_root = os.path.join(self.root_dir, HIDDEN_DIR)
        if os.path.isdir(hidden_root):
            for ent in sorted(os.scandir(hidden_root), key=lambda e: e.name):
                if ent.is_dir() and HIDDEN_RE.match(ent.name):
                    chan = self._load_channel(ent.path)
                    if chan.files:
                        self.hidden[ent.name] = chan

    def find_hidden(self, name: str) -> tuple[str, Channel] | None:
        """Hidden channel by name, ignoring case."""
        for k, chan in self.hidden.items():
            if k.lower() == name.lower():
                return k, chan
        return None

    # ----------------------------------------------------------- load one
    def _load_channel(self, dir_path: str) -> Channel:
        chan = self._load_playlist(dir_path)
        chan.dir = dir_path
        try:
            with open(os.path.join(dir_path, SETTINGS_FILE), encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        chan.up_next = bool(st.get("up_next", True))
        card = st.get("card")
        if isinstance(card, str) and CARD_RE.search(card):
            fp = os.path.join(dir_path, os.path.basename(card))
            if os.path.isfile(fp):
                chan.card = fp
        cap = st.get("captions") if isinstance(st.get("captions"), dict) else {}
        chan.captions = bool(cap.get("on", True))
        try:
            chan.caption_size = min(20.0, max(1.0, float(cap.get("size", 4.5))))
        except (TypeError, ValueError):
            pass
        font = cap.get("font")
        if isinstance(font, str) and font:
            fp = os.path.join(self.root_dir, "fonts", os.path.basename(font))
            if os.path.isfile(fp):
                chan.caption_font = fp
        chan.badge = normalize_badge(st.get("badge"))
        if chan.badge["font"]:
            fp = os.path.join(self.root_dir, "fonts", chan.badge["font"])
            chan.badge_font = fp if os.path.isfile(fp) else None
        return chan

    def _load_playlist(self, dir_path: str) -> Channel:
        cache_fp = os.path.join(dir_path, "playlist.json")

        # 1. cached JSON
        if os.path.isfile(cache_fp):
            try:
                with open(cache_fp, "r", encoding="utf-8") as f:
                    data = json.load(f)
                files = [
                    (PAUSE_SENTINEL if fn == PAUSE_SENTINEL
                     else os.path.join(dir_path, fn))
                    for fn in data["files"]
                ]
                return Channel(
                    files        = files,
                    durations_us = data["durations_us"],
                    start_us     = data["start_us"],
                    total_us     = data["total_us"],
                )
            except Exception:
                pass  # fall through to probe

        # 2. probe directory
        files, durs = [], []
        for rel in channel_videos(dir_path):
            fp = os.path.join(dir_path, rel)
            dur = _probe_duration_us(fp)
            if dur:
                files.append(fp)
                durs.append(dur)

        if not files:
            return Channel()

        start_us = [0]
        for d in durs[:-1]:
            start_us.append(start_us[-1] + d)
        total_us = start_us[-1] + durs[-1]

        # write cache for next run
        try:
            with open(cache_fp, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "files":        [os.path.relpath(p, dir_path) for p in files],
                        "durations_us": durs,
                        "start_us":     start_us,
                        "total_us":     total_us,
                    },
                    f, indent=2,
                )
        except Exception:
            pass

        return Channel(files, durs, start_us, total_us)

    # ---------------------------------------------------------------- locate
    def locate(self, ch: int, now: float, ref: float) -> tuple[int, int]:
        """
        THE scheduling rule – pure, no side effects.

        Returns (index into chan.files, µs offset inside that entry) for
        wall-clock *now* (epoch seconds) and reference *ref*.  The browser
        player (web/player.js, ``locate``) implements exactly this, and
        utilities/test_schedule_conformance.py checks they agree.
        Returns (-1, 0) for an unknown/empty channel.
        """
        chan = self.channels.get(ch)
        if not chan or not chan.total_us:
            return -1, 0
        rel_us = int((now - ref) * TICK_HZ) % chan.total_us
        idx    = max(0, bisect.bisect_right(chan.start_us, rel_us) - 1)
        return idx, rel_us - chan.start_us[idx]

    # ---------------------------------------------------------------- offset
    def offset(self, ch: int, now: float, ref: float) -> float:
        """
        Return **seconds** offset inside the current clip (or pause card).

        Side-effects: updates chan.path, chan.duration_us, chan.duration.
        """
        idx, off_us = self.locate(ch, now, ref)
        if idx < 0:
            return 0.0
        chan     = self.channels[ch]
        rel_us   = chan.start_us[idx] + off_us
        sel_file = chan.files[idx]

        # ── normal movie ────────────────────────────────────────────────
        if sel_file != PAUSE_SENTINEL:
            chan.path        = sel_file
            chan.duration_us = chan.durations_us[idx]
            chan.duration    = chan.duration_us / 1_000_000
            return (rel_us - chan.start_us[idx]) / 1_000_000

        # ── synthetic pause clip ───────────────────────────────────────
        pad_us = (TICK_HZ - (rel_us % TICK_HZ)) % TICK_HZ   # 0-999 999 µs
        chan.path        = PAUSE_SENTINEL
        chan.duration_us = PAUSE_BASE_US + pad_us
        chan.duration    = chan.duration_us / 1_000_000
        return (rel_us - chan.start_us[idx]) / 1_000_000

    # ------------------------------------------------------------- navigation
    def next(self, cur: int) -> int:
        keys = sorted(self.channels)
        if cur not in keys:
            return keys[0] if keys else cur
        return keys[(keys.index(cur) + 1) % len(keys)]

    def prev(self, cur: int) -> int:
        keys = sorted(self.channels)
        if cur not in keys:
            return keys[-1] if keys else cur
        return keys[(keys.index(cur) - 1) % len(keys)]
