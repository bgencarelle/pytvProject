#!/usr/bin/env python3
"""
web_player.py – serve the browser player (web/) and everything it needs.

The browser player follows the same rules as the local player:
  • the schedule (playlists, µs start times, REFERENCE_START_TIME) comes
    from *this* Python process via /api/schedule – one source of truth;
  • /api/time lets each browser measure its clock offset to this server;
  • positions are computed by a line-for-line port of
    ChannelManager.locate() and enforced per displayed frame.

Routes
  /player                 the player page (also / when run standalone)
  /web/<file>             player assets
  /api/schedule           JSON schedule
  /api/time               {"t": server epoch seconds}  (?sync: + chrony status)
  /api/events             Server-Sent Events: remote-control actions
                          (?device=<name>: also the ones sent to that screen)
  /api/on?id=&ch=         a player says which channel it is on now (/api/status)
  /api/status             who is watching what, for the setup page's tab –
                          only for a browser signed in there; anyone else: 404
  /api/schedule?notice    the message on all screens now (notice.py), for
                          local players elsewhere (config.NOTICE_URL)
  /action?cmd=…           remote control (see below)
  /media/<ch>/<name>      clip files, with HTTP Range (needed for seeking)
  /hls/<ch>/<name>?q=     the same copy as an HLS playlist (iPhones; hls.py)
  /api/log?s=&l=          a ?debug player's log lines → client-debug.log
  /fonts/<file>           fonts of badges, titles, captions and cards
  /sounds/<file>          the cards' sounds (movies/sounds)

Standalone (no local display / GStreamer needed – e.g. a VPS or the web version):
    python3 web_player.py [--port 8080] [--host ADDR] [--movies DIR] [--remote]
--remote enables /action?cmd=… to control every connected browser (kiosk
use).  Leave it off for public sites.  There, a remote key (config.py
WEB_REMOTE_KEY, or the setup page) lets /action steer one named screen –
a browser opened with ?remote=<name> – and no other:
    /action?cmd=next&to=kitchen&key=<key>
Commands: next (up), prev (down), ch&n=<number or hidden name>, badge,
toggle (info), captions, offset&ms=<±ms>.

When the local player runs (main.py) these routes are also served by
web_remote.py on the same port.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import email.utils
import gzip
import hashlib
import hmac
import http.cookies
import http.server
import json
import math
import mimetypes
import os
import queue
import socketserver
import threading
import time
import urllib.parse

import captions
import kiosks
import hls
import cards
import notice
import traffic
import chrony_status
import config
from channel_manager import (timeline_id, guide_number, today_number, CHANGED_STAMP, LOADED_STAMP, PAUSE_SENTINEL, TICK_HZ, HIDDEN_RE as HIDDEN_NAME,
                             TITLE_FADE, TITLE_POS, TITLE_DEFAULT, GUIDE_COLOURS,
                             ChannelManager, code_changed, code_files)
from ordering import copy_path, playable

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("video/x-matroska", ".mkv")
mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("font/ttf", ".ttf")
mimetypes.add_type("font/otf", ".otf")
for _ext, _type in ((".m4a", "audio/mp4"), (".aac", "audio/aac"), (".ogg", "audio/ogg"), (".oga", "audio/ogg"),
                    (".opus", "audio/ogg"), (".mp3", "audio/mpeg"), (".wav", "audio/wav"), (".flac", "audio/flac")):
    mimetypes.add_type(_type, _ext)


# ── schedule export ───────────────────────────────────────────────────────
HIDDEN_ASK_MAX = 100  # hidden channels one viewer may have opened


def hidden_keys(ch_mgr: ChannelManager, asked: str) -> list[tuple[str, str, str]]:
    """[(schedule key, name, "chan" | "page")] of the hidden channels and
    hidden web pages *asked* names (a,b,c – the ones this viewer has
    opened: only by its link, the first time): a numbered one at its
    number, one without (or whose number is taken) at -1, -2 …"""
    nums = {name: n for n, name in ch_mgr.hidden_numbers().items()}
    slots = {id(p): n for n, p in ch_mgr.page_slots().items()}
    out, seen, neg = [], set(), 0
    for want in [x.strip() for x in str(asked or "").split(",") if x.strip()][:HIDDEN_ASK_MAX]:
        found = ch_mgr.find_hidden(want)
        if found:
            name, kind, n = found[0], "chan", nums.get(found[0])
        else:
            page = ch_mgr.find_hidden_page(want)
            if not page:
                continue
            name, kind, n = page["link"], "page", slots.get(id(page))
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        if n is None:
            neg -= 1
            n = neg
        out.append((str(n), name, kind))
    return out


def _hidden_page_json(ch_mgr: ChannelManager, link: str) -> dict:
    return _page_json(ch_mgr, ch_mgr.find_hidden_page(link))


def _hidden_json(chan_json: dict, name: str, key: str) -> dict:
    return dict(chan_json, hidden=True, label=name, number=int(key) if int(key) >= 0 else None)


# ── lighter copies for the browser (utilities/web_copies.py) ───────────────
_WEB = {"key": None, "map": {}, "rungs": []}
_WEB_LOCK = threading.Lock()


def web_copies(root: str) -> dict:
    """{"map": {original real path: {rung: copy path}}, "rungs": [{name,
    kbps}]} from movies/.web/index.json – copies whose original changed
    since are left out; those of a deleted original stay (they are all
    there is).  Re-read when the index changes."""
    fp = os.path.join(root, ".web", "index.json")
    try:
        st = os.stat(fp)
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    with _WEB_LOCK:
        if key == _WEB["key"]:
            return _WEB
        mp, kb, hi = {}, {}, {}
        orig = {"kbps": 0, "height": 0}
        if key:
            try:
                with open(fp, encoding="utf-8") as f:
                    index = json.load(f)
            except (OSError, ValueError):
                index = {}
            # the change-over's own video: never a channel's (the browser draws
            # its snow live) – and noise, the costliest thing to compress: a
            # copy of it would set every size's kbps (the line a step up needs)
            snow = os.path.realpath(os.path.join(root, "static_video.mp4"))
            for real, ent in (index.items() if isinstance(index, dict) else []):
                if not isinstance(ent, dict) or os.path.realpath(real) == snow:
                    continue
                try:
                    s = os.stat(real)
                    if ent.get("src") != {"size": s.st_size, "mtime_ns": s.st_mtime_ns}:
                        continue                   # original changed: stale
                    o = ent.get("orig") or {}      # "source": only originals still there
                    orig["kbps"] = max(orig["kbps"], int(o.get("kbps") or 0))
                    orig["height"] = max(orig["height"], int(o.get("height") or 0))
                except FileNotFoundError:
                    pass                           # deleted: its copies play
                except (OSError, AttributeError, TypeError, ValueError):
                    continue
                for rung, e in (ent.get("rungs") or {}).items():
                    cp = copy_path(root, e.get("file"))
                    if cp and os.path.isfile(cp):
                        mp.setdefault(real, {})[rung] = cp
                        kb[rung] = max(kb.get(rung, 0), int(e.get("kbps") or 0))
                        hi[rung] = max(hi.get(rung, 0), int(e.get("height") or 0))
        rungs = [{"name": r, "kbps": kb[r], "height": hi[r]}
                 for r in sorted(kb, key=lambda r: -int(r))]
        if rungs and orig["kbps"]:        # the originals, top of the list
            rungs.insert(0, {"name": "source", **orig})
        _WEB.update(key=key, map=mp, rungs=rungs)
        return _WEB


def offered(rungs: list, cap: str) -> list:
    """The picture versions players may pick: none better than *cap*
    ("source": all; else a copy's height) – at least the lightest copy."""
    if cap == "source":
        return rungs
    copies_ = [r for r in rungs if r["name"].isdigit()]
    ok = [r for r in copies_ if int(r["name"]) <= int(cap)]
    return ok or copies_[-1:]


def capped(have: dict, q: str, cap: str) -> str | None:
    """The copy to send for one clip when the best picture is *cap*: the
    one asked for (q) if it is no better, else the best of the clip's own
    copies up to that; its lightest copy if all are better; None (the
    original) if it has none."""
    limit = min(int(cap), int(q)) if q.isdigit() else int(cap)
    sizes = sorted((int(r) for r in have if str(r).isdigit()), reverse=True)
    fit = [r for r in sizes if r <= limit]
    pick = fit[0] if fit else (sizes[-1] if sizes else None)
    return have.get(str(pick)) if pick is not None else None


# ── testers: browsers signed in to the setup page (configure.py) ──────────
# While configure.py runs it keeps its sign-in in .setup-run; its cookie
# reaches the player too (same site), and such a browser may try out the
# picture versions (q in the player).  Viewers get no controls.
SETUP_RUN = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".setup-run")
# a ?debug player's own log (what it did, what it showed), sent here so the
# players on other devices can be read: anyone's ?debug, so kept small
CLIENT_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "client-debug.log")
CLIENT_LOG_MAX = 20 << 20           # bytes: no more written past this
_CLIENT_LOCK = threading.Lock()


def is_tester(h) -> bool:
    try:
        jar = http.cookies.SimpleCookie(h.headers.get("Cookie", ""))
    except http.cookies.CookieError:
        return False
    given = jar["pytv_setup"].value if "pytv_setup" in jar else ""
    if len(given) < 20:
        return False
    try:
        with open(SETUP_RUN, encoding="utf-8") as f:
            token = f.read().strip()
    except OSError:
        return False                       # the setup page isn't running
    return len(token) >= 20 and hmac.compare_digest(given.encode(), token.encode())


def _version(root: str, fp: str, q: str, sent: str) -> str:
    """Which version of a clip was sent – told to testers (X-PyTV-Version)."""
    have = web_copies(root)["map"].get(os.path.realpath(fp), {})
    rung = next((r for r, cp in have.items() if cp == sent), None)
    if rung is None:
        out = "original"
    elif not os.path.isfile(fp):
        out = f"{rung}p copy, original deleted"
    else:
        out = f"{rung}p copy"
    if q and q != "source" and rung != q:
        out += f" (no {q}p copy)"
    return out


_SPEED = os.urandom(1 << 20)         # /api/speed: 1 MB the browser times


def _media_table(chan) -> dict:
    """The channel's files (and its card) by their URL name – built once:
    the channel manager made the list, a reload makes new channels."""
    t = chan.media
    if t is None:
        t = {}
        for fp in chan.files + ([chan.card] if chan.card else []):
            if fp != PAUSE_SENTINEL:
                t.setdefault(_media_name(chan, fp), fp)
        chan.media = t
    return t


def _media_name(chan, fp: str) -> str:
    """A file's name in its channel's URLs: its path inside the channel
    folder ("Marker 01/01_hugo.mov" for a video in a linked folder)."""
    if chan.dir:
        rel = os.path.relpath(fp, chan.dir)
        if not rel.startswith(".."):
            return rel.replace(os.sep, "/")
    return os.path.basename(fp)


def _real(fp: str, memo: dict, hops: int = 0) -> str:
    """os.path.realpath(fp), each folder resolved once per build: the same
    answer, without walking every folder level for every video (or link)."""
    folder, base = os.path.split(os.path.abspath(fp))
    d = memo.get(("dir", folder))
    if d is None:
        d = memo[("dir", folder)] = os.path.realpath(folder)
    full = os.path.join(d, base)
    try:
        to = os.readlink(full)
    except OSError:                       # not a link (or gone): as it stands
        return full
    if hops > 20:                         # a loop: realpath says what it says
        return os.path.realpath(full)
    return _real(os.path.join(d, to), memo, hops + 1)


def _chan_json(chan, media_prefix: str, memo: dict | None = None) -> dict:
    """*memo*: shared by one schedule build, so a video in many channels
    has its real path and captions looked up once."""
    memo = {} if memo is None else memo
    files, names, subs = [], [], []
    for fp in chan.files:
        if fp == PAUSE_SENTINEL:
            files.append(None)
            names.append(None)
            subs.append(None)
        else:
            real, srt = memo.get(fp, (None, False))
            if real is None:
                real = _real(fp, memo)
                memo[fp] = (real, False)
            if chan.captions and srt is False:
                srt = captions.find_srt(fp, real)
                memo[fp] = (real, srt)
            has = chan.captions and srt is not None
            name = _media_name(chan, fp)          # folder/…/file inside a channel
            subs.append(1 if has else None)      # cue URL: /api/subs + the file's, past /media
            files.append(f"{media_prefix}/{urllib.parse.quote(name)}")
            # shown on cards: the video's own name, not a link's sort prefix
            names.append(os.path.basename(real))
    return {
        "files": files, "names": names,
        "under": [u or None for u in chan.under] if any(chan.under) else None,
        "listing": [x or None for x in chan.listing] if chan.listing else None,   # the guide's words
        "day_listing": ([x or None for x in chan.day_listing]                      # the day's guide's
                        if chan.day_listing and chan.day_listing is not chan.listing else None),
        "durations_us": chan.durations_us,
        "start_us": chan.start_us,
        "total_us": chan.total_us,
        "shift_us": chan.shift_us,        # runs this far ahead of the clock
        "tl": timeline_id(chan),          # the same on every machine playing it in step
        "up_next": chan.up_next,
        "subs": subs,                     # 1 per file with captions (None: none)
        "caption_font": _font_url(chan.caption_font),
        "caption_size": chan.caption_size,
        # the channel badge: words ({n} = channel), look, position
        "badge": {**chan.badge, "font": (
            f"/fonts/{urllib.parse.quote(os.path.basename(chan.badge_font))}"
            if chan.badge_font else None)},
        # its title, shown when someone tunes in (when "on")
        "title": {**chan.title, "font": (
            f"/fonts/{urllib.parse.quote(os.path.basename(chan.title_font))}"
            if chan.title_font else None)},
        "card": (f"{media_prefix}/{urllib.parse.quote(os.path.basename(chan.card))}"
                 if chan.card else None),
        "name": chan.name,                # its own name ({name} in the badge)
        "transition": chan.transition,    # tuning to it; None: the site's
        # each card's template (None: a video) and its words, filled in
        "cards": [c or None for c in chan.cards] if len(chan.cards) == len(files) else None,
        "card_texts": chan.card_texts if len(chan.card_texts) == len(files) else None,
        "follow": chan.follow,            # plays that channel's (its videos, looks)
    }


def _hold(ch_mgr: ChannelManager, chan, out: dict) -> dict:
    """*out* (_chan_json) with a card in place of each video that isn't here
    (cards.HOLDER), as long as the video: the browser shows it as any card."""
    gone = [i for i, fp in enumerate(chan.files) if ch_mgr.missing(fp)]
    if gone:
        n = len(chan.files)
        for k in ("files", "names", "subs", "cards", "card_texts"):
            out[k] = list(out[k]) if out[k] else [None] * n
        for i in gone:
            tpl, words = ch_mgr.holder(chan, i)
            out["files"][i] = out["names"][i] = out["subs"][i] = None
            out["cards"][i], out["card_texts"][i] = tpl["name"], words
    return out


def _missing_now(ch_mgr: ChannelManager) -> set:
    return {fp for c in [*ch_mgr.channels.values(), *ch_mgr.hidden.values()] for fp in c.files if ch_mgr.missing(fp)}


def _start_json(ch_mgr: ChannelManager) -> dict:
    """The start screen's look, its font as a URL (None: gone, or none)."""
    s = ch_mgr.start_screen
    return {**s, "font": _font_url(captions.font_file(ch_mgr.root_dir, s["font"]))}


def _font_url(fp: str | None) -> str | None:
    return f"/fonts/{urllib.parse.quote(os.path.basename(fp))}" if fp else None


_SOUND_LEN: dict = {}


def _sound_len(fp: str) -> float | None:
    """A sound's length in seconds, measured once: every player goes round a
    hold song by this one."""
    from playlist_builder import video_duration_us
    st = os.stat(fp)
    key = (fp, st.st_size, st.st_mtime_ns)
    if key not in _SOUND_LEN:
        _SOUND_LEN[key] = video_duration_us(fp) / 1e6
    return _SOUND_LEN[key] or None


def templates_json(ch_mgr: ChannelManager) -> dict:
    """The card templates, with their fonts and sounds as URLs."""
    out = {}
    sounds = os.path.join(ch_mgr.root_dir, cards.CARD_SOUND_DIR)
    for name, t in ch_mgr.card_templates.items():
        snd = t["sound"] if t["sound"] and os.path.isfile(os.path.join(sounds, t["sound"])) else ""
        out[name] = {**t, "sound": f"/sounds/{urllib.parse.quote(snd)}" if snd else None,
                     "sound_len": _sound_len(os.path.join(sounds, snd)) if snd else None,
                     "texts": [{**x, "font": _font_url(captions.font_file(ch_mgr.root_dir, x["font"]))}
                               for x in t["texts"]]}
    return out


def _guide_json(ch_mgr: ChannelManager, g: dict | None = None) -> dict:
    """The guide as a channel of the schedule: no videos, one long empty
    stretch; the player draws the guide in its place.  *g*: which guide
    (the coming-up one, or ch_mgr.today – "day": the whole day's)."""
    day = g is not None
    g = g if day else ch_mgr.guide
    gf = captions.font_file(ch_mgr.root_dir, g["font"])
    first = ch_mgr.channels.get(ch_mgr.min_ch) if ch_mgr.channels else None
    hour = 3600 * TICK_HZ
    return {
        "guide": True, "day": day, "files": [None], "names": [None], "under": None, "listing": None,
        "durations_us": [hour], "start_us": [0], "total_us": hour,
        "up_next": False, "subs": [None], "caption_font": None, "caption_size": 4.5,
        # the badge of the first channel, so it looks like the others
        "badge": ({**first.badge, "font": (f"/fonts/{urllib.parse.quote(os.path.basename(first.badge_font))}"
                                           if first.badge_font else None)}
                  if first else {"text": "CH {n}", "show": True}),
        "title": {**TITLE_DEFAULT, "on": False, "under": "", "font": None},
        "card": None, "name": g["name"], "transition": None, "cards": None, "card_texts": None,
        "span_min": g["span"],
        # its look: words at the top, font, size and colours
        "look": {"title": g["title"] or g["name"], "size": g["size"], "spotlight": g["spotlight"],
                 "font": _font_url(gf),
                 # its bold and italics, when the font folder has them (else the browser makes them up)
                 "faces": {k: _font_url(v) for k, v in captions.font_faces(gf).items()} if gf else {},
                 **{k: g[k] for k in GUIDE_COLOURS}},
    }


def _page_json(ch_mgr: ChannelManager, page: dict) -> dict:
    """A web page channel (movies/pytv.json "pages") as a channel of the
    schedule: no videos, one long empty stretch, as the guide; the player
    shows the page in its place (web/player.js: an iframe)."""
    g = _guide_json(ch_mgr)
    return {**{k: g[k] for k in ("files", "names", "under", "listing", "durations_us", "start_us", "total_us",
                                 "up_next", "subs", "caption_font", "caption_size", "badge", "title", "card",
                                 "transition", "cards", "card_texts")},
            "page": {"url": page["url"], "name": page["name"]}, "name": page["name"], "live": True}


def schedule_json(ch_mgr: ChannelManager, hidden: str = "", memo: dict | None = None) -> dict:
    """Everything the browser needs to apply the scheduling rule itself.

    Hidden channels are left out unless *hidden* names them (a,b,c: the
    ones this viewer has opened, by their link /player?ch=<name>); those
    are added, flagged "hidden", at their numbers (hidden_keys)."""
    chans = {}
    memo = {} if memo is None else memo
    for ch, chan in sorted(ch_mgr.channels.items()):
        chans[str(ch)] = _hold(ch_mgr, chan, _chan_json(chan, f"/media/{ch}", memo))
    gn = guide_number(ch_mgr)
    if gn is not None:
        chans[str(gn)] = _guide_json(ch_mgr)
    tn = today_number(ch_mgr)
    if tn is not None:
        chans[str(tn)] = _guide_json(ch_mgr, ch_mgr.today)
    for n, page in ch_mgr.page_numbers().items():         # web pages, live
        chans[str(n)] = _page_json(ch_mgr, page)
    for key, name, kind in hidden_keys(ch_mgr, hidden):
        chans[key] = _hidden_json(_hidden_page_json(ch_mgr, name) if kind == "page" else
                                  _hold(ch_mgr, ch_mgr.hidden[name], _chan_json(ch_mgr.hidden[name], f"/media/~{name}", memo)), name, key)
    return {
        "ref": config.REFERENCE_START_TIME,       # resolved epoch seconds
        "reference_tz": getattr(config, "REFERENCE_TZ", None),
        "tick_hz": TICK_HZ,
        "start_channel": (config.START_CHANNEL
                          if config.START_CHANNEL is not None and str(config.START_CHANNEL) in chans
                          else ch_mgr.min_ch),
        "static_burst_sec": getattr(config, "STATIC_BURST_SEC", 1.0),
        "static_cutoff_hz": getattr(config, "STATIC_CUTOFF_HZ", 2000.0),
        "static_audio_crossfade": getattr(config, "STATIC_AUDIO_CROSSFADE", 0.5),
        # the change-over between channels (web/static.js draws it)
        "transition": ch_mgr.transition,
        "screen": ch_mgr.screen,                  # shape and fit of the picture
        "overlay_duration": config.OVERLAY_DURATION,
        "captions_default": ch_mgr.captions_default,
        "caption_style": ch_mgr.caption_style,    # colour and outline, every channel
        "start_screen": _start_json(ch_mgr),      # before the first tap: words, font, colours
        "title_pos": TITLE_POS, "title_fade": TITLE_FADE,
        "card_templates": templates_json(ch_mgr),  # the cards between videos
        # lighter copies the browser can ask for (?q=720 on a clip's URL)
        # (no better than the setup page's "best picture", max_quality)
        "qualities": offered(web_copies(ch_mgr.root_dir)["rungs"], ch_mgr.max_quality),
        "max_quality": ch_mgr.max_quality,
        "fps": config.FPS,
        "channels": chans,
    }


# ── what open players have: when it changes they pick it up ────────────────
HERE = os.path.dirname(os.path.abspath(__file__))


def code_version() -> str:
    """The player's own files (web/): when they change, open players reload
    the page."""
    parts = []
    for n in sorted(os.listdir(WEB_DIR)):
        try:
            st = os.stat(os.path.join(WEB_DIR, n))
            parts.append(f"{n}:{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            pass
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]


def site_version(ch_mgr: ChannelManager) -> str:
    """A fingerprint of everything the players are sent (all channels,
    hidden ones too, and the site settings): when Save changes it, open
    players fetch the schedule again and carry on with the new one."""
    with _SC_LOCK:
        return _sched_cache(ch_mgr)["v"]


# ── the schedule, built once ─────────────────────────────────────────────
# Building it reads the disk for every clip (captions, links): a second or
# more with thousands of clips, and it holds the GIL, so /api/time answers
# late meanwhile.  So it is built once per channel manager (a Save makes a
# new one), again when the lighter copies change, and every few minutes for
# what changes without a Save (an .srt added); every viewer gets the same
# bytes, gzipped when the browser takes that.
_SCHED_TTL = 300.0
_COPIES_SETTLE = 30.0   # s: utilities/web_copies.py rewrites its index after every
                        # video – one rebuild per 30 s at most while it runs
_SC: dict = {"mgr": None}
_SC_LOCK = threading.Lock()


def _sched_cache(ch_mgr: ChannelManager) -> dict:
    """The cached schedule parts (call with _SC_LOCK held)."""
    key = web_copies(ch_mgr.root_dir)["key"]
    age = time.monotonic() - _SC.get("at", 0.0)
    if (_SC["mgr"] is not ch_mgr or age > _SCHED_TTL
            or (_SC["key"] != key and age > _COPIES_SETTLE)):
        memo: dict = {}
        base = schedule_json(ch_mgr, memo=memo)
        hidden = {k: _hold(ch_mgr, c, _chan_json(c, f"/media/~{k}", memo)) for k, c in sorted(ch_mgr.hidden.items())}
        v = hashlib.sha1(json.dumps({**base, "hidden": hidden, "pages": ch_mgr.pages,   # their numbers too: a Save
                                     "hidden_numbers": {str(k): n for k, n in ch_mgr.hidden_numbers().items()}},
                                    sort_keys=True,
                                    default=str).encode()).hexdigest()[:12]
        _SC.clear()
        _SC.update(mgr=ch_mgr, key=key, at=time.monotonic(), v=v, base=base,
                   hidden=hidden, code=None, bytes={})
    return _SC


def schedule_bytes(ch_mgr: ChannelManager, hidden: str, tester: bool) -> tuple[bytes, bytes]:
    """/api/schedule as (JSON, gzipped JSON): one per set of hidden
    channels asked for (?hidden=a,b,c) and tester or not, kept for the
    sets asked most recently."""
    with _SC_LOCK:
        c = _sched_cache(ch_mgr)
        code = code_version()
        if c["code"] != code:
            c["code"], c["bytes"] = code, {}
        keys = tuple(x for x in hidden_keys(ch_mgr, hidden) if x[2] == "page" or x[1] in c["hidden"])
        hit = c["bytes"].get((keys, tester))
        if hit is None:
            d = dict(c["base"])
            if keys:
                d["channels"] = {**d["channels"],
                                 **{k: _hidden_json(_hidden_page_json(ch_mgr, n) if kind == "page"
                                                    else c["hidden"][n], n, k) for k, n, kind in keys}}
            if tester:
                d["tester"] = True        # the player's q key: picture versions
            d["version"] = {"type": "settings", "v": c["v"], "code": code}   # to notice a Save
            raw = json.dumps(d).encode()
            if len(c["bytes"]) >= 256:     # many viewers, each their own set: the newest kept
                c["bytes"].clear()
            hit = c["bytes"][(keys, tester)] = (raw, gzip.compress(raw, 6))
        return hit


def versions(ch_mgr: ChannelManager) -> dict:
    return {"type": "settings", "v": site_version(ch_mgr), "code": code_version()}


def notice_action(n: dict | None) -> dict:
    return {"type": "notice", "notice": n}


# ── remote-control broadcast (Server-Sent Events) ──────────────────────────
class Broadcaster:
    """Actions to connected browsers: to all, or to the screens of one name
    (a browser opened with ?remote=<name>).  Every open player holds one
    connection here, so this is also who is watching now, and – as each says
    so (its own random id) – which channel (/api/status)."""

    def __init__(self):
        self._subs: dict[queue.Queue, dict] = {}
        self._lock = threading.Lock()

    def subscribe(self, device: str = "", pid: str = "", ch: str = "", ip: str = "") -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=100)
        now = time.time()
        with self._lock:
            self._subs[q] = {"device": device.strip().lower(), "id": pid, "ch": ch, "ip": ip, "since": now, "ch_since": now}
        return q

    def on(self, pid: str, ch: str) -> None:
        """The player *pid* is on channel *ch* now."""
        with self._lock:
            for s in self._subs.values():
                if pid and s["id"] == pid and s["ch"] != ch:
                    s["ch"], s["ch_since"] = ch, time.time()

    def players(self) -> list[dict]:
        with self._lock:
            return [dict(s) for s in self._subs.values()]

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.pop(q, None)

    def post(self, action: dict, to: str | None = None) -> int:
        """Send *action*; returns how many screens it reached."""
        to = to.strip().lower() if to else None
        n = 0
        with self._lock:
            for q, sub in self._subs.items():
                if to is not None and sub["device"] != to:
                    continue
                try:
                    q.put_nowait(action)
                    n += 1
                except queue.Full:
                    pass
        return n


BROADCAST = Broadcaster()


def _channel_name(ch_mgr: ChannelManager, ch: str) -> str:
    """The name of the channel a player says it is on (its link's ?ch=: a
    number, or a hidden channel's name); "" when there is none like it."""
    if ch.isdigit():
        n = int(ch)
        if n in ch_mgr.channels:
            return ch_mgr.channels[n].name or f"Channel {n}"
        if n == guide_number(ch_mgr):
            return ch_mgr.guide["name"]
        if n == today_number(ch_mgr):
            return ch_mgr.today["name"]
        return next((p["name"] for p in ch_mgr.page_slots().values() if p["number"] == n), "")
    found = ch_mgr.find_hidden(ch)
    if found:
        return f"{found[1].name or found[0]} (hidden)"
    page = ch_mgr.find_hidden_page(ch)
    return f"{page['name']} (hidden)" if page else ""


def status_json(h, ch_mgr: ChannelManager) -> dict:
    """Who is watching what, and from which address, for the setup page
    (kept nowhere: only while the player is open); nothing a player made up is repeated – an unknown channel is "?"."""
    now, players = time.time(), []
    for s in BROADCAST.players():
        name = _channel_name(ch_mgr, s["ch"])
        players.append({"ch": s["ch"] if name else "?", "name": name, "screen": s["device"], "ip": s["ip"],
                        "open_s": round(now - s["since"]), "on_s": round(now - s["ch_since"])})
    players.sort(key=lambda p: (not p["ch"].isdigit(), int(p["ch"]) if p["ch"].isdigit() else 0, p["ch"], -p["open_s"]))
    tally = getattr(h.server, "tally", None)
    return {"players": players, "connections": tally.open if tally else None, "most": tally.cap if tally else None,
            "kiosks": dict(kiosks.SEEN)}


def _kiosk(h, ch_mgr: ChannelManager, rest: str, head: bool) -> bool:
    """The channels for a kiosk with a password (kiosks.py); anyone else: 401."""
    name = kiosks.who(h.headers.get("Authorization"))
    if not name:
        h.send_response(401)
        h.send_header("WWW-Authenticate", 'Basic realm="PyTV kiosks"')
        h.send_header("Content-Length", "0")
        h.end_headers()
        return True
    kiosks.SEEN[name] = time.time()
    q, _, rel = rest.partition("/")
    if rest == "list":
        q = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query).get("q", ["all"])[0]
    if q in kiosks.QUALITIES:
        sent, table = kiosks.listing(ch_mgr.root_dir, q)
        if rest == "list":
            return _json(h, sent, head)
        fp = table.get(urllib.parse.unquote(rel))       # only what is on the list
        if fp:
            return _file(h, fp, head)
    h.send_error(404, "Not found")
    return True


# ── request handling (shared by web_remote and the standalone server) ─────
def handle(h: http.server.BaseHTTPRequestHandler, ch_mgr: ChannelManager,
           path: str, head: bool = False) -> bool:
    """Serve a player route on handler *h*.  Returns False if not ours."""
    if path == "/player":
        return _web_file(h, os.path.join(WEB_DIR, "player.html"), head)
    if path.startswith("/web/"):
        return _web_file(h, os.path.join(WEB_DIR, os.path.basename(path[5:])), head)
    if path == "/api/status" and is_tester(h):    # (anyone else: the usual 404)
        return _json(h, status_json(h, ch_mgr), head)
    if path == "/api/on":
        q = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query)
        if not head:
            BROADCAST.on(q.get("id", [""])[0][:40], q.get("ch", [""])[0][:80])
        h.send_response(204)
        h.send_header("Content-Length", "0")
        h.end_headers()
        return True
    if path == "/api/schedule" and urllib.parse.urlparse(h.path).query == "notice":
        return _json(h, {"notice": notice.on_now(notice.load(ch_mgr.root_dir))}, head)
    if path == "/api/schedule":
        q = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query)
        raw, gz = schedule_bytes(ch_mgr, q.get("hidden", [""])[0], is_tester(h))
        return _json_bytes(h, raw, gz, head)
    if path == "/api/speed":                      # connection test, 1 MB
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Cache-Control", "no-store")
        h.send_header("Content-Length", str(len(_SPEED)))
        h.end_headers()
        if not head:
            h.wfile.write(_SPEED)
        return True
    if path == "/api/time":
        if "sync" in urllib.parse.urlparse(h.path).query:
            return _json(h, {"t": time.time(), "chrony": chrony_status.tracking()}, head)
        return _json(h, {"t": time.time()}, head)
    if path == "/api/log":                        # ?debug players' logs
        if not head:                              # HEAD: no lines written
            _client_log(h)
        h.send_response(204)
        h.send_header("Content-Length", "0")
        h.end_headers()
        return True
    if path == "/api/events":
        if head:                                  # HEAD: the headers, no stream held open
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream")
            h.send_header("Cache-Control", "no-store")
            h.send_header("Content-Length", "0")
            h.end_headers()
            return True
        return _events(h, ch_mgr)
    if path.startswith("/fonts/"):                # Century Schoolbook and its styles, nothing else
        name = os.path.basename(urllib.parse.unquote(path[7:]))
        fp = ch_mgr.font_files().get(name)
        if fp:
            return _file(h, fp, head, cache=True)
        h.send_error(404, "Not found")
        return True
    if path.startswith("/sounds/"):               # the cards' sounds: movies/sounds
        name = os.path.basename(urllib.parse.unquote(path[8:]))
        fp = os.path.join(ch_mgr.root_dir, cards.CARD_SOUND_DIR, name)
        if cards.SOUND_RE.search(name) and os.path.isfile(fp):
            return _file(h, fp, head, cache=True)
        h.send_error(404, "Not found")
        return True
    subs = hls_list = False
    if path.startswith("/api/subs/"):             # /api/subs/<ch>/<file>
        path = "/media/" + path[len("/api/subs/"):]
        subs = True
    elif path.startswith("/hls/"):                # /hls/<ch>/<file>?q=: a playlist
        path = "/media/" + path[len("/hls/"):]
        hls_list = True
    if path.startswith(kiosks.PREFIX) and not subs and not hls_list:
        return _kiosk(h, ch_mgr, path[len(kiosks.PREFIX):], head)
    if path.startswith("/media/"):
        parts = path.split("/", 3)                # '', media, ch, name
        chan = None
        if len(parts) == 4 and parts[2].isdigit():
            chan = ch_mgr.channels.get(int(parts[2]))
        elif len(parts) == 4 and parts[2].startswith("~"):
            found = ch_mgr.find_hidden(urllib.parse.unquote(parts[2][1:]))
            chan = found[1] if found else None
        fp = _media_table(chan).get(urllib.parse.unquote(parts[3])) if chan else None
        if fp:
            # only the playlist's files and the card (the table): no path traversal
            if subs:
                return _json_bytes(h, *_cues_bytes(fp), head)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query).get("q", [""])[0]
            have = web_copies(ch_mgr.root_dir)["map"].get(os.path.realpath(fp), {})
            alt = None
            if ch_mgr.max_quality != "source":    # never better than that
                alt = capped(have, q, ch_mgr.max_quality)
            elif q and q != "source":   # a lighter copy, if there is one
                alt = have.get(q)
            # an original deleted after its copies were made: the biggest copy
            sent = alt or playable(fp, ch_mgr.root_dir)
            if hls_list:                          # its pieces: fetched from /media, the same q
                raw = urllib.parse.urlparse(h.path).path
                d = _debug_id(h)
                args = ([f"q={urllib.parse.quote(q)}"] if q else []) + ([f"d={d}"] if d else [])
                uri = "/media/" + raw.split("/", 2)[2] + ("?" + "&".join(args) if args else "")
                with _request_log(h, "playlist"):
                    return _playlist(h, sent, uri, head, _start_at(h.path))
            extra = ({"X-PyTV-Version": _version(ch_mgr.root_dir, fp, q, sent)}
                     if is_tester(h) else None)
            # no-cache: kept, but asked about each time (a 304, no data, when
            # it is the same) – one address can mean another file: a new
            # best picture, a copy made again
            with _request_log(h, "video"):
                return _file(h, sent, head, cache=False, extra=extra)
        h.send_error(404, "Not found")
        return True
    return False


_CUES: dict = {}               # (.srt path, mtime) → (JSON, gzipped): the last few
_CUES_LOCK = threading.Lock()
_CUES_KEEP = 64


def _cues_bytes(video: str) -> tuple[bytes, bytes]:
    """A clip's caption cues as /api/subs sends them, encoded once."""
    srt = captions.find_srt(video)
    try:
        key = (srt, os.path.getmtime(srt)) if srt else (video, None)
    except OSError:
        key = (video, None)
    with _CUES_LOCK:
        hit = _CUES.get(key)
    if hit is None:
        raw = json.dumps({"cues": list(captions.cues_for(video))}).encode()
        hit = (raw, gzip.compress(raw, 6))
        with _CUES_LOCK:
            while len(_CUES) >= _CUES_KEEP:
                _CUES.pop(next(iter(_CUES)))        # the oldest
            _CUES[key] = hit
    return hit


def _json_bytes(h, raw: bytes, gz: bytes, head: bool = False) -> bool:
    """Ready-made JSON, gzipped for a browser that takes it."""
    zipped = "gzip" in h.headers.get("Accept-Encoding", "")
    b = gz if zipped else raw
    h.send_response(200)
    h.send_header("Content-Type", "application/json")
    h.send_header("Cache-Control", "no-store")
    h.send_header("Vary", "Accept-Encoding")
    if zipped:
        h.send_header("Content-Encoding", "gzip")
    h.send_header("Content-Length", str(len(b)))
    h.end_headers()
    if not head:
        h.wfile.write(b)
    return True


def _json(h, obj, head: bool = False) -> bool:
    b = json.dumps(obj).encode()
    h.send_response(200)
    h.send_header("Content-Type", "application/json")
    h.send_header("Cache-Control", "no-store")
    h.send_header("Content-Length", str(len(b)))
    h.end_headers()
    if not head:                          # HEAD: the headers only
        h.wfile.write(b)
    return True


def _client_log(h) -> None:
    """Append a ?debug player's lines (?s=session&l=lines) to CLIENT_LOG."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query)
    sess = "".join(c for c in q.get("s", ["?"])[0] if c.isalnum())[:12] or "?"
    lines = q.get("l", [""])[0].splitlines()[:200]
    if lines:
        _log_lines(sess, "T" if is_tester(h) else "-", lines)


def _debug_id(h) -> str:
    """?d= on a video's address: the ?debug player asking (its log's id)."""
    d = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query).get("d", [""])[0]
    return "".join(c for c in d if c.isascii() and c.isalnum())[:12]


@contextlib.contextmanager
def _request_log(h, what: str):
    """A ?debug player's video request in its log: when it came in and when
    it was answered – none there: it never reached this server."""
    sess = _debug_id(h)
    if not sess:
        yield
        return
    now = lambda: datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]   # noqa: E731
    name = urllib.parse.unquote(urllib.parse.urlparse(h.path).path).rsplit("/", 1)[-1][:60]
    name = "".join(c if c.isprintable() else "?" for c in name)          # (one line stays one)
    t0, rng = time.monotonic(), h.headers.get("Range", "whole")[:40]
    _log_lines(sess, "S", [f"{now()} asked: {what} {name} {rng}"])
    h.cut_off = False
    try:
        yield
    finally:
        end = "cut off" if h.cut_off else "sent"
        _log_lines(sess, "S", [f"{now()} {end}: {what} {rng} in {(time.monotonic() - t0) * 1000:.0f} ms"])


def _log_lines(sess: str, tester: str, lines: list[str]) -> None:
    stamp = time.strftime("%H:%M:%S")
    out = "".join(f"{stamp} {sess} {tester} {ln[:2000]}\n" for ln in lines if ln.strip())
    with _CLIENT_LOCK:
        try:
            if os.path.getsize(CLIENT_LOG) > CLIENT_LOG_MAX:
                return
        except OSError:
            pass
        with open(CLIENT_LOG, "a", encoding="utf-8", errors="replace") as f:
            f.write(out)


def _start_at(url: str) -> float:
    """?t= of a playlist's address: where to begin, in s (0: the start)."""
    try:
        t = float(urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("t", ["0"])[0])
    except ValueError:
        return 0.0
    return t if 0 < t < 1e6 else 0.0             # (nan and inf fail both)


def _playlist(h, fp: str, uri: str, head: bool, start: float = 0.0) -> bool:
    """Copy *fp* as an HLS playlist (hls.py), begun at *start* s; 404 when
    it isn't in pieces."""
    try:
        body = hls.playlist(fp, uri, start)
    except (OSError, hls.NotPieces) as e:
        h.send_error(404, f"No playlist: {e}")
        return True
    h.send_response(200)
    h.send_header("Content-Type", "application/vnd.apple.mpegurl")
    h.send_header("Cache-Control", "no-cache")
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    if not head:
        h.wfile.write(body)
    return True


_ZIPPED: dict = {}             # web file path → (size, mtime_ns, gzipped bytes)
_ZIP_LOCK = threading.Lock()
_ZIP_EXT = (".js", ".css", ".html", ".svg", ".json")


def _web_file(h, fp: str, head: bool) -> bool:
    """The player's own page, scripts and styles: gzipped for a browser that
    takes it (about a third the bytes), else as _file sends them."""
    if (not fp.endswith(_ZIP_EXT) or "gzip" not in h.headers.get("Accept-Encoding", "")
            or h.headers.get("Range")):
        return _file(h, fp, head, extra={"Vary": "Accept-Encoding"} if fp.endswith(_ZIP_EXT) else None)
    try:
        st = os.stat(fp)
    except OSError:
        h.send_error(404, "Not found")
        return True
    with _ZIP_LOCK:
        hit = _ZIPPED.get(fp)
    if not hit or hit[:2] != (st.st_size, st.st_mtime_ns):
        try:
            with open(fp, "rb") as f:
                raw = f.read()
        except OSError:
            h.send_error(404, "Not found")
            return True
        hit = (st.st_size, st.st_mtime_ns, gzip.compress(raw, 6))
        with _ZIP_LOCK:
            _ZIPPED[fp] = hit
    body = hit[2]
    etag = f'"{st.st_size:x}-{st.st_mtime_ns:x}-gz"'
    last_mod = email.utils.formatdate(st.st_mtime, usegmt=True)
    same = _not_modified(h, etag, st.st_mtime)
    h.send_response(304 if same else 200)
    h.send_header("ETag", etag)
    h.send_header("Last-Modified", last_mod)
    h.send_header("Cache-Control", "no-cache")
    h.send_header("Vary", "Accept-Encoding")
    if same:
        h.end_headers()
        return True
    h.send_header("Content-Type", mimetypes.guess_type(fp)[0] or "application/octet-stream")
    h.send_header("Content-Encoding", "gzip")
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    if not head:
        try:
            h.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            h.close_connection = True
    return True


def _file(h, fp: str, head: bool, cache: bool = False, extra: dict | None = None) -> bool:
    """Static file with single-range support (browsers need it to seek)."""
    try:
        f = open(fp, "rb")
    except OSError:
        h.send_error(404, "Not found")
        return True
    with f:
        st = os.fstat(f.fileno())
        size = st.st_size
        # validators: let browsers (Safari above all, which refetches a lot)
        # reuse what they already have instead of downloading clips again
        etag = f'"{size:x}-{st.st_mtime_ns:x}"'
        last_mod = email.utils.formatdate(st.st_mtime, usegmt=True)
        cache_ctl = "public, max-age=3600" if cache else "no-cache"
        if _not_modified(h, etag, st.st_mtime):
            h.send_response(304)
            h.send_header("ETag", etag)
            h.send_header("Last-Modified", last_mod)
            h.send_header("Cache-Control", cache_ctl)
            for k, v in (extra or {}).items():
                h.send_header(k, v)
            h.end_headers()
            return True
        start, end = 0, size - 1
        rng = h.headers.get("Range", "")
        partial = rng.startswith("bytes=") and "," not in rng
        if_range = h.headers.get("If-Range")
        if partial and if_range and if_range.strip() not in (etag, last_mod):
            partial = False                        # changed: send it whole
        if partial:
            a, _, b = rng[6:].strip().partition("-")
            try:
                if a:
                    start = int(a)
                    end = min(int(b), size - 1) if b else size - 1
                else:                              # suffix: last N bytes
                    start = max(0, size - int(b))
            except ValueError:
                partial = False
                start, end = 0, size - 1
            if partial and (start > end or start >= size):
                h.send_response(416)
                h.send_header("Content-Range", f"bytes */{size}")
                h.send_header("Content-Length", "0")   # no body: else a kept-alive client waits for one
                h.end_headers()
                return True

        h.send_response(206 if partial else 200)
        ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
        h.send_header("Content-Type", ctype)
        h.send_header("Accept-Ranges", "bytes")
        h.send_header("Content-Length", str(end - start + 1))
        if partial:
            h.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        h.send_header("ETag", etag)
        h.send_header("Last-Modified", last_mod)
        h.send_header("Cache-Control", cache_ctl)
        for k, v in (extra or {}).items():
            h.send_header(k, v)
        h.end_headers()
        if head:
            return True
        try:
            # the kernel copies file → socket (os.sendfile; a plain loop
            # where it can't, e.g. TLS): no Python reads, no GIL per chunk
            h.connection.sendfile(f, offset=start, count=end - start + 1)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            h.cut_off = True                      # (_request_log)
            h.close_connection = True              # browser cancelled/seeked, or gone
        finally:
            h.sent_bytes = max(0, f.tell() - start)   # (traffic.py)
    return True


def _not_modified(h, etag: str, mtime: float) -> bool:
    """Conditional GET: does the browser's copy still match?"""
    inm = h.headers.get("If-None-Match")
    if inm is not None:
        tags = [t.strip() for t in inm.split(",")]
        return "*" in tags or etag in tags or f"W/{etag}" in tags
    ims = h.headers.get("If-Modified-Since")
    if ims:
        try:
            return int(mtime) <= email.utils.parsedate_to_datetime(ims).timestamp()
        except (TypeError, ValueError, OverflowError):
            return False
    return False


def _events(h, ch_mgr: ChannelManager) -> bool:
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query)
    dev, pid, ch = (qs.get(k, [""])[0] for k in ("device", "id", "ch"))
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    q = BROADCAST.subscribe(dev[:40], pid[:40], ch[:80], traffic.visitor(h))
    try:
        # what is on offer now: a player that is behind (a Save, or a
        # restart, while it was away) catches up
        h.wfile.write(f"data: {json.dumps(versions(ch_mgr))}\n\n".encode())
        h.wfile.write(f"data: {json.dumps(notice_action(notice.on_now(notice.load(ch_mgr.root_dir))))}\n\n".encode())
        h.wfile.flush()
        while True:
            try:
                act = q.get(timeout=15)
                h.wfile.write(f"data: {json.dumps(act)}\n\n".encode())
            except queue.Empty:
                h.wfile.write(b": ping\n\n")       # keep-alive
            h.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        BROADCAST.unsubscribe(q)
    return True


def _num(qs: dict, key: str, default: float | None) -> float | None:
    """A finite number from the query (*default* when absent), else None."""
    raw = qs.get(key, [""])[0].strip()
    if not raw:
        return default
    try:
        x = float(raw)
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def action_from_query(qs: dict) -> dict | None:
    """Same /action?cmd=… vocabulary as web_remote.py."""
    cmd = qs.get("cmd", [""])[0]
    if cmd in ("next", "up"):
        return {"type": "switch_channel", "to": "next"}
    if cmd in ("prev", "down"):
        return {"type": "switch_channel", "to": "prev"}
    if cmd == "ch":                     # a channel by number, or a hidden one by name
        n = qs.get("n", [""])[0].strip()
        if n.isdigit() and int(n) <= 999:
            return {"type": "switch_channel", "to": int(n)}
        if HIDDEN_NAME.match(n):
            return {"type": "tune_name", "name": n}
        return None
    if cmd == "badge":                  # show which channel this is
        return {"type": "show_badge"}
    if cmd in ("toggle", "info"):
        return {"type": "toggle_overlay"}
    if cmd == "captions":
        return {"type": "toggle_captions"}
    if cmd in ("vol_up", "vol_down"):   # a step, 10 % unless &step=<1–100>
        step = _num(qs, "step", 10)
        if step is None or not 0 < step <= 100:
            return None
        return {"type": "adjust_volume", "delta": (step if cmd == "vol_up" else -step) / 100.0}
    if cmd == "volume":                 # &level=<0–100>
        level = _num(qs, "level", None)
        if level is None or not 0 <= level <= 100:
            return None
        return {"type": "set_volume", "level": level / 100.0}
    if cmd == "mute":                   # &on=1|0, none: switched
        on = qs.get("on", [""])[0].strip().lower()
        return {"type": "mute", "on": None if on == "" else on in ("1", "true", "on", "yes")}
    return None


# ── standalone server ──────────────────────────────────────────────────────
# a connection that neither asks nor reads for this long is closed: a viewer
# gone without a goodbye must not keep its thread and open file for ever
# (the live stream writes every 15 s, so it never idles this long)
HANDLER_TIMEOUT = 60
class CappedThreads(socketserver.ThreadingMixIn):
    """One thread per connection, as ThreadingMixIn – but at most
    MAX_CONNECTIONS at once: past that a new connection is closed at once
    (a flood of them can't use up the memory; browsers just try again)."""
    daemon_threads = True
    max_connections = 200
    tally = None                                    # traffic.Tally: counts them

    def process_request(self, request, client_address):
        if not hasattr(self, "_slots"):
            self._slots = threading.BoundedSemaphore(self.max_connections)
        if not self._slots.acquire(blocking=False):
            if self.tally:
                self.tally.full()
            self.shutdown_request(request)          # full: closed, no thread
            return
        if self.tally:
            self.tally.connected()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()                   # the thread never started
            if self.tally:
                self.tally.closed()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()
            if self.tally:
                self.tally.closed()


class _Server(CappedThreads, http.server.HTTPServer):
    allow_reuse_address = True
    max_connections = 1000             # a viewer holds about 2; one address gets at most 100 (nginx: setup_server.sh)
    request_queue_size = 128           # new ones waiting to be taken (Python's own: 5 – a rush of viewers was refused)

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return          # browsers drop media connections when seeking
        super().handle_error(request, client_address)


class _Live:
    """The channel manager, rebuilt when configure.py saves new channels
    (it touches movies/.pytv-changed), so no restart is needed; open
    players are then told and carry on with the new settings.  If the
    server's own code was updated since it started, a Save restarts it
    (in place: same process, same port) so the new code runs."""

    def __init__(self, ch_mgr: ChannelManager) -> None:
        self.mgr = ch_mgr
        self._stamp = os.path.join(ch_mgr.root_dir, CHANGED_STAMP)
        self._seen = self._mtime()
        self._lock = threading.Lock()
        self._code = self._code_now()
        self._told = versions(ch_mgr)
        self._loaded(0, os.environ.pop("PYTV_RESTARTED", "") == "1")

    def _loaded(self, players: int, restarted: bool = False) -> None:
        """Tell configure.py which Save this server has (it says so on the page)."""
        fp = os.path.join(self.mgr.root_dir, LOADED_STAMP)
        try:
            with open(fp + ".tmp", "w", encoding="utf-8") as f:
                json.dump({"stamp": self._seen, "players": players, "restarted": restarted,
                           "pid": os.getpid()}, f)
            os.replace(fp + ".tmp", fp)
        except OSError:
            pass

    def _mtime(self) -> float:
        try:
            return os.stat(self._stamp).st_mtime
        except OSError:
            return 0.0

    @staticmethod
    def _code_now() -> dict:
        return code_files()

    def get(self) -> ChannelManager:
        return self.mgr

    def check(self) -> None:
        """Called every 2 s: a Save → new channels, players told."""
        with self._lock:
            m = self._mtime()
            if m == self._seen:
                return
            self._seen = m
            if code_changed(self._code):
                restart("the server's code was updated")
            try:
                self.mgr = ChannelManager(self.mgr.root_dir)
                print(f"Channels reloaded ({len(self.mgr.channels)} "
                      f"channels)", flush=True)
            except Exception as e:          # keep serving the old ones
                print(f"Channel reload failed: {e}", flush=True)
                return
            now, n = versions(self.mgr), 0
            if now != self._told:
                self._told = now
                n = BROADCAST.post(now)
                print(f"  sent to {n} open player(s)", flush=True)
            self._loaded(n)

    def run(self) -> None:
        watch = notice.Watch(self.mgr.root_dir)
        shown, gone, look = watch.now(), _missing_now(self.mgr), time.monotonic() + 30
        while True:
            time.sleep(2)
            try:
                n = watch.now()
                if n != shown:              # a message put up or taken down (setup page)
                    shown = n
                    BROADCAST.post(notice_action(n))
                self.check()
                if time.monotonic() >= look:  # videos gone or back (a disk): cards, or the videos again
                    look, now = time.monotonic() + 30, _missing_now(self.mgr)
                    if now != gone:
                        print(f"{len(now)} video(s) of the channels are not here", flush=True)
                        gone = now
                        with self._lock:
                            self.mgr = ChannelManager(self.mgr.root_dir)
                            self._told = versions(self.mgr)
                        BROADCAST.post(self._told)
            except Exception as e:          # noqa: BLE001 – keep watching
                print(f"Reload check failed: {e}", flush=True)


def restart(why: str) -> None:
    """Start this server again in the same process (systemd sees no change;
    open players reconnect within seconds and pick up what changed)."""
    import sys
    print(f"Restarting: {why}", flush=True)
    sys.stdout.flush()
    os.environ["PYTV_RESTARTED"] = "1"
    os.execv(sys.executable, [sys.executable] + sys.argv)


def remote_key(ch_mgr: ChannelManager) -> str:
    """The key that lets /action steer a named screen ("" = none): the
    setup page's (movies/pytv.json), else config.py WEB_REMOTE_KEY."""
    k = ch_mgr.settings.get("remote_key")
    k = k if isinstance(k, str) else getattr(config, "WEB_REMOTE_KEY", "")
    return k if len(k or "") >= 12 else ""


def remote_action(h, ch_mgr: ChannelManager, query: str, remote: bool) -> bool:
    """/action?cmd=…[&to=<screen>][&key=…] → connected browsers.  With
    *remote* (a kiosk's own server) anyone may, to every screen; otherwise
    only with the remote key, and only to one named screen."""
    qs = urllib.parse.parse_qs(query)
    to = qs.get("to", [""])[0].strip()[:40] or None
    key, given = remote_key(ch_mgr), qs.get("key", [""])[0]
    if not remote and not (key and to and hmac.compare_digest(given.encode(), key.encode())):
        h.send_error(403 if key else 404, "Remote control is off here" if not key
                     else "Needs the remote key and a screen name (to=...)")
        return True
    act = action_from_query(qs)
    if not act:
        h.send_error(400, "Unknown cmd")
        return True
    n = BROADCAST.post(act, to)
    return _json(h, {"ok": True, "screens": n})


def serve(port: int, ch_mgr: ChannelManager, remote: bool,
          host: str = "") -> None:
    live = _Live(ch_mgr)
    threading.Thread(target=live.run, daemon=True).start()
    tally = traffic.Tally(_Server.max_connections)
    # (a server on another movies folder – a test, a trial – writes none)
    if os.path.realpath(ch_mgr.root_dir) == os.path.realpath(config.MOVIES_PATH):
        threading.Thread(target=tally.run, daemon=True).start()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # each reply out at once: headers and body are written apart, and
        # on a kept connection Nagle held the second for the delayed ACK –
        # 40 ms on every request after a connection's first
        disable_nagle_algorithm = True
        timeout = HANDLER_TIMEOUT

        def log_message(self, *a):
            return

        def send_response(self, code, message=None):
            self.status = code
            super().send_response(code, message)

        def _route(self, head: bool):
            ip, self.status, self.sent_bytes = traffic.visitor(self), 0, 0
            path = urllib.parse.urlparse(self.path).path
            path = "/player" if path in ("/", "/index.html") else path
            tally.begin(ip, path)
            try:
                self._answer(head)
            finally:
                tally.end(ip, path, self.status, self.sent_bytes)

        def _answer(self, head: bool):
            u = urllib.parse.urlparse(self.path)
            path = "/player" if u.path in ("/", "/index.html") else u.path
            if handle(self, live.get(), path, head):
                return
            if path == "/action":
                if head:                          # a command only on GET
                    self.send_response(405)
                    self.send_header("Allow", "GET")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                remote_action(self, live.get(), u.query, remote)
                return
            self.send_error(404, "Not found")

        def do_GET(self):
            self._route(False)

        def do_HEAD(self):
            self._route(True)

    with _Server((host, port), Handler) as httpd:
        httpd.tally = tally
        print(f"Browser player on http://{host or 'localhost'}:{port}/  "
              f"({len(ch_mgr.channels)} channels, remote "
              f"{'ON' if remote else 'off'})")
        httpd.serve_forever()


def _cli() -> None:
    ap = argparse.ArgumentParser(description="Serve the PyTV browser player.")
    ap.add_argument("--port", type=int, default=getattr(config, "WEB_PORT", 8080))
    ap.add_argument("--host", default="",
                    help="address to listen on (default: all; 127.0.0.1 when "
                         "nginx is in front, as setup_server.sh does)")
    ap.add_argument("--movies", default=config.MOVIES_PATH)
    ap.add_argument("--remote", action="store_true",
                    help="let /action?cmd=… control connected browsers")
    ap.add_argument("--build", action="store_true",
                    help="rebuild playlist.json files first")
    a = ap.parse_args()
    if a.build:
        from playlist_builder import build_all_playlists
        build_all_playlists(a.movies)
    serve(a.port, ChannelManager(a.movies), a.remote, a.host)


if __name__ == "__main__":
    _cli()
