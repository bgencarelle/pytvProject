"""
channel_manager.py  – µ-second timeline, pause-aware
"""

from __future__ import annotations

import bisect
import dataclasses
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import captions
import cards
import config
from ordering import channel_videos, local_file

# ── timing ────────────────────────────────────────────────────────────────
TICK_HZ = 1_000_000                    # µ-seconds / second

# ── sentinels & constants ─────────────────────────────────────────────────
PAUSE_SENTINEL = "__PAUSE__"

# ── regex helpers ────────────────────────────────────────────────────────
_CHAN_RE  = re.compile(r"^chan_(\d+)$", re.IGNORECASE)
# hidden channels: movies/hidden/<name>/ – reachable only by name (a direct
# link in the browser player), never by channel up/down
HIDDEN_DIR = "hidden"
HIDDEN_RE  = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
# per-channel settings: chan folder/channel.json
#   {"up_next": false}        older: the "Card only" card between videos ("cards" wins)
#   {"card": "card.png"}      pause cards show this image (file in the folder)
#   {"captions": {"on": false}}               no .srt captions
#   {"captions": {"font": "X.ttf", "size": 5}} caption font (in movies/fonts)
#   {"badge": {"text": "CH {n} · Questions", "font": "X.ttf", "size": 6.6,
#              "color": "#00ff00", "box": true, "box_color": "#000000",
#              "box_alpha": 0.7, "pos": "tr", "always": false}}
#                                             the channel badge ({n}: number,
#                                             {name}: the channel's name)
#                                              and height in % of the screen
#   (badge "show": false – no badge, e.g. when the title says it all)
#   {"title": {"on": true, "text": "{name}", "pos": "b3l", "size": 8, ...}}
#                                             a title shown when someone
#                                             tunes in (see TITLE_DEFAULT)
#   {"name": "Questions"}     the channel's name ({name} in its badge)
#   {"meta": {"names": {"haru": "Haru Tanaka"}, "markers": {"1": "…"},
#             "videos": {"01_haru_H264_Marker 1.mov": "{person}\nown words"}}}
#                             its metadata block: names and phrases (over
#                             the site's), each video's own line under the
#                             title (see normalize_meta)
#   {"transition": {...}}     its own change-over (see TRANSITION_DEFAULT);
#                             without it, the site's (movies/pytv.json)
#   {"shift": 21600}          runs this many seconds ahead of the clock
#                             (negative: behind) – a copy of a channel
#                             6 hours ahead of it, say (see normalize_shift)
#   {"cards": {"every": "Classic", "folder": "Black", ...}}
#                             which card between videos (cards.py)
#   {"follow": "1", "shift": 21600}
#                             plays channel 1's videos with its looks, always
#                             as they are now ("~name": a hidden channel),
#                             with its own time shift (and name, if set);
#                             the folder holds no videos
SETTINGS_FILE = "channel.json"
# the channel badge: what both players show on a channel change (and,
# with "always", the whole time); these defaults are the classic green box
BADGE_DEFAULT = {"text": "CH {n}", "font": None, "size": 6.6,
                 "color": "#00ff00", "box": True, "box_color": "#000000",
                 "box_alpha": 0.7, "pos": "tr", "always": False, "show": True}
BADGE_POS = ("tl", "tc", "tr", "c", "bl", "bc", "br")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def normalize_badge(b) -> dict:
    """A channel.json "badge" with every key present and sane."""
    b = b if isinstance(b, dict) else {}
    out = dict(BADGE_DEFAULT)
    if isinstance(b.get("text"), str):
        out["text"] = b["text"].replace("\n", " ")[:80]
    if captions.font_key(b.get("font")):
        out["font"] = captions.font_key(b["font"])
    for k, lo, hi in (("size", 1.0, 30.0), ("box_alpha", 0.0, 1.0)):
        try:
            out[k] = round(min(hi, max(lo, float(b.get(k, out[k])))), 3)
        except (TypeError, ValueError):
            pass
    for k in ("color", "box_color"):
        if isinstance(b.get(k), str) and _HEX.match(b[k]):
            out[k] = b[k].lower()
    for k in ("box", "always", "show"):
        if k in b:
            out[k] = bool(b[k])
    if b.get("pos") in BADGE_POS:
        out["pos"] = b["pos"]
    return out


# ── the channel's title: shown for a few seconds when someone tunes in ─────
# Instead of the badge, or as well.  Placed on a grid: the edges and middle,
# or the rule-of-thirds lines and points.  Sizes in % of the screen height,
# the outline in % of the letters' height.
TITLE_DEFAULT = {"on": False, "text": "{name}", "font": None, "size": 8.0,
                 "color": captions.WORDS_COLOR, "outline": captions.WORDS_OUTLINE,
                 "outline_color": "#000000",
                 "box": False, "box_color": "#000000", "box_alpha": 0.5,
                 "pos": "b3l", "sec": 4.0,
                 # a line under it, from each video's file name (FILE_TEXT_HELP);
                 # "" = none.  It shows with the title, and with "under_each"
                 # also for the first seconds of every video
                 "under": "", "under_size": 5.0, "under_each": True}
# place → (x, y) of its anchor as parts of the screen, and which point of
# the title sits there (0 left/top, 0.5 middle, 1 right/bottom); the text
# lines up the same way.  Edges keep a 5 % margin.
TITLE_POS = {
    "tl": (0.05, 0.06, 0.0, 0.0), "tc": (0.5, 0.06, 0.5, 0.0), "tr": (0.95, 0.06, 1.0, 0.0),
    "ml": (0.05, 0.5, 0.0, 0.5), "c": (0.5, 0.5, 0.5, 0.5), "mr": (0.95, 0.5, 1.0, 0.5),
    "bl": (0.05, 0.94, 0.0, 1.0), "bc": (0.5, 0.94, 0.5, 1.0), "br": (0.95, 0.94, 1.0, 1.0),
    # rule of thirds: on its lines ...
    "t3l": (0.05, 1 / 3, 0.0, 0.5), "t3": (0.5, 1 / 3, 0.5, 0.5), "t3r": (0.95, 1 / 3, 1.0, 0.5),
    "b3l": (0.05, 2 / 3, 0.0, 0.5), "b3": (0.5, 2 / 3, 0.5, 0.5), "b3r": (0.95, 2 / 3, 1.0, 0.5),
    # ... and on its four points
    "p1": (1 / 3, 1 / 3, 0.5, 0.5), "p2": (2 / 3, 1 / 3, 0.5, 0.5),
    "p3": (1 / 3, 2 / 3, 0.5, 0.5), "p4": (2 / 3, 2 / 3, 0.5, 0.5),
}
TITLE_FADE = 0.4                    # s, in and out


def normalize_title(t) -> dict:
    """A channel.json "title" with every key present and sane."""
    t = t if isinstance(t, dict) else {}
    out = dict(TITLE_DEFAULT)
    if isinstance(t.get("text"), str):
        lines = t["text"].replace("\r", "").split("\n")[:3]
        out["text"] = "\n".join(x[:80] for x in lines)
    if isinstance(t.get("under"), str):
        lines = t["under"].replace("\r", "").split("\n")[:3]
        out["under"] = "\n".join(x[:120] for x in lines).strip()
    if captions.font_key(t.get("font")):
        out["font"] = captions.font_key(t["font"])
    for k, lo, hi in (("size", 1.0, 30.0), ("outline", 0.0, 25.0), ("box_alpha", 0.0, 1.0),
                      ("sec", 1.0, 30.0), ("under_size", 1.0, 30.0)):
        try:
            out[k] = round(min(hi, max(lo, float(t.get(k, out[k])))), 3)
        except (TypeError, ValueError):
            pass
    for k in ("color", "outline_color", "box_color"):
        if isinstance(t.get(k), str) and _HEX.match(t[k]):
            out[k] = t[k].lower()
    for k in ("on", "box", "under_each"):
        if k in t:
            out[k] = bool(t[k])
    if t.get("pos") in TITLE_POS:
        out["pos"] = t["pos"]
    return out


# ── words from a video's file name: who it is and which marker ──────────
# "01_haru_H264_Marker 1.mov": the name is "haru" (the first word that is not
# a number or a codec – or any word the names table knows), the marker 1
# (from "Marker 1", or else the folder's "Marker 01").  movies/pytv.json
# "file_text" turns them into words: {"names": {"haru": "Haru Tanaka"},
# "markers": {"1": "What does home mean to you?"}}; a title's "under" line
# puts them on screen.
FILE_TEXT_HELP = ("{person} = the real name, {phrase} = the marker's phrase, "
                  "{marker} = its number, {who} = the name as in the file")
_MARKER_RE = re.compile(r"marker[\s_-]*0*(\d+)", re.IGNORECASE)
_CODEC_RE = re.compile(r"^(?:[hx]\.?26[45]|hevc|avc|av1|vp[89]|prores\w*|dnx\w*|mpeg\d?|"
                       r"\d{3,4}p|\d+k|final|edit|v\d+)$", re.IGNORECASE)


def file_words(fp: str, names: dict | None = None, real: str | None = None) -> dict:
    """{"who": "haru", "marker": "1"} for a video (either may be "").
    *real*: its real path, when the caller has it already."""
    real = real or os.path.realpath(fp)
    stem = os.path.splitext(os.path.basename(real))[0]
    m = _MARKER_RE.search(stem) or _MARKER_RE.search(os.path.basename(os.path.dirname(real)))
    rest = _MARKER_RE.sub(" ", stem)
    words = [w for w in re.split(r"[_\s]+", rest) if w and not w.isdigit() and not _CODEC_RE.match(w)]
    who = next((w for w in words if names and w.lower() in names), words[0] if words else "")
    return {"who": who, "marker": m.group(1) if m else ""}


def normalize_file_text(d) -> dict:
    """movies/pytv.json "file_text": names by lower-case file word, phrases by number."""
    d = d if isinstance(d, dict) else {}
    out: dict = {"names": {}, "markers": {}}
    for part, ok in (("names", lambda k: bool(re.match(r"^[^\s_]{1,60}$", k))),
                     ("markers", lambda k: k.isdigit() and len(k) <= 5)):
        src = d.get(part) if isinstance(d.get(part), dict) else {}
        for k, v in list(src.items())[:5000]:
            k = str(k).strip()
            k = k.lower() if part == "names" else k.lstrip("0") or "0"
            if ok(k) and isinstance(v, str) and v.strip():
                out[part][k] = " ".join(v.split())[:200]
    return out


def video_key(fp: str) -> str:
    """A video's name in a channel's metadata: its own file name (the
    original's, not a link's), the same wherever its folder is linked from."""
    return os.path.basename(os.path.realpath(fp))


# a channel's time shift: up to 30 days ahead or behind, whole seconds
SHIFT_MAX = 30 * 86400


def normalize_shift(v) -> int:
    """channel.json "shift" → whole seconds in ±SHIFT_MAX (0: none)."""
    try:
        v = round(float(v))
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(-SHIFT_MAX, min(SHIFT_MAX, v))


def normalize_meta(d) -> dict:
    """A channel's metadata block (channel.json "meta"): its own names and
    phrases (over the site's), and each video's own line ("" = from the
    file name), by video_key."""
    d = d if isinstance(d, dict) else {}
    out = normalize_file_text(d)
    vids = d.get("videos") if isinstance(d.get("videos"), dict) else {}
    out["videos"] = {}
    for k, v in list(vids.items())[:20000]:
        k = os.path.basename(str(k))
        if k and len(k) <= 255 and isinstance(v, str) and v.strip():
            out["videos"][k] = "\n".join(" ".join(x.split())[:200]
                                         for x in v.replace("\r", "").split("\n")[:3]).strip()
    return out


def meta_table(site: dict, meta: dict) -> dict:
    """The names and phrases a channel uses: its own, then the site's."""
    return {"names": {**site.get("names", {}), **meta.get("names", {})},
            "markers": {**site.get("markers", {}), **meta.get("markers", {})}}


def under_text(template: str, fp: str, table: dict, videos: dict | None = None) -> str:
    """A title's "under" line for video *fp* – the video's own line if the
    channel's metadata has one, else *template*; {person} etc. work in
    both.  Lines whose words are all missing are left out (no phrase for a
    marker: no phrase line)."""
    if fp == PAUSE_SENTINEL:
        return ""
    template = (videos or {}).get(video_key(fp)) or template
    if not template:
        return ""
    w = file_words(fp, table["names"])
    vals = {"who": w["who"], "marker": w["marker"],
            "person": table["names"].get(w["who"].lower(), w["who"]),
            "phrase": table["markers"].get(w["marker"], "")}
    out = []
    for line in template.split("\n"):
        keys = re.findall(r"\{(who|marker|person|phrase)\}", line)
        text = re.sub(r"\{(who|marker|person|phrase)\}", lambda m: vals[m.group(1)], line).strip()
        if text and not (keys and not any(vals[k] for k in keys)):
            out.append(text)
    return "\n".join(out)


# ── the guide channel: what is on, and what is coming up (browser player) ──
# movies/pytv.json "guide": a channel of its own that shows, for every
# public channel (and the hidden ones this viewer has opened), bars for
# the videos coming up, each with words from its file name ("text", the
# same {person}/{phrase} words as a title's line under it).
GUIDE_DEFAULT = {"on": False,
                 "number": 0,          # its channel number; 0 = after the last
                 "name": "Guide",      # its name (the badge's {name}, the header)
                 "span": 0,            # minutes it shows; 0 = fit the videos' length
                 "text": "{person}\n{phrase}",
                 # its look
                 "title": "",          # words at the top; "" = its name
                 "font": None,         # a file in movies/fonts; None = Century Schoolbook
                 "size": 100,          # its words' size, % of the usual
                 "spotlight": True,    # a "now on" panel in the room the rows leave
                 "bg": "#0b1630", "fg": "#e8eefc", "accent": "#ffd34d",
                 "bar": "#1d3a78", "now_bar": "#2f5fc4", "bar_text": "#e8eefc"}
# movies/pytv.json "today": a second guide channel, for the whole day –
# midnight to midnight, an hour a row, a column per channel, every video
# that starts in the hour (the first guide is for what is coming up soon).
# The same settings; "span" and "spotlight" don't apply to it.
TODAY_DEFAULT = {**GUIDE_DEFAULT, "name": "Today"}
GUIDE_SPANS = (0, 5, 10, 15, 30, 60, 120, 240)
GUIDE_COLOURS = ("bg", "fg", "accent", "bar", "now_bar", "bar_text")


def normalize_guide(g, default: dict = GUIDE_DEFAULT) -> dict:
    g = g if isinstance(g, dict) else {}
    out = dict(default)
    out["on"] = bool(g.get("on", False))
    try:
        out["number"] = min(999, max(0, int(g.get("number", 0))))
    except (TypeError, ValueError):
        pass
    if isinstance(g.get("name"), str) and g["name"].strip():
        out["name"] = " ".join(g["name"].split())[:40]
    try:
        span = int(g.get("span", 0))
        out["span"] = min(GUIDE_SPANS, key=lambda x: abs(x - span))
    except (TypeError, ValueError):
        pass
    if isinstance(g.get("text"), str):
        lines = g["text"].replace("\r", "").split("\n")[:2]
        out["text"] = "\n".join(x[:120] for x in lines).strip()
    if isinstance(g.get("title"), str):
        out["title"] = " ".join(g["title"].split())[:80]
    if captions.font_key(g.get("font")):
        out["font"] = captions.font_key(g["font"])
    try:
        out["size"] = int(min(200, max(50, float(g.get("size", 100)))))
    except (TypeError, ValueError):
        pass
    out["spotlight"] = bool(g.get("spotlight", True))
    for k in GUIDE_COLOURS:
        if isinstance(g.get(k), str) and _HEX.match(g[k]):
            out[k] = g[k].lower()
    return out


def listing_text(template: str, fp: str, table: dict, videos: dict | None = None) -> str:
    """A video's words in the guide: its own line (the channel's metadata),
    else its line from *template*, else its file name made readable
    ("01_haru_H264_Marker 1" → "01 haru H264 Marker 1")."""
    if fp == PAUSE_SENTINEL:
        return ""
    text = under_text(template, fp, table, videos)
    if text:
        return text
    stem = os.path.splitext(os.path.basename(os.path.realpath(fp)))[0]
    return " ".join(re.split(r"[_\s]+", stem)).strip()[:120]


# ── captions' look, for every channel (movies/pytv.json "caption_style") ──
def normalize_max_quality(q) -> str:
    """ "source", or the height of a copy (utilities/web_copies.py rungs)."""
    q = str(q or "source").strip().lower().rstrip("p")
    return q if q.isdigit() and 100 <= int(q) <= 4320 else "source"


# the words' default look: Century Schoolbook (captions.words_font), yellow,
# a black outline of 6 % – captions, titles and cards alike
CAPTION_STYLE_DEFAULT = {"color": captions.WORDS_COLOR, "outline_color": "#000000",
                         "outline": captions.WORDS_OUTLINE}


def normalize_caption_style(c) -> dict:
    c = c if isinstance(c, dict) else {}
    out = dict(CAPTION_STYLE_DEFAULT)
    for k in ("color", "outline_color"):
        if isinstance(c.get(k), str) and _HEX.match(c[k]):
            out[k] = c[k].lower()
    try:
        out["outline"] = round(min(25.0, max(0.0, float(c.get("outline", out["outline"])))), 2)
    except (TypeError, ValueError):
        pass
    return out


# ── the start screen, browser player (movies/pytv.json "start") ──────────
# What a viewer sees before the first tap, when the browser needs one (an
# iPhone; any browser that refuses to play by itself): big words, a hint
# under them, on a background of one colour or a top-to-bottom gradient.
START_DEFAULT = {"title": "PyTV",
                 "hint": "tap, click or press any key to start",
                 "font": None,         # None = Century Schoolbook
                 "size": 100,          # the words' size, % of the usual
                 "bg": "#000000",
                 "bg2": "",            # the gradient's bottom colour; "" = none
                 "fg": "#00ff00", "hint_color": "#88ff88"}


def normalize_start(s) -> dict:
    s = s if isinstance(s, dict) else {}
    out = dict(START_DEFAULT)
    if isinstance(s.get("title"), str):
        out["title"] = "\n".join(" ".join(x.split()) for x in s["title"].replace("\r", "").split("\n")[:3]).strip()[:120]
    if isinstance(s.get("hint"), str):
        out["hint"] = " ".join(s["hint"].split())[:120]
    if captions.font_key(s.get("font")):
        out["font"] = captions.font_key(s["font"])
    try:
        out["size"] = int(min(200, max(50, float(s.get("size", 100)))))
    except (TypeError, ValueError):
        pass
    for k in ("bg", "fg", "hint_color"):
        if isinstance(s.get(k), str) and _HEX.match(s[k]):
            out[k] = s[k].lower()
    if isinstance(s.get("bg2"), str) and _HEX.match(s["bg2"]):
        out["bg2"] = s["bg2"].lower()
    return out


def badge_text(badge: dict, label: str, name: str | None = None) -> str:
    """The badge's (or title's) words for a channel labelled *label* ("01",
    or a hidden channel's name); {name} is the channel's own name, else the
    label."""
    return badge["text"].replace("{n}", label).replace("{name}", name or label)


# ── the change-over between channels (browser player) ────────────────────
# Drawn live in the browser (web/static.js), so nothing has to load while
# the next channel does.  The defaults are config.py's STATIC_* look; the
# setup page changes it for the site (movies/pytv.json "transition") or
# per channel (channel.json, used when tuning *to* that channel).  Sizes
# in px are for a 1080-line screen and scale with it.  The local player
# plays movies/static_video.mp4, rendered by utilities/make_static.py from
# the same site look (not the per-channel ones).
TRANSITION_TYPES = ("static", "fade", "cut")   # snow+hiss · black, fade in · black
TV_STANDARDS = ("", "pal", "ntsc")      # "": the plain old-TV raster (240 lines, 30 fps)
LEGACY_GAIN = 85.0 / 127.5            # config.py STATIC_BRIGHTNESS_GAIN → a look's gain


def _cfg(name: str, default):
    return getattr(config, name, default)


TRANSITION_DEFAULT = {
    "type": "static" if _cfg("TRANSITION_TYPE", "static") != "fade" else "fade",
    "sec": float(_cfg("STATIC_BURST_SEC", 0.75)),          # how long at least
    "block": int(max(1, _cfg("STATIC_BLOCK_SIZE", 1))),    # grain size, px
    "blur": int(_cfg("STATIC_BLUR_TAPS", 3)) | 1,          # vertical smear, rows
    "scanlines": round(1 - float(_cfg("STATIC_SCANLINE_INTENSITY", 0.95)), 3),
    "jitter": int(_cfg("STATIC_PER_LINE_JITTER", _cfg("STATIC_PERLINE_JITTER", 0))),
    "tear": float(_cfg("STATIC_TEAR_BAND_PCT", 0.1)),      # band, part of height
    "tear_shift": int(_cfg("STATIC_TEAR_MAX_SHIFT", 50)),  # px
    "flicker": [float(x) for x in _cfg("STATIC_FLICKER_RANGE", (0.99, 1.1))],
    # config.py's gain was tuned on the old rendered video, whose blur
    # wrapped round (mean ~85 instead of ~127.5): scaled the same way here as
    # in make_static.py, so a fresh look isn't a third white
    "gain": round(float(_cfg("STATIC_BRIGHTNESS_GAIN", 1.0)) * LEGACY_GAIN, 3),
    "persist": float(_cfg("STATIC_PERSISTENCE", 0.0)),
    "vignette": float(_cfg("STATIC_VIGNETTE_STRENGTH", 0.0)),
    "tint": "#ffffff",                                     # colour of the snow
    "standard": str(_cfg("STATIC_STANDARD", "")).lower(),  # "" | pal | ntsc: lines, fps, hum
    "chroma": float(_cfg("STATIC_CHROMA", 0.0)),           # colour speckle 0–1
    "hum": float(_cfg("STATIC_HUM", 0.0)),                 # mains hum volume 0–1
    "hiss": 0.35,                                          # volume 0–1
    "tone": float(_cfg("STATIC_CUTOFF_HZ", 2000.0)),       # hiss low-pass, Hz
    "audio_fade": float(_cfg("STATIC_AUDIO_CROSSFADE", 0.5)),
    "fade_in": 0.5,                                        # "fade": seconds
}
_T_RANGES = {"sec": (0.0, 5.0), "block": (1, 32), "blur": (1, 15), "scanlines": (0.0, 1.0),
             "jitter": (0, 100), "tear": (0.0, 0.5), "tear_shift": (0, 400),
             "gain": (0.1, 4.0), "persist": (0.0, 0.95), "vignette": (0.0, 1.0),
             "hiss": (0.0, 1.0), "tone": (100.0, 16000.0), "audio_fade": (0.0, 2.0),
             "fade_in": (0.0, 5.0), "chroma": (0.0, 1.0), "hum": (0.0, 1.0)}


_ASPECT_RE = re.compile(r"^\s*(\d{1,3}(?:\.\d{1,3})?)\s*[:/x]\s*(\d{1,3}(?:\.\d{1,3})?)\s*$")


def normalize_screen(s) -> dict:
    """The browser player's screen shape: {"aspect": "4:3" | "auto", "fit":
    "contain" | "cover"} (config.py SCREEN_ASPECT / SCREEN_FIT by default)."""
    s = s if isinstance(s, dict) else {}
    out = {"aspect": str(getattr(config, "SCREEN_ASPECT", "auto")),
           "fit": str(getattr(config, "SCREEN_FIT", "contain"))}
    for src in (dict(out), s):
        a = src.get("aspect")
        if a == "auto":
            out["aspect"] = "auto"
        elif isinstance(a, str) and (m := _ASPECT_RE.match(a)):
            w, h = float(m.group(1)), float(m.group(2))
            if w > 0 and h > 0 and 0.25 <= w / h <= 4:
                out["aspect"] = f"{m.group(1)}:{m.group(2)}"
            elif src is not s:
                out["aspect"] = "auto"
        elif src is not s:
            out["aspect"] = "auto"
        if src.get("fit") in ("contain", "cover"):
            out["fit"] = src["fit"]
        elif src is not s:
            out["fit"] = "contain"
    return out


def normalize_transition(t) -> dict:
    """A "transition" setting with every key present and sane."""
    t = t if isinstance(t, dict) else {}
    out = json.loads(json.dumps(TRANSITION_DEFAULT))
    if t.get("type") in TRANSITION_TYPES:
        out["type"] = t["type"]
    if out["standard"] not in TV_STANDARDS:
        out["standard"] = ""
    if isinstance(t.get("standard"), str) and t["standard"].lower() in TV_STANDARDS:
        out["standard"] = t["standard"].lower()
    for k, (lo, hi) in _T_RANGES.items():
        try:
            v = min(hi, max(lo, float(t.get(k, out[k]))))
        except (TypeError, ValueError):
            continue
        out[k] = int(round(v)) if isinstance(TRANSITION_DEFAULT[k], int) else round(v, 3)
    out["blur"] |= 1                                   # odd: centred
    try:
        lo, hi = sorted(min(3.0, max(0.0, float(x))) for x in t.get("flicker", out["flicker"])[:2])
        out["flicker"] = [round(lo, 3), round(hi, 3)]
    except (TypeError, ValueError):
        pass
    if isinstance(t.get("tint"), str) and _HEX.match(t["tint"]):
        out["tint"] = t["tint"].lower()
    return out


# ── the local player's static video, and the look it was made with ─────────
# The keys of a change-over look that utilities/make_static.py renders into
# static_video.mp4 (the rest – type, sec, the fades – only time it).
STATIC_LOOK_KEYS = ("block", "blur", "scanlines", "jitter", "tear", "tear_shift", "flicker",
                    "gain", "persist", "vignette", "tint", "standard", "chroma",
                    "hum", "hiss", "tone")


def static_look_hash(look: dict) -> str:
    """A short hash of what of *look* (normalize_transition) is drawn into
    the static video."""
    import hashlib
    look = normalize_transition(look)
    key = json.dumps({k: look.get(k) for k in STATIC_LOOK_KEYS}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def static_video_problem(video: str, look: dict) -> str | None:
    """Why *video* (static_video.mp4) may not show *look* (the site's
    change-over now), from the sidecar make_static.py writes beside it
    (static_video.json) – or None.  Only says so; changes nothing."""
    side = os.path.splitext(video)[0] + ".json"
    name = os.path.basename(video)
    if not os.path.isfile(video):
        return None                                   # no static video: nothing to compare
    try:
        with open(side, encoding="utf-8") as f:
            s = json.load(f)
        if not isinstance(s, dict):
            raise ValueError
    except (OSError, ValueError):
        return (f"{name} has no {os.path.basename(side)} – it may not show the site's channel-change "
                "look; python3 utilities/make_static.py renders it (and the sidecar)")
    if s.get("video_bytes") != os.path.getsize(video):
        return f"{name} was replaced since {os.path.basename(side)} was written – run utilities/make_static.py"
    if s.get("source_hash") != static_look_hash(look):
        how = "config.py's look (--look config)" if s.get("look_source") == "config" else "an older site look"
        return (f"{name} was made with {how}, not the site's channel-change look now – "
                "python3 utilities/make_static.py renders it again")
    return None


def normalize_number(v) -> int | None:
    """A channel number, 0–999, or None."""
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 999 and not isinstance(v, bool) else None


# ── web page channels (browser player only) ─────────────────────────────────
# movies/pytv.json "pages": [{"number", "name", "url"}] – a web page shown as
# a channel by the browser player (an iframe), live: no videos, no timeline.
# The local player (offline, no browser) leaves them out.
PAGES_MAX = 20


_URL_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_OTHER_SCHEME = re.compile(r"^[a-z][a-z0-9+-]*:(?!\d)", re.IGNORECASE)   # javascript:, mailto: …


def page_url(url) -> str:
    """An address as typed: a bare domain ("gencarelle.fun/ascii",
    "localhost:8080") gets https:// in front; anything else as it is."""
    url = str(url or "").strip()[:2000]
    if url and not _URL_SCHEME.match(url) and not _OTHER_SCHEME.match(url):
        url = "https://" + url.lstrip("/")
    return url


def page_link(name: str, host: str) -> str:
    """A hidden page's link name, made from its name (or host)."""
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", name or "").strip("-_") or re.sub(r"[^A-Za-z0-9_-]+", "-", host).strip("-_")
    return (s or "page")[:40]


def normalize_pages(v) -> list[dict]:
    """The site's page channels, each {"number": 1–999, "name", "url":
    http(s) only (a bare domain: https://), "hidden": only by its link,
    "link": the name in it (?ch=<link>)}; broken ones and repeated
    numbers left out, a repeated link made unique."""
    import urllib.parse
    out, seen, links = [], set(), set()
    for p in (v if isinstance(v, list) else [])[:PAGES_MAX]:
        if not isinstance(p, dict):
            continue
        url = page_url(p.get("url"))
        try:
            u = urllib.parse.urlsplit(url)
            n = int(p.get("number"))
        except (TypeError, ValueError):
            continue
        if u.scheme not in ("http", "https") or not u.hostname or not 1 <= n <= 999 or n in seen:
            continue
        seen.add(n)
        name = (str(p.get("name") or "").strip() or u.hostname)[:40]
        page = {"number": n, "name": name, "url": url}
        if p.get("hidden"):
            link = str(p.get("link") or "").strip()
            link = link if HIDDEN_RE.match(link) else page_link(name, u.hostname)
            base, i = link, 2
            while link.lower() in links:
                link = f"{base[:36]}-{i}"
                i += 1
            links.add(link.lower())
            page.update(hidden=True, link=link)
        out.append(page)
    return out


GLOBAL_SETTINGS = "pytv.json"           # movies/pytv.json: site-wide settings
CHANGED_STAMP = ".pytv-changed"        # touched by configure.py after saving
LOADED_STAMP  = ".pytv-loaded"         # web_player.py: "I have that Save" (for configure.py)
CARD_RE       = re.compile(r"\.(png|jpe?g|webp)$", re.IGNORECASE)


def _read_settings(dir_path: str) -> dict:
    """A channel folder's channel.json ({} if none)."""
    try:
        with open(os.path.join(dir_path, SETTINGS_FILE), encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _real_near(files: list, i: int, step: int) -> int:
    """The video before (step -1) or after (+1) entry *i*, round the loop."""
    n = len(files)
    for k in range(1, n + 1):
        j = (i + step * k) % n
        if files[j] != PAUSE_SENTINEL:
            return j
    return i


# ── a channel's timeline, in 8 characters ───────────────────────────────
def timeline_id(chan) -> str:
    """What decides where a channel is at any moment – its entries' names
    (Unicode NFC), lengths and cards, and its time shift – as a short hash.
    Two machines (a local player, the web server) whose ids match play the
    channel at the same place at the same time (with the same clock and
    reference time); channel_bundle.py checks an import with it."""
    import hashlib
    import unicodedata
    key = (id(chan.files), len(chan.files), chan.total_us, getattr(chan, "shift_us", 0))
    got = getattr(chan, "_tl", None)
    if got and got[0] == key:                 # the overlay asks every frame
        return got[1]
    names = [f if f == PAUSE_SENTINEL else unicodedata.normalize("NFC", os.path.basename(f))
             for f in chan.files]
    blob = json.dumps([int(chan.total_us), int(getattr(chan, "shift_us", 0) or 0),
                       [int(d) for d in chan.durations_us], names,
                       list(getattr(chan, "cards", None) or [])], separators=(",", ":"))
    tl = hashlib.sha1(blob.encode()).hexdigest()[:8]
    chan._tl = (key, tl)
    return tl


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
    title:        dict          = field(default_factory=lambda: dict(TITLE_DEFAULT))
    title_font:   Optional[str] = None      # title font file (movies/fonts/…)
    name:         Optional[str] = None      # its own name ({name} in the badge)
    under:        List[str]     = field(default_factory=list)  # per file: its title's line under
    listing:      List[str]     = field(default_factory=list)  # per file: its words in the guide
    day_listing:  List[str]     = field(default_factory=list)  # … in the day's guide ("today")
    meta:         dict          = field(default_factory=dict)  # its metadata block (normalize_meta)
    transition:   Optional[dict] = None     # its own change-over, else the site's
    shift_us:     int           = 0         # runs this far ahead of the clock (µs)
    cards:        List[str]     = field(default_factory=list)  # per entry: its card's template ("" video)
    card_texts:   List[Optional[list]] = field(default_factory=list)  # per card: its words, filled in
    follow:       Optional[str] = None      # plays this channel's ("1", "~name")
    number:       Optional[int] = None      # a hidden channel's number (channel.json "number")

    dir:          Optional[str] = None      # the channel folder
    # its files by their URL name (web_player.py builds it on first use;
    # a reload makes new channels, so it is never stale)
    media:        Optional[dict] = None

    # convenience – refreshed by offset()
    path:         Optional[str] = None
    play:         Optional[tuple] = None    # (time round the loop, entry): changes at each entry
    duration_us:  int          = 0
    duration:     float        = 0.0


def _abs_us(chan, now: float, ref: float) -> int:
    """µs since the reference, the channel's shift added – locate()'s
    one sum (round the loop: % its length)."""
    return int((now - ref) * TICK_HZ) + chan.shift_us


def _read_json(fp: str):
    try:
        with open(fp, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _channel_of(dir_path: str, data) -> Channel | None:
    """The Channel a playlist.json's contents describe (None: not one)."""
    try:
        files = [PAUSE_SENTINEL if fn == PAUSE_SENTINEL else os.path.join(dir_path, fn)
                 for fn in data["files"]]
        cs = data.get("cards")
        return Channel(files=files, durations_us=data["durations_us"], start_us=data["start_us"],
                       total_us=data["total_us"],
                       cards=([str(c or "") for c in cs]
                              if isinstance(cs, list) and len(cs) == len(files) else []))
    except Exception:
        return None


# ── manager ──────────────────────────────────────────────────────────────
class ChannelManager:
    """
    Discovers chan_<n> folders and maps wall-clock → (file, intra-offset).
    Handles the PAUSE_SENTINEL as a synthetic clip.
    """

    # ---------------------------------------------------------------- init
    def __init__(self, root_dir: str | None = None, write: bool = True) -> None:
        """*write*: a channel folder without playlist.json gets one built
        and written (as playlist_builder.py does); False: worked out the
        same way but nothing written (for tools that only read)."""
        self.root_dir = os.path.abspath(root_dir or config.MOVIES_PATH)
        self.write = write
        self.channels: Dict[int, Channel] = {}
        self.hidden:   Dict[str, Channel] = {}     # folder name → channel
        # site-wide settings: movies/pytv.json (written by configure.py)
        try:
            with open(os.path.join(self.root_dir, GLOBAL_SETTINGS),
                      encoding="utf-8") as f:
                self.settings = json.load(f)
        except (OSError, ValueError):
            self.settings = {}
        if not isinstance(self.settings, dict):
            self.settings = {}
        self.file_text = normalize_file_text(self.settings.get("file_text"))
        self.guide = normalize_guide(self.settings.get("guide"))
        self.today = normalize_guide(self.settings.get("today"), TODAY_DEFAULT)
        self.pages = normalize_pages(self.settings.get("pages"))   # browser player only
        # the cards between videos: their looks, for the whole site
        self.card_templates = cards.templates(self.settings, TITLE_POS)
        self._gone: dict = {}               # missing(): path → (look again at, it is)
        self.pause_cards = bool(self.settings.get("pause_cards", getattr(config, "PAUSE_CARDS", True)))
        # words with no font of their own: Century Schoolbook, if it is there
        self.words_font = captions.words_font(self.root_dir)
        self._discover()

        self.min_ch = min(self.channels) if self.channels else None
        self.max_ch = max(self.channels) if self.channels else None

    @property
    def screen(self) -> dict:
        """The browser player's screen shape (movies/pytv.json "screen")."""
        return normalize_screen(self.settings.get("screen"))

    @property
    def transition(self) -> dict:
        """The site's change-over between channels (movies/pytv.json)."""
        return normalize_transition(self.settings.get("transition"))

    @property
    def caption_style(self) -> dict:
        """Captions' colour and outline, the same on every channel."""
        return normalize_caption_style(self.settings.get("caption_style"))

    @property
    def start_screen(self) -> dict:
        """The browser player's start screen (movies/pytv.json "start")."""
        return normalize_start(self.settings.get("start"))

    @property
    def max_quality(self) -> str:
        """The best picture the browser player sends (movies/pytv.json):
        "source" (the originals, if still there) or a copy's height, e.g. "720"."""
        return normalize_max_quality(self.settings.get("max_quality"))

    @property
    def captions_default(self) -> bool:
        """Do players start with captions shown?"""
        return bool(self.settings.get("captions_default",
                                      getattr(config, "CAPTIONS_DEFAULT", True)))

    # ----------------------------------------------------------- discovery
    def _discover(self) -> None:
        if not os.path.isdir(self.root_dir):
            return
        follows: list = []                      # (key, folder, settings) to resolve
        for ent in os.scandir(self.root_dir):
            m = _CHAN_RE.match(ent.name) if ent.is_dir() else None
            if m:
                ch_num = int(m.group(1))
                st = _read_settings(ent.path)
                if st.get("follow"):
                    follows.append((ch_num, ent.path, st))
                    continue
                chan   = self._load_channel(ent.path, st)
                if chan.files:
                    self.channels[ch_num] = chan
        hidden_root = os.path.join(self.root_dir, HIDDEN_DIR)
        if os.path.isdir(hidden_root):
            for ent in sorted(os.scandir(hidden_root), key=lambda e: e.name):
                if ent.is_dir() and HIDDEN_RE.match(ent.name):
                    st = _read_settings(ent.path)
                    if st.get("follow"):
                        follows.append(("~" + ent.name, ent.path, st))
                        continue
                    chan = self._load_channel(ent.path, st)
                    if chan.files:
                        self.hidden[ent.name] = chan
        self._resolve_follows(follows)
        if os.path.isdir(hidden_root):              # hidden channels' numbers (followers too)
            for name, chan in self.hidden.items():
                chan.number = normalize_number(_read_settings(os.path.join(hidden_root, name)).get("number"))
        for ch, chan in self.channels.items():
            self._card_words(chan, f"{ch:02d}")
        for name, chan in self.hidden.items():
            self._card_words(chan, name)

    def _source(self, key) -> Channel | None:
        if isinstance(key, int):
            return self.channels.get(key)
        key = str(key)
        if key.startswith("~"):
            found = self.find_hidden(key[1:])
            return found[1] if found else None
        return self.channels.get(int(key)) if key.isdigit() else None

    def _resolve_follows(self, follows: list) -> None:
        """Channels that follow another: its timeline and looks, their own
        time shift (and name).  A follower of a follower follows its source;
        a loop, or a source that is gone, leaves the channel out."""
        pending = {k: (d, st) for k, d, st in follows}
        for _ in range(len(pending) + 1):       # sources first, however deep
            done = []
            for k, (d, st) in pending.items():
                src = self._source(str(st["follow"]))
                if src is None:
                    continue
                chan = dataclasses.replace(src, follow=str(st["follow"]),
                                           shift_us=normalize_shift(st.get("shift")) * TICK_HZ)
                if isinstance(st.get("name"), str) and st["name"].strip():
                    chan.name = st["name"].strip()[:40]
                if isinstance(k, int):
                    self.channels[k] = chan
                else:
                    self.hidden[k[1:]] = chan
                done.append(k)
            for k in done:
                del pending[k]
            if not done:
                break

    def _card_words(self, chan: Channel, label: str) -> None:
        """Each card's words, from the videos either side of it (the
        players fill in {clock} and {countdown} as it shows)."""
        files, n = chan.files, len(chan.files)
        if len(chan.cards) != n:
            chan.cards = [""] * n
        table = meta_table(self.file_text, chan.meta)
        words: dict = {}

        def of(j: int) -> dict:
            if j not in words:
                fp = files[j]
                w = file_words(fp, table["names"])
                words[j] = {"file": os.path.basename(os.path.realpath(fp)),
                            "person": table["names"].get(w["who"].lower(), w["who"]),
                            "phrase": table["markers"].get(w["marker"], ""),
                            "line": chan.under[j] if j < len(chan.under) else ""}
            return words[j]

        chan.card_texts = [None] * n
        for i, fp in enumerate(files):
            if fp != PAUSE_SENTINEL:
                continue
            tpl = self.card_templates.get(chan.cards[i]) or self.card_templates[cards.DEFAULT_TEMPLATE]
            chan.cards[i] = tpl["name"]
            p, q = _real_near(files, i, -1), _real_near(files, i, +1)
            a, b = of(p), of(q)
            vals = {"prev": a["file"], "next": b["file"], "prev_person": a["person"],
                    "prev_phrase": a["phrase"], "next_person": b["person"],
                    "next_phrase": b["phrase"], "prev_line": a["line"], "next_line": b["line"],
                    "n": label, "name": chan.name or label}
            chan.card_texts[i] = [cards.fill(t["text"], vals) for t in tpl["texts"]]

    def missing(self, fp: str) -> bool:
        """Neither *fp* nor a copy of it is on this machine (looked at again after 5 s)."""
        t, got = self._gone.get(fp, (0.0, False))
        now = time.monotonic()
        if now >= t:
            got = fp != PAUSE_SENTINEL and local_file(fp, "source", self.root_dir)[1] == "missing"
            self._gone[fp] = (now + 5, got)
        return got

    def font_files(self) -> dict:
        """What /fonts/ hands out: name → file, both fonts, their italics,
        and the two by their settings' names (the page's own style sheet)."""
        out = {}
        for key in captions.FONT_KEYS.values():
            fp = captions.font_file(self.root_dir, key)
            if fp:
                for x in (fp, *captions.font_faces(fp).values()):
                    out[os.path.basename(x)] = x
                out[key] = fp
        return out

    def holder(self, chan: Channel, i: int) -> tuple[dict, list]:
        """The card in place of video *i* of *chan*, which isn't here: its
        template, and its words filled in ("next": that video)."""
        tpl = self.card_templates.get(cards.HOLDER) or self.card_templates[cards.DEFAULT_TEMPLATE]
        table = meta_table(self.file_text, chan.meta)
        w = file_words(chan.files[i], table["names"])
        me = {"": os.path.basename(os.path.realpath(chan.files[i])),
              "_person": table["names"].get(w["who"].lower(), w["who"]),
              "_phrase": table["markers"].get(w["marker"], ""),
              "_line": chan.under[i] if i < len(chan.under) else ""}
        vals = {**{side + k: v for side in ("prev", "next") for k, v in me.items()},
                "n": str(chan.number or ""), "name": chan.name or ""}
        return tpl, [cards.fill(t["text"], vals) for t in tpl["texts"]]

    def find_hidden(self, name: str) -> tuple[str, Channel] | None:
        """Hidden channel by name, ignoring case."""
        for k, chan in self.hidden.items():
            if k.lower() == name.lower():
                return k, chan
        return None

    # ----------------------------------------------------------- load one
    def _load_channel(self, dir_path: str, st: dict | None = None) -> Channel:
        chan = self._load_playlist(dir_path)
        chan.dir = dir_path
        st = _read_settings(dir_path) if st is None else st
        chan.up_next = bool(st.get("up_next", True))
        if len(chan.cards) != len(chan.files):     # a playlist from before templates
            every = cards.channel_rules(st, True)["every"] or cards.DEFAULT_TEMPLATE
            chan.cards = [every if fp == PAUSE_SENTINEL else "" for fp in chan.files]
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
        chan.caption_font = captions.font_file(self.root_dir, cap.get("font"))
        chan.badge = normalize_badge(st.get("badge"))
        if chan.badge["font"]:                      # (none: the TV's own)
            chan.badge_font = captions.font_file(self.root_dir, chan.badge["font"])
        chan.title = normalize_title(st.get("title"))
        chan.title_font = captions.font_file(self.root_dir, chan.title["font"])
        if isinstance(st.get("name"), str) and st["name"].strip():
            chan.name = st["name"].strip()[:40]
        if isinstance(st.get("transition"), dict):
            chan.transition = normalize_transition(st["transition"])
        chan.shift_us = normalize_shift(st.get("shift")) * TICK_HZ
        chan.meta = normalize_meta(st.get("meta"))
        table = meta_table(getattr(self, "file_text", None) or {}, chan.meta)
        chan.under = [under_text(chan.title["under"], fp, table, chan.meta["videos"])
                      for fp in chan.files]
        guide = getattr(self, "guide", None) or GUIDE_DEFAULT
        if guide["on"]:
            chan.listing = [listing_text(guide["text"], fp, table, chan.meta["videos"])
                            for fp in chan.files]
        today = getattr(self, "today", None) or TODAY_DEFAULT
        if today["on"]:
            chan.day_listing = (chan.listing if guide["on"] and today["text"] == guide["text"] else
                                [listing_text(today["text"], fp, table, chan.meta["videos"])
                                 for fp in chan.files])
        return chan

    def _load_playlist(self, dir_path: str) -> Channel:
        cache_fp = os.path.join(dir_path, "playlist.json")

        # 1. cached JSON
        chan = _channel_of(dir_path, _read_json(cache_fp))
        if chan is not None:
            return chan

        # 2. none yet (or broken): built by the playlist builder itself – the
        # same rules (pause cards, their templates, lengths) as every other
        # machine's build, never a simpler local version of them
        if not channel_videos(dir_path):           # an empty channel folder
            return Channel()
        from playlist_builder import build_channel_playlist, channel_playlist
        if not self.write:                         # worked out, not written
            return _channel_of(dir_path, channel_playlist(dir_path, self.root_dir)) or Channel()
        build_channel_playlist(dir_path, self.root_dir)
        return _channel_of(dir_path, _read_json(cache_fp)) or Channel()

    # ---------------------------------------------------------------- locate
    def locate(self, ch: int, now: float, ref: float) -> tuple[int, int]:
        """
        THE scheduling rule – pure, no side effects.

        Returns (index into chan.files, µs offset inside that entry) for
        wall-clock *now* (epoch seconds) and reference *ref*, plus the
        channel's own time shift (whole µs, so both players add it exactly
        the same way: a channel 6 h ahead plays now what its source plays
        6 h from now).  The browser
        player (web/guide_model.js ``locate``, used by web/player.js) implements exactly this, and
        utilities/test_schedule_conformance.py checks they agree.
        Returns (-1, 0) for an unknown/empty channel.
        """
        chan = self.channels.get(ch)
        if not chan or not chan.total_us:
            return -1, 0
        rel_us = _abs_us(chan, now, ref) % chan.total_us
        idx    = max(0, bisect.bisect_right(chan.start_us, rel_us) - 1)
        return idx, rel_us - chan.start_us[idx]

    # ---------------------------------------------------------------- offset
    def offset(self, ch: int, now: float, ref: float) -> float:
        """
        Return **seconds** offset inside the current clip (or pause card).

        Side-effects: updates chan.path, chan.duration_us, chan.duration,
        chan.play.
        """
        idx, off_us = self.locate(ch, now, ref)
        if idx < 0:
            return 0.0
        chan = self.channels[ch]
        # this play of the entry: which time round the loop, and which entry
        chan.play        = (_abs_us(chan, now, ref) // chan.total_us, idx)
        # a video or a card: its length is the playlist's (a card's is its
        # template's), the one the schedule uses
        chan.path        = chan.files[idx]
        chan.duration_us = chan.durations_us[idx]
        chan.duration    = chan.duration_us / 1_000_000
        return off_us / 1_000_000

    # ------------------------------------------------------------- navigation
    def guide_numbers(self) -> dict:
        """{number: "guide" | "today"} – the guide channels there are."""
        out = {}
        gn, tn = guide_number(self), today_number(self)
        if gn is not None:
            out[gn] = "guide"
        if tn is not None:
            out[tn] = "today"
        return out

    def hidden_numbers(self) -> dict:
        """{number: name} – the hidden channels' numbers (browser player:
        where a viewer who has opened one finds it), at numbers no channel
        or guide has; two at one number: the first by name keeps it."""
        taken = set(self.channels) | set(self.guide_numbers())
        out: dict = {}
        for name, chan in sorted(self.hidden.items(), key=lambda x: x[0].lower()):
            if chan.number is not None and chan.number not in taken and chan.number not in out:
                out[chan.number] = name
        return out

    def page_slots(self) -> dict:
        """{number: page} – every web page channel (browser player only),
        hidden ones too, at numbers no channel, guide or hidden channel has."""
        taken = set(self.channels) | set(self.guide_numbers()) | set(self.hidden_numbers())
        return {p["number"]: p for p in self.pages if p["number"] not in taken}

    def page_numbers(self) -> dict:
        """{number: page} – the public web page channels."""
        return {n: p for n, p in self.page_slots().items() if not p.get("hidden")}

    def find_hidden_page(self, name: str) -> dict | None:
        """A hidden web page channel by its link name, ignoring case (a
        hidden channel of that name comes first: find_hidden)."""
        for p in self.pages:
            if p.get("hidden") and p["link"].lower() == name.lower():
                return p
        return None

    def all_numbers(self) -> list:
        """Every channel number to tune to: the channels and the guides."""
        return sorted(set(self.channels) | set(self.guide_numbers()))

    def next(self, cur: int, guides: bool = False) -> int:
        keys = self.all_numbers() if guides else sorted(self.channels)
        if cur not in keys:
            return keys[0] if keys else cur
        return keys[(keys.index(cur) + 1) % len(keys)]

    def prev(self, cur: int, guides: bool = False) -> int:
        keys = self.all_numbers() if guides else sorted(self.channels)
        if cur not in keys:
            return keys[-1] if keys else cur
        return keys[(keys.index(cur) - 1) % len(keys)]


# ── the guide channels' numbers (both players) ─────────────────────────
def guide_number(ch_mgr: "ChannelManager") -> int | None:
    """The guide channel's number (None: no guide): the one set on the setup
    page, or after the last channel when that is 0 or a channel has it."""
    g = ch_mgr.guide
    if not g["on"]:
        return None
    if g["number"] and g["number"] not in ch_mgr.channels:
        return g["number"]
    return max(ch_mgr.channels, default=0) + 1


def today_number(ch_mgr: "ChannelManager") -> int | None:
    """The day's guide's number (None: none), as guide_number; after the
    guide too, when that has the number or comes last."""
    g = getattr(ch_mgr, "today", None)
    if not g or not g["on"]:
        return None
    taken = set(ch_mgr.channels)
    gn = guide_number(ch_mgr)
    if gn is not None:
        taken.add(gn)
    if g["number"] and g["number"] not in taken:
        return g["number"]
    return max(taken, default=0) + 1


# ── noticing updated code (web_player.py, configure.py restart on a Save) ──
def code_files(extra: tuple = ()) -> dict:
    """mtime of the program's own .py files (and *extra*), by path."""
    here = os.path.dirname(os.path.abspath(__file__))
    out = {}
    for n in os.listdir(here):
        fp = os.path.join(here, n)
        if n.endswith(".py") or fp in extra:
            try:
                out[fp] = os.stat(fp).st_mtime_ns
            except OSError:
                pass
    return out


def code_changed(start: dict, extra: tuple = ()) -> bool:
    """Has code this process runs (its loaded modules, *extra*) changed since
    *start* (code_files() then)?  Other programs' files don't count."""
    mine = {os.path.abspath(f) for m in list(sys.modules.values())
            if (f := getattr(m, "__file__", None))} | set(extra)
    now = code_files(extra)
    return any(fp in mine and now.get(fp) != t for fp, t in start.items())
