"""
cards.py – the cards between videos: templates, and which card when.

A *template* is a card's look, the same for the whole site (movies/pytv.json
"card_templates", made on the setup page's Cards tab): how long it shows,
fading in from black and out to it, a background colour, the channel's
card image, a sound (a file in movies/sounds) and blocks of words placed
like a channel's title.  The words can say what just played and what
comes next (CARD_WORDS); both players draw the same card.

Each channel picks its templates with *rules* (channels.json "cards"):

    {"every": "Classic",            between any two videos ("" = none)
     "folder": "Black",             when the next video is in another
                                    sub-folder (the end of a folder)
     "person": null,                when the person changes
     "phrase": null,                when the question (marker) changes
     "nth": 5, "nth_card": "Up next"}   after every 5th video

The first rule that applies wins (in that order: folder, person, phrase,
every nth, every); null = that rule is off.  A channel without "cards" has
what it always had: the "Classic" card ("Card only" with "up_next" off),
none when pause cards are off for the site.

playlist_builder.py puts a card (PAUSE_SENTINEL, as long as its template)
into the timeline wherever one is due and writes its template's name next
to it (channels.json "card").
"""
from __future__ import annotations

import json
import os
import re

import captions

CARD_SOUND_DIR = "sounds"                # movies/sounds: the cards' sounds
SOUND_RE = re.compile(r"\.(mp3|m4a|aac|ogg|oga|opus|wav|flac)$", re.IGNORECASE)
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_NAME_RE = re.compile(r"^[^\x00-\x1f]{1,40}$")
MAX_TEMPLATES = 40
MAX_TEXTS = 8

# the words a card can show; lines whose words are all missing are left out
CARD_WORDS = {
    "prev": "the video that just played (its file name)",
    "next": "the video coming up (its file name)",
    "prev_person": "who was in it (real name)", "prev_phrase": "its marker's phrase",
    "next_person": "who is next (real name)", "next_phrase": "the next marker's phrase",
    "prev_line": "its line under the title", "next_line": "the next video's line under the title",
    "n": "channel number", "name": "channel name",
    "clock": "the time now (HH:MM)", "countdown": "seconds until the next video",
}
LIVE_WORDS = ("clock", "countdown")      # filled in by the players, every second
_WORD_RE = re.compile(r"\{(" + "|".join(CARD_WORDS) + r")\}")

# the words' look (the same default as titles and captions: captions.py)
TEXT_DEFAULT = {"text": "", "font": None, "size": 5.0, "color": "#fbde15",
                "outline": 6.0, "outline_color": "#000000", "box": False,
                "box_color": "#000000", "box_alpha": 0.6, "pos": "c"}
TEMPLATE_DEFAULT = {"name": "Card", "sec": 3.0, "fade_in": 0.0, "fade_out": 0.0,
                    "bg": "#000000", "image": True, "fit": "contain",
                    "sound": "", "volume": 0.8, "loop": False, "texts": []}
_RANGES = {"sec": (0.5, 60.0), "fade_in": (0.0, 10.0), "fade_out": (0.0, 10.0), "volume": (0.0, 1.0)}
_TEXT_RANGES = {"size": (1.0, 30.0), "outline": (0.0, 25.0), "box_alpha": (0.0, 1.0)}

# ready-made templates (always there; changing one keeps your version)
BUILTIN = [
    {"name": "Classic", "sec": 3.0, "image": True,
     "texts": [{"text": "Just played:\n{prev}\n\nComing up next:\n{next}", "size": 4.2,
                "pos": "c", "box": True, "box_alpha": 0.67}]},
    {"name": "Card only", "sec": 3.0, "image": True, "texts": []},
    {"name": "Up next", "sec": 6.0, "fade_in": 0.5, "fade_out": 0.5, "image": True,
     "texts": [{"text": "Coming up", "size": 4.5, "pos": "t3"},
               {"text": "{next_person}", "size": 10.0, "pos": "c"},
               {"text": "{next_phrase}", "size": 5.0, "pos": "b3"},
               {"text": "{countdown}", "size": 3.5, "pos": "br", "outline": 0.0,
                "color": "#ffffff"}]},
    {"name": "Black", "sec": 1.0, "fade_in": 0.3, "fade_out": 0.3, "image": False, "texts": []},
    # for as long as a video of the schedule that isn't on this machine would
    # play ("next": that video), so the channel stays in step with the others
    {"name": "Missing video", "sec": 10.0, "image": True,
     "texts": [{"text": "Please stand by", "size": 9.0, "pos": "c"},
               {"text": "{next_person}\n{next_phrase}", "size": 4.5, "pos": "b3"}]},
    # a channel that has no videos on purpose (channels.json "hold"), all the time
    {"name": "Hold", "sec": 10.0, "image": True,
     "texts": [{"text": "{name}", "size": 9.0, "pos": "c"}]},
]
HOLDER = "Missing video"
HOLD = "Hold"
HOLD_SEC = 3600                          # about how long a hold channel's one card is


def hold_name(st: dict) -> str | None:
    """The template a channel without videos shows (channels.json "hold":
    true, or a template's name); None: it isn't one."""
    h = st.get("hold") if isinstance(st, dict) else None
    return h if isinstance(h, str) and h else HOLD if h is True else None


def hold_us(song_us: int) -> int:
    """How long that card is: whole rounds of its song, about an hour, so
    the song goes round without a jump where the card starts again."""
    if song_us <= 0:
        return HOLD_SEC * 1_000_000
    return song_us * max(1, -(-HOLD_SEC * 1_000_000 // song_us))


def sound_at(tpl: dict, t: float, length: float) -> float | None:
    """Where a card's sound is, *t* seconds into the card (None: over): the
    same rule as web/player.js cardSound."""
    if tpl.get("loop") and length > 0:
        return t % length
    return t if not length or t < length - 0.05 else None
BUILTIN_NAMES = [t["name"] for t in BUILTIN]
DEFAULT_TEMPLATE = "Classic"

RULES_DEFAULT = {"every": DEFAULT_TEMPLATE, "folder": None, "person": None,
                 "phrase": None, "nth": 0, "nth_card": None}


def _num(v, lo, hi, default):
    try:
        return round(min(hi, max(lo, float(v))), 3)
    except (TypeError, ValueError):
        return default


def normalize_text(t, positions) -> dict:
    t = t if isinstance(t, dict) else {}
    out = dict(TEXT_DEFAULT)
    if isinstance(t.get("text"), str):
        lines = t["text"].replace("\r", "").split("\n")[:8]
        out["text"] = "\n".join(x[:160] for x in lines)
    out["font"] = captions.font_key(t.get("font"))
    for k, (lo, hi) in _TEXT_RANGES.items():
        out[k] = _num(t.get(k, out[k]), lo, hi, out[k])
    for k in ("color", "outline_color", "box_color"):
        if isinstance(t.get(k), str) and _HEX.match(t[k]):
            out[k] = t[k].lower()
    out["box"] = bool(t.get("box", False))
    if t.get("pos") in positions:
        out["pos"] = t["pos"]
    return out


def normalize_template(t, positions) -> dict | None:
    """A card template with every key present and sane (None: no name)."""
    t = t if isinstance(t, dict) else {}
    name = " ".join(str(t.get("name", "")).split())[:40]
    if not name or not _NAME_RE.match(name):
        return None
    out = json.loads(json.dumps(TEMPLATE_DEFAULT))
    out["name"] = name
    for k, (lo, hi) in _RANGES.items():
        out[k] = _num(t.get(k, out[k]), lo, hi, out[k])
    out["fade_in"] = min(out["fade_in"], out["sec"] / 2)
    out["fade_out"] = min(out["fade_out"], out["sec"] / 2)
    if isinstance(t.get("bg"), str) and _HEX.match(t["bg"]):
        out["bg"] = t["bg"].lower()
    out["image"] = bool(t.get("image", True))
    if t.get("fit") in ("contain", "cover"):
        out["fit"] = t["fit"]
    snd = t.get("sound")
    out["sound"] = os.path.basename(snd) if isinstance(snd, str) and SOUND_RE.search(snd) else ""
    # a hold song: round and round for as long as the card shows
    out["loop"] = bool(t.get("loop", name in (HOLDER, HOLD)))
    texts = t.get("texts") if isinstance(t.get("texts"), list) else []
    out["texts"] = [normalize_text(x, positions) for x in texts[:MAX_TEXTS]]
    return out


def templates(site: dict, positions) -> dict:
    """name → template: the ready-made ones (or your versions of them),
    then yours, from movies/pytv.json "card_templates"."""
    out = {}
    for t in BUILTIN:
        out[t["name"]] = normalize_template(t, positions)
    mine = site.get("card_templates") if isinstance(site, dict) else None
    for t in (mine if isinstance(mine, list) else [])[:MAX_TEMPLATES]:
        n = normalize_template(t, positions)
        if n:
            out[n["name"]] = n
    return out


def normalize_rules(r, names=None) -> dict:
    """channels.json "cards" with every key present; templates not in
    *names* (when given) fall back to the default one."""
    r = r if isinstance(r, dict) else {}
    out = dict(RULES_DEFAULT)
    for k in ("every", "folder", "person", "phrase", "nth_card"):
        v = r.get(k, out[k])
        if v is None or (k == "nth_card" and v == ""):
            out[k] = None if k != "every" else ""
        elif isinstance(v, str):
            v = " ".join(v.split())[:40]
            out[k] = v if not v or names is None or v in names else DEFAULT_TEMPLATE
    try:
        out["nth"] = int(min(999, max(0, int(r.get("nth", 0)))))
    except (TypeError, ValueError):
        out["nth"] = 0
    if not out["nth"] or not out["nth_card"]:
        out["nth"], out["nth_card"] = 0, None
    return out


def channel_rules(st: dict, site_pauses: bool, names=None) -> dict:
    """A channel's rules: its own, or what it had before templates."""
    if isinstance(st, dict) and isinstance(st.get("cards"), dict):
        return normalize_rules(st["cards"], names)
    every = "" if not site_pauses else (
        "Card only" if isinstance(st, dict) and st.get("up_next") is False else DEFAULT_TEMPLATE)
    return dict(RULES_DEFAULT, every=every)


def card_after(rules: dict, i: int, n: int, a: dict, b: dict) -> str:
    """The template for the gap after video *i* of *n* (a → b, each
    {"dir", "who", "marker"}); "" = no card."""
    if rules["folder"] is not None and a["dir"] != b["dir"]:
        return rules["folder"]
    if rules["person"] is not None and a["who"].lower() != b["who"].lower():
        return rules["person"]
    if rules["phrase"] is not None and a["marker"] != b["marker"]:
        return rules["phrase"]
    if rules["nth"] and rules["nth_card"] and (i + 1) % rules["nth"] == 0:
        return rules["nth_card"]
    return rules["every"] or ""


def fill(text: str, vals: dict, keep_live: bool = True) -> str:
    """A text block's words with *vals* put in; lines whose words are all
    missing are left out.  With *keep_live*, {clock} and {countdown} stay
    for the players."""
    out = []
    for line in text.split("\n"):
        keys = [k for k in _WORD_RE.findall(line) if not (keep_live and k in LIVE_WORDS)]
        new = _WORD_RE.sub(lambda m: m.group(0) if keep_live and m.group(1) in LIVE_WORDS
                           else str(vals.get(m.group(1), "")), line)
        if keys and not any(vals.get(k) for k in keys):
            continue
        out.append(new.rstrip())
    while out and not out[-1].strip():
        out.pop()
    while out and not out[0].strip():
        out.pop(0)
    return "\n".join(out)


def alpha(t: float, tpl: dict) -> float:
    """How visible a card is *t* s into it (fading in from black, out to it)."""
    a = 1.0
    if tpl["fade_in"] > 0:
        a = min(a, t / tpl["fade_in"])
    if tpl["fade_out"] > 0:
        a = min(a, (tpl["sec"] - t) / tpl["fade_out"])
    return max(0.0, min(1.0, a))


def live(text: str, t_left: float, clock: str) -> str:
    """{countdown} and {clock}, as both players show them."""
    import math
    return (text.replace("{countdown}", str(max(0, math.ceil(t_left - 1e-6))))
            .replace("{clock}", clock))


def sounds(movies: str) -> list[str]:
    d = os.path.join(movies, CARD_SOUND_DIR)
    try:
        return sorted((n for n in os.listdir(d) if SOUND_RE.search(n) and not n.startswith(".")
                       and os.path.isfile(os.path.join(d, n))), key=str.lower)
    except OSError:
        return []
