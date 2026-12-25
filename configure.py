#!/usr/bin/env python3
"""
configure.py – choose each channel's videos in a web page, then close it.

    python3 configure.py                         # library = the movies folder
    python3 configure.py --library ~/Videos --library /srv/films

It prints a one-time link.  In the page, browse the library, add files or
whole folders to channels (the same file may be in as many channels as you
like) and press "Finish": the changes are saved, playlists are rebuilt and
the page goes away – the server exits.  To change channels again, run
configure.py again; nothing stays listening in between.

How channels are stored – nothing new for the players to learn:
  each channel is still a chan_<n> folder in the movies folder.  A video you
  add is a *link* (symlink) in that folder pointing at the library file, so
  one file serves many channels without copies.  Links are relative when
  the file is inside the movies folder (so copying the whole folder with
  rsync -a, or to a Pi, keeps them working).  Files really stored in a
  chan_<n> folder are shown but never deleted or moved.

A whole folder can be added too ("+ folder"): it is linked as a folder and
plays every video in it, sub-folders included.  Order within a channel is
natural ("Marker 2" before "Marker 10"), at every folder level.

Cards between videos (cards.py): the "Cards" tab makes card templates for
the whole site – length, fades, background, a sound from movies/sounds and
words such as {next_person} – and each channel picks which template shows
between its videos, at the end of a sub-folder, when the person or the
question changes, or after every Nth video (channel.json "cards"), plus a
card image (a card.<ext> link in the channel folder).  The static between
channels in the local player is movies/static_video.mp4.

A cloned channel can keep following its source ("Inherit updated
settings"): its folder holds only channel.json {"follow": "1", "shift": …}
and it plays the source's videos and looks, ahead or behind by its shift,
whatever is changed in the source later.

Captions: a video's .srt (same name, next to it or in a "subs" folder) is
shown as captions in both players.  "Captions on at start" (site-wide,
movies/pytv.json) decides whether players start with them shown; viewers
switch them with the "c" key.  Per channel: on/off, size, and the
font – from movies/fonts, a --fonts folder or the system; a font from
elsewhere is copied into movies/fonts so all machines use the same file.

Per channel there is also a name ({name} in its badge) and, optionally, its
own channel-change look.  The "Look & fonts" tab sets the browser player's
screen shape (4:3, 16:9, …), the site's channel-change look (static, fade or
cut, with a live preview – web/static.js draws it in both) and the fonts in
movies/fonts (upload, delete).

Always on: with --stay it keeps running next to the player (setup_server.sh
--setup-always makes it a service): no Finish, no idle close, and the same
link every start (--show-link prints it, --new-link replaces it).

Hidden channels (movies/hidden/<name>/) work the same way but are left out
of channel up/down: the browser player opens one only by its link,
/player?ch=<name>.  Their names are edited in the page.

"Make channels from these folders" builds channels from a folder of
sub-folders in one go – e.g. interviews kept as one folder per question:
one channel with every video in question order, one in interviewee order,
and a hidden channel per interviewee; every video is still stored once.

Safety:
  * listens on 127.0.0.1 only.  On a server set up by setup_server.sh,
    nginx passes https://<your site>/setup/ through to it, so the printed
    link opens from any computer while configure.py runs; at any other
    time that address just says the setup page is closed;
  * every request needs the random token in the printed link;
  * besides movies/ and any --library folders, the page can browse your
    home folder and the whole computer (--library-only turns that off);
  * it exits by itself after --idle-minutes (default 30) without use
    (not with --stay).
"""
from __future__ import annotations

import argparse
import hmac
import http.cookies
import http.server
import json
import os
import re
import secrets
import shutil
import signal
import socketserver
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "utilities"))

import config                                       # noqa: E402
from channel_manager import (BADGE_DEFAULT, normalize_badge,  # noqa: E402
                             CHANGED_STAMP, LOADED_STAMP, HIDDEN_DIR, HIDDEN_RE,
                             code_changed, code_files,
                             SETTINGS_FILE, CARD_RE, GLOBAL_SETTINGS,
                             TRANSITION_DEFAULT, normalize_transition, normalize_shift,
                             TITLE_DEFAULT, TITLE_POS, normalize_title, normalize_caption_style,
                             normalize_screen, file_words, normalize_file_text,
                             FILE_TEXT_HELP, normalize_guide, GUIDE_SPANS, TODAY_DEFAULT, normalize_start,
                             normalize_meta, meta_table, video_key)
from faststart import is_faststart                  # noqa: E402
import captions                                     # noqa: E402
import cards                                        # noqa: E402
import notice                                       # noqa: E402
import people                                       # noqa: E402
from ordering import (channel_videos, copies, copy_srt, natural_key,  # noqa: E402
                      natural_sorted)

CHAN_RE = re.compile(r"^chan_(\d+)$", re.IGNORECASE)
VIDEO_RE = re.compile(r"\.(mkv|mp4|mov|avi|webm|flv)$", re.IGNORECASE)
PAGE = os.path.join(HERE, "configure.html")
STATIC_JS = os.path.join(HERE, "web", "static.js")   # the change-over, for the preview
TOKEN_FILE = os.path.join(HERE, ".setup-token")      # --stay: the link stays the same
# while this runs: its sign-in, so the player lets signed-in browsers try
# out the picture versions (web_player.py is_tester; gone when this stops)
RUN_FILE = os.path.join(HERE, ".setup-run")
MAX_FONT = 32 << 20
MAX_SOUND = 16 << 20
# a channel another follows: "7" (numbered) or "~haru" (hidden)
_FOLLOW_RE = re.compile(r"^(\d{1,3}|~[A-Za-z0-9][A-Za-z0-9_-]{0,39})$")
# what a font file starts with: TrueType, OpenType (CFF), Apple TrueType
FONT_MAGIC = (b"\x00\x01\x00\x00", b"OTTO", b"true")
MAX_CHANNEL = 999


# ── paths ──────────────────────────────────────────────────────────────────
# never listed when browsing the whole computer: not files anyone keeps
# videos in, and some are huge or endless
SYSTEM_DIRS = {"/proc", "/sys", "/dev", "/run"}


class Library:
    def __init__(self, movies: str, extra: list[str], font_dirs: list[str] = (),
                 browse_all: bool = True, stay: bool = False):
        self.movies = os.path.realpath(movies)
        self.stay = stay                  # always on (--stay): no "Finish & close"
        self.font_dirs = [os.path.realpath(p) for p in font_dirs]
        self._other_fonts = None
        labels = {self.movies: "movies"}
        for p in extra:
            labels.setdefault(os.path.realpath(p), os.path.basename(
                os.path.realpath(p)) or p)
        if browse_all:
            labels.setdefault(os.path.realpath(os.path.expanduser("~")), "home")
            labels.setdefault("/", "whole computer")
        self.roots = list(labels)                     # unique, keep order
        self.labels = [labels[r] for r in self.roots]

    @staticmethod
    def _inside(path: str, root: str) -> bool:
        try:
            return os.path.commonpath([path, root]) == root
        except ValueError:
            return False

    def allowed(self, real: str) -> bool:
        return any(self._inside(real, r) for r in self.roots)

    def resolve(self, root: int, rel: str) -> str:
        """Library path → real path, or ValueError if outside the library."""
        if not (0 <= root < len(self.roots)):
            raise ValueError("unknown library folder")
        rel = rel.strip("/")
        if any(p in ("..",) for p in rel.split("/")):
            raise ValueError("bad path")
        real = os.path.realpath(os.path.join(self.roots[root], rel))
        if not self.allowed(real):
            raise ValueError("outside the library")
        return real

    def goto(self, path: str) -> tuple[int, str]:
        """A typed folder path → (root, rel) of the narrowest library folder
        holding it; a file's own folder."""
        real = os.path.realpath(os.path.expanduser(path.strip() or "~"))
        if os.path.isfile(real):
            real = os.path.dirname(real)
        if not os.path.isdir(real):
            raise ValueError(f"no such folder: {path}")
        best = None
        for i, r in enumerate(self.roots):
            if self._inside(real, r) and (best is None or
                                          len(r) > len(self.roots[best])):
                best = i
        if best is None:
            raise ValueError("outside the library")
        rel = os.path.relpath(real, self.roots[best])
        return best, "" if rel == "." else rel

    def locate(self, real: str) -> dict | None:
        """Real path → {root, rel} for the page, if inside the library."""
        for i, r in enumerate(self.roots):
            if self._inside(real, r):
                return {"root": i, "rel": os.path.relpath(real, r)}
        return None

    @property
    def fonts_dir(self) -> str:
        return os.path.join(self.movies, captions.FONT_DIR)

    def fonts(self) -> dict:
        """Fonts in movies/fonts, and others (--fonts folders, the system)
        that are copied in when chosen."""
        here = captions.scan_fonts([self.fonts_dir]) if os.path.isdir(self.fonts_dir) else []
        if self._other_fonts is None:
            dirs = [d for d in self.font_dirs + captions.system_font_dirs()
                    if os.path.isdir(d)]
            self._other_fonts = captions.scan_fonts(dirs)
        return {"folder": [{"file": os.path.basename(f["path"]), "name": f["name"]}
                           for f in here],
                "other": self._other_fonts}

    def font_file(self, folder: str, path: str) -> str:
        """A listed font's file, by its movies/fonts name or its path."""
        if folder:
            fp = os.path.join(self.fonts_dir, os.path.basename(folder))
            if captions.FONT_RE.search(fp) and os.path.isfile(fp):
                return fp
        elif path and os.path.realpath(path) in {f["path"] for f in self.fonts()["other"]}:
            return os.path.realpath(path)
        raise ValueError("no such font")

    def import_font(self, path: str) -> str:
        """Copy a listed font into movies/fonts; return its file name there."""
        real = os.path.realpath(path)
        if real not in {f["path"] for f in self.fonts()["other"]}:
            raise ValueError("that font is not in the list")
        os.makedirs(self.fonts_dir, exist_ok=True)
        base, ext = os.path.splitext(os.path.basename(real))
        name, n = base + ext, 2
        while True:
            dest = os.path.join(self.fonts_dir, name)
            if not os.path.exists(dest):
                shutil.copyfile(real, dest)
                return name
            if os.path.getsize(dest) == os.path.getsize(real):
                return name                        # already copied
            name, n = f"{base}-{n}{ext}", n + 1

    def add_font(self, name: str, data: bytes) -> str:
        """A font uploaded in the page → movies/fonts; its file name there."""
        base, ext = os.path.splitext(os.path.basename(name or ""))
        base = re.sub(r"[^A-Za-z0-9 ._()+-]+", "_", base).strip(" ._") or "font"
        if not captions.FONT_RE.search(ext) or len(data) < 12 or data[:4] not in FONT_MAGIC:
            raise ValueError("not a .ttf or .otf font file")
        os.makedirs(self.fonts_dir, exist_ok=True)
        ext, n, fname = ext.lower(), 2, base[:80] + ext.lower()
        while True:
            dest = os.path.join(self.fonts_dir, fname)
            if not os.path.exists(dest):
                tmp = dest + ".part"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, dest)
                return fname
            with open(dest, "rb") as f:
                if f.read() == data:
                    return fname                   # the same font again
            fname, n = f"{base[:80]}-{n}{ext}", n + 1

    def remove_font(self, fname: str) -> None:
        """Delete a font from movies/fonts (whatever used it gets the default)."""
        fp = os.path.join(self.fonts_dir, os.path.basename(fname or ""))
        if not (captions.FONT_RE.search(fp) and os.path.isfile(fp)):
            raise ValueError("no such font in movies/fonts")
        os.remove(fp)

    @property
    def sounds_dir(self) -> str:
        return os.path.join(self.movies, cards.CARD_SOUND_DIR)

    def sound_file(self, name: str) -> str:
        fp = os.path.join(self.sounds_dir, os.path.basename(name or ""))
        if not (cards.SOUND_RE.search(fp) and os.path.isfile(fp)):
            raise ValueError("no such sound in movies/sounds")
        return fp

    def add_sound(self, name: str, data: bytes) -> str:
        """A sound uploaded in the page → movies/sounds; its file name there."""
        base, ext = os.path.splitext(os.path.basename(name or ""))
        base = re.sub(r"[^A-Za-z0-9 ._()+-]+", "_", base).strip(" ._") or "sound"
        if not cards.SOUND_RE.search(ext) or len(data) < 16:
            raise ValueError("not a sound file (.mp3 .m4a .ogg .opus .wav .flac)")
        os.makedirs(self.sounds_dir, exist_ok=True)
        ext, n, fname = ext.lower(), 2, base[:80] + ext.lower()
        while True:
            dest = os.path.join(self.sounds_dir, fname)
            if not os.path.exists(dest):
                with open(dest + ".part", "wb") as f:
                    f.write(data)
                os.replace(dest + ".part", dest)
                return fname
            with open(dest, "rb") as f:
                if f.read() == data:
                    return fname
            fname, n = f"{base[:80]}-{n}{ext}", n + 1

    def remove_sound(self, name: str) -> None:
        os.remove(self.sound_file(name))

    def hidden_dirs(self) -> dict[str, str]:
        d = os.path.join(self.movies, HIDDEN_DIR)
        if not os.path.isdir(d):
            return {}
        return {e.name: e.path for e in os.scandir(d)
                if HIDDEN_RE.match(e.name) and e.is_dir(follow_symlinks=False)}

    def chan_dirs(self) -> dict[int, str]:
        out = {}
        for ent in os.scandir(self.movies):
            m = CHAN_RE.match(ent.name)
            if m and ent.is_dir(follow_symlinks=False):
                out.setdefault(int(m.group(1)), ent.path)
        return out


def _videos(d: str):
    """What a channel folder plays: videos and folders (links or real),
    as (name, path), in play order.  Real folders without videos (e.g. a
    subs/ folder) are not entries."""
    for name in natural_sorted(os.listdir(d)):
        if name.startswith("."):
            continue
        fp = os.path.join(d, name)
        if VIDEO_RE.search(name):
            yield name, fp
        elif os.path.isdir(fp) and (os.path.islink(fp) or channel_videos(fp)):
            yield name, fp
        elif os.path.islink(fp) and not os.path.exists(fp) \
                and not CARD_RE.search(name):
            yield name, fp                     # a folder link whose target is gone


# ── state / listing ────────────────────────────────────────────────────────
def _real(memo: dict | None, fp: str) -> str:
    """os.path.realpath, remembered for one state() (each costs a stat per
    folder of the path, and state() asks for thousands, many twice)."""
    if memo is None:
        return os.path.realpath(fp)
    r = memo.get(fp)
    if r is None:
        r = memo[fp] = os.path.realpath(fp)
    return r


def _items(lib: Library, d: str, memo: dict | None = None) -> list[dict]:
    items = []
    cp = copies(lib.movies)            # originals deleted, copies kept
    for name, fp in _videos(d):
        link = os.path.islink(fp)
        real = _real(memo, fp)
        is_dir = os.path.isdir(real) or real in cp.kids
        ok = os.path.isdir(real) or os.path.isfile(real)
        kind = "file" if not link else "link" if ok else \
            "copies" if real in cp.gone or real in cp.kids else "broken"
        item = {
            "name": name,
            "kind": kind,
            "real": real,
            "src": lib.locate(real),
            "subs": not is_dir and kind != "broken" and captions.find_srt(fp, real) is not None,
        }
        if is_dir:
            item["dir"] = True
            item["count"] = len(channel_videos(real, lib.movies))
        elif kind == "copies" and cp.files.get(real):
            item["copy"] = os.path.realpath(cp.files[real][0])   # what plays instead
        items.append(item)
    return items


def _file_words(lib: Library, site_st: dict | None = None, settings: dict | None = None,
                memo: dict | None = None) -> dict:
    """The names and marker numbers in the channels' file names (for the
    names-and-phrases tables), and every channel's videos with theirs (its
    metadata block and preview)."""
    site = normalize_file_text((site_st or _site(lib)).get("file_text"))
    who: dict[str, str] = {}
    markers: set[str] = set()
    chans = {}
    dirs = {**{str(k): d for k, d in lib.chan_dirs().items()},
            **{"~" + k: d for k, d in lib.hidden_dirs().items()}}
    for key, d in dirs.items():
        meta = (settings[key] if settings and key in settings else _settings(lib, d))["meta"]
        names = meta_table(site, meta)["names"]
        out = chans.setdefault(key, [])
        for rel in channel_videos(d, lib.movies):
            fp = os.path.join(d, rel)
            real = _real(memo, fp)
            w = file_words(fp, names, real)
            if len(out) < 5000:
                out.append({**w, "file": os.path.basename(real)})     # video_key(fp)
            if w["who"]:
                who.setdefault(w["who"].lower(), w["who"])
            if w["marker"]:
                markers.add(w["marker"])
    return {"channels": chans, "who": natural_sorted(who.values()),
            "markers": sorted(markers, key=int), "help": FILE_TEXT_HELP}


def state(lib: Library) -> dict:
    site = _site(lib)                     # read once (each channel's settings use it)
    names = _template_names(lib, site)
    chan_dirs, hidden_dirs = lib.chan_dirs(), lib.hidden_dirs()
    memo: dict = {}                       # realpath, shared by _file_words and _items
    settings = {**{str(ch): _settings(lib, d, site, names) for ch, d in chan_dirs.items()},
                **{"~" + name: _settings(lib, d, site, names) for name, d in hidden_dirs.items()}}
    return {
        "file_words": _file_words(lib, site, settings, memo),   # for the names and phrases table
        "guide_spans": list(GUIDE_SPANS),
        "movies": lib.movies,
        "roots": [{"id": i, "path": r, "label": lib.labels[i]}
                  for i, r in enumerate(lib.roots)],
        # empty chan_NN folders (bootstrap.sh makes 57) are not channels
        # (a channel that follows another has no videos of its own)
        "channels": {str(ch): items for ch, d in sorted(chan_dirs.items())
                     if (items := _items(lib, d, memo)) or _follows(d)},
        "hidden": {name: _items(lib, d, memo)
                   for name, d in sorted(hidden_dirs.items())},
        "site": site,
        "channel_presets": _page_presets(lib, site),
        "renders": renders(lib),          # copies there are, for "best picture"
        "transition_default": TRANSITION_DEFAULT,
        "title_default": TITLE_DEFAULT, "title_pos": TITLE_POS,
        "card_templates": _card_templates(site),   # the cards between videos
        "card_builtin": [cards.normalize_template(t, TITLE_POS) for t in cards.BUILTIN],
        "card_words": cards.CARD_WORDS,
        "card_text_default": cards.TEXT_DEFAULT, "card_default": cards.TEMPLATE_DEFAULT,
        "card_rules_default": cards.RULES_DEFAULT,
        "sounds": cards.sounds(lib.movies),
        "words_font": {"name": captions.WORDS_FONT_NAME,
                       "found": bool(captions.words_font(lib.movies)),
                       "color": captions.WORDS_COLOR, "outline": captions.WORDS_OUTLINE},
        "stay": lib.stay,
        "player_port": int(getattr(config, "WEB_PORT", 8080)),
        "copies_only": sum(1 for r in copies(lib.movies).gone if lib.allowed(r)),
        "settings": settings,
    }


# the remote key (web_player.py /action?…&to=<screen>&key=…): 12–64 safe characters
_REMOTE_KEY = re.compile(r"^[A-Za-z0-9_-]{12,64}$")

# a channel group's member: "7" (numbered) or "~haru" (hidden)
_GROUP_KEY = re.compile(r"^(\d{1,3}|~[A-Za-z0-9][A-Za-z0-9_-]{0,39})$")


from channel_manager import normalize_max_quality, normalize_pages, normalize_number  # noqa: E402
from ordering import WEB_DIR, copy_path            # noqa: E402


def renders(lib: Library) -> dict:
    """The picture versions there are: how many videos have each copy
    (utilities/web_copies.py), and how many originals are gone."""
    cp = copies(lib.movies)
    count: dict[str, int] = {}
    for ent in cp.entry.values():
        for rung, e in (ent.get("rungs") or {}).items():
            fp = copy_path(lib.movies, e.get("file")) if isinstance(e, dict) else None
            if fp and str(rung).isdigit() and os.path.isfile(fp):
                count[str(rung)] = count.get(str(rung), 0) + 1
    return {"rungs": [{"name": r, "videos": n} for r, n in sorted(count.items(), key=lambda x: -int(x[0]))],
            "with_copies": len(cp.entry), "originals_gone": len(cp.gone)}


def _follows(d: str) -> str:
    """The channel folder *d* follows ("" = none)."""
    try:
        with open(os.path.join(d, SETTINGS_FILE), encoding="utf-8") as f:
            v = json.load(f).get("follow")
    except (OSError, ValueError, AttributeError):
        return ""
    return str(v) if isinstance(v, (str, int)) and _FOLLOW_RE.match(str(v)) else ""


def _card_templates(site: dict) -> list:
    """Every card template for the page: the ready-made ones (marked
    "builtin", "changed" when you have your own version), then yours."""
    mine = {t["name"] for t in (cards.normalize_template(x, TITLE_POS)
                                for x in site.get("card_templates") or [])
            if t}
    return [{**t, "builtin": n in cards.BUILTIN_NAMES,
             "changed": n in cards.BUILTIN_NAMES and n in mine}
            for n, t in cards.templates(site, TITLE_POS).items()]


def _template_names(lib: Library, site: dict | None = None) -> set:
    return set(cards.templates(site or _site(lib), TITLE_POS))


def _meta_presets(ps) -> list:
    """Saved metadata blocks (names and phrases) to apply to channels."""
    out = []
    for p in (ps if isinstance(ps, list) else [])[:50]:
        if isinstance(p, dict) and str(p.get("name", "")).strip():
            m = normalize_file_text(p)
            out.append({"name": str(p["name"]).strip()[:40], **m})
    return out


def _title_look(t: dict) -> dict:
    """A title's look for a preset: without its own words and on/off."""
    return {k: v for k, v in t.items() if k not in ("text", "on", "under")}


def _site(lib: Library) -> dict:
    """Site-wide settings, movies/pytv.json."""
    try:
        with open(os.path.join(lib.movies, GLOBAL_SETTINGS), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    st = st if isinstance(st, dict) else {}
    st.setdefault("captions_default", bool(getattr(config, "CAPTIONS_DEFAULT", True)))
    st.setdefault("pause_cards", bool(getattr(config, "PAUSE_CARDS", True)))
    st["transition"] = normalize_transition(st.get("transition"))
    st["screen"] = normalize_screen(st.get("screen"))
    st["pages"] = normalize_pages(st.get("pages"))
    st["caption_style"] = normalize_caption_style(st.get("caption_style"))
    st["max_quality"] = normalize_max_quality(st.get("max_quality"))
    st["file_text"] = normalize_file_text(st.get("file_text"))
    st["guide"] = normalize_guide(st.get("guide"))
    st["today"] = normalize_guide(st.get("today"), TODAY_DEFAULT)
    st["start"] = normalize_start(st.get("start"))
    st["meta_presets"] = _meta_presets(st.get("meta_presets"))
    tp = st.get("card_templates")
    st["card_templates"] = [t for t in (cards.normalize_template(x, TITLE_POS) for x in
                                        (tp if isinstance(tp, list) else [])[:cards.MAX_TEMPLATES]) if t]
    for t in st["card_templates"]:                  # font gone from movies/fonts: default
        for x in t["texts"]:
            if x["font"] and not os.path.isfile(os.path.join(lib.fonts_dir, x["font"])):
                x["font"] = None
    rk = st.get("remote_key")                 # lets TV / IR remotes steer a screen
    st["remote_key"] = rk if isinstance(rk, str) and _REMOTE_KEY.match(rk) else ""
    presets = st.get("badge_presets")
    st["badge_presets"] = [
        {"name": str(p["name"])[:40], "style": normalize_badge(p.get("style"))}
        for p in (presets if isinstance(presets, list) else [])
        if isinstance(p, dict) and isinstance(p.get("name"), str)]
    groups = st.get("groups")
    st["groups"] = [
        {"name": str(g["name"])[:40],
         "members": [m for m in g.get("members", []) if isinstance(m, str) and _GROUP_KEY.match(m)]}
        for g in (groups if isinstance(groups, list) else [])
        if isinstance(g, dict) and isinstance(g.get("name"), str)]
    presets = st.get("title_presets")
    st["title_presets"] = [
        {"name": str(p["name"])[:40], "style": _title_look(normalize_title(p.get("style")))}
        for p in (presets if isinstance(presets, list) else [])
        if isinstance(p, dict) and isinstance(p.get("name"), str)]
    for p in st["badge_presets"] + st["title_presets"]:   # font gone from movies/fonts: default
        f = p["style"]["font"]
        if f and not os.path.isfile(os.path.join(lib.fonts_dir, f)):
            p["style"]["font"] = None
    presets = st.get("channel_presets")
    st["channel_presets"] = [
        {"name": str(p["name"])[:40], "settings": _stored_preset(lib, p.get("settings"))}
        for p in (presets if isinstance(presets, list) else [])
        if isinstance(p, dict) and isinstance(p.get("name"), str)]
    return st


def _stored_preset(lib: Library, s) -> dict:
    """A channel preset as kept in pytv.json: everything a channel has but
    its videos and its name.  Fonts or a card image that are gone fall
    back to the default."""
    s = s if isinstance(s, dict) else {}
    font = lambda f: f if isinstance(f, str) and os.path.isfile(  # noqa: E731
        os.path.join(lib.fonts_dir, os.path.basename(f))) else None
    cap = s.get("captions") if isinstance(s.get("captions"), dict) else {}
    try:
        size = round(min(20.0, max(1.0, float(cap.get("size", captions.DEFAULT_SIZE)))), 2)
    except (TypeError, ValueError):
        size = captions.DEFAULT_SIZE
    badge = normalize_badge(s.get("badge"))
    badge["font"] = font(badge["font"])
    title = normalize_title(s.get("title"))
    title["font"] = font(title["font"])
    card = s.get("card")
    card = card if isinstance(card, str) and CARD_RE.search(card) and os.path.isfile(card) else None
    rules = s.get("cards") if isinstance(s.get("cards"), dict) else \
        cards.channel_rules({"up_next": s.get("up_next", True)}, True)
    return {"cards": cards.normalize_rules(rules), "card": card,
            "captions": {"on": bool(cap.get("on", True)), "size": size,
                         "font": font(cap.get("font"))},
            "badge": badge, "title": title,
            "meta": normalize_file_text(s.get("meta")),  # its names, phrases
            "transition": normalize_transition(s["transition"])
            if isinstance(s.get("transition"), dict) else None}


def _page_presets(lib: Library, site: dict) -> list:
    """Channel presets for the page: the card as the page shows a card."""
    out = []
    for p in site["channel_presets"]:
        s = dict(p["settings"])
        real = s["card"]
        s["card"] = {"name": os.path.basename(real), "real": real,
                     "src": lib.locate(real)} if real and lib.locate(real) else None
        out.append({"name": p["name"], "settings": s})
    return out


def _write_site(lib: Library, new: dict) -> None:
    st = _site(lib)
    for k in ("captions_default", "pause_cards"):
        if k in new:
            st[k] = bool(new[k])
    if isinstance(new.get("card_templates"), list):    # the cards between videos
        out, seen = [], set()
        for t in new["card_templates"][:cards.MAX_TEMPLATES]:
            if not isinstance(t, dict):
                continue
            texts = [{**x, "font": _font_choice(lib, x.get("font"))
                      if isinstance(x.get("font"), dict) else x.get("font")}
                     for x in (t.get("texts") or []) if isinstance(x, dict)]
            n = cards.normalize_template({**t, "texts": texts}, TITLE_POS)
            if n and n["name"] not in seen:
                seen.add(n["name"])
                out.append(n)
        st["card_templates"] = out
    if isinstance(new.get("transition"), dict):        # change-over between channels
        st["transition"] = normalize_transition(new["transition"])
    if isinstance(new.get("screen"), dict):            # shape of the picture
        st["screen"] = normalize_screen(new["screen"])
    if isinstance(new.get("caption_style"), dict):     # captions' colour, outline
        st["caption_style"] = normalize_caption_style(new["caption_style"])
    if isinstance(new.get("max_quality"), str):        # best picture viewers get
        st["max_quality"] = normalize_max_quality(new["max_quality"])
    if isinstance(new.get("file_text"), dict):         # real names, markers' phrases
        st["file_text"] = normalize_file_text(new["file_text"])
    if isinstance(new.get("guide"), dict):             # the guide channel
        g = new["guide"]
        st["guide"] = normalize_guide({**g, "font": _font_choice(lib, g.get("font"))})
    if isinstance(new.get("today"), dict):             # the day's guide channel
        g = new["today"]
        st["today"] = normalize_guide({**g, "font": _font_choice(lib, g.get("font"))}, TODAY_DEFAULT)
    if isinstance(new.get("pages"), list):             # web page channels (browser player)
        st["pages"] = normalize_pages(new["pages"])
    if isinstance(new.get("start"), dict):             # the player's start screen
        s = new["start"]
        st["start"] = normalize_start({**s, "font": _font_choice(lib, s.get("font"))})
    if isinstance(new.get("meta_presets"), list):      # saved metadata blocks
        st["meta_presets"] = _meta_presets(new["meta_presets"])
    if isinstance(new.get("remote_key"), str):         # "" = remotes off
        rk = new["remote_key"].strip()
        st["remote_key"] = rk if _REMOTE_KEY.match(rk) else ""
    if isinstance(new.get("badge_presets"), list):     # your saved badge looks
        out = []
        for p in new["badge_presets"][:30]:
            if not (isinstance(p, dict) and str(p.get("name", "")).strip()):
                continue
            style = p.get("style") if isinstance(p.get("style"), dict) else {}
            style = normalize_badge({**style, "font": _font_choice(lib, style.get("font"))})
            style.pop("text", None)
            out.append({"name": str(p["name"]).strip()[:40], "style": style})
        st["badge_presets"] = out
    if isinstance(new.get("channel_presets"), list):   # whole channels' looks
        out = []
        for p in new["channel_presets"][:30]:
            if not (isinstance(p, dict) and str(p.get("name", "")).strip()):
                continue
            s = p.get("settings") if isinstance(p.get("settings"), dict) else {}
            card = s.get("card")
            real = None
            if isinstance(card, dict) and "root" in card:
                real = lib.resolve(int(card["root"]), str(card["rel"]))
            cap = s.get("captions") if isinstance(s.get("captions"), dict) else {}
            b = s.get("badge") if isinstance(s.get("badge"), dict) else {}
            t = s.get("title") if isinstance(s.get("title"), dict) else {}
            out.append({"name": str(p["name"]).strip()[:40], "settings": _stored_preset(lib, {
                "cards": s.get("cards"), "card": real,
                "captions": {**cap, "font": _font_choice(lib, cap.get("font"))},
                "badge": {**b, "font": _font_choice(lib, b.get("font"))},
                "title": {**t, "font": _font_choice(lib, t.get("font"))},
                "transition": s.get("transition"), "meta": s.get("meta")})})
        st["channel_presets"] = out
    if isinstance(new.get("title_presets"), list):     # your saved title looks
        out = []
        for p in new["title_presets"][:30]:
            if not (isinstance(p, dict) and str(p.get("name", "")).strip()):
                continue
            style = p.get("style") if isinstance(p.get("style"), dict) else {}
            style = normalize_title({**style, "font": _font_choice(lib, style.get("font"))})
            out.append({"name": str(p["name"]).strip()[:40], "style": _title_look(style)})
        st["title_presets"] = out
    if isinstance(new.get("groups"), list):            # your channel groups
        st["groups"] = [
            {"name": str(g["name"]).strip()[:40],
             "members": list(dict.fromkeys(
                 m for m in g.get("members", []) if isinstance(m, str) and _GROUP_KEY.match(m)))}
            for g in new["groups"][:50]
            if isinstance(g, dict) and str(g.get("name", "")).strip()]
    with open(os.path.join(lib.movies, GLOBAL_SETTINGS), "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2)


def _settings(lib: Library, d: str, site: dict | None = None,
              names: set | None = None) -> dict:
    """A channel folder's channel.json, with its card resolved.  *site*,
    *names*: _site() and _template_names(), when the caller has them (state()
    reads every channel: pytv.json once, not twice per channel)."""
    try:
        with open(os.path.join(d, SETTINGS_FILE), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    card = None
    name = st.get("card")
    if isinstance(name, str) and CARD_RE.search(name):
        fp = os.path.join(d, os.path.basename(name))
        real = os.path.realpath(fp)
        if os.path.isfile(real):
            card = {"name": os.path.basename(name), "real": real,
                    "src": lib.locate(real)}
    cap = st.get("captions") if isinstance(st.get("captions"), dict) else {}
    font = cap.get("font")
    if not (isinstance(font, str) and os.path.isfile(
            os.path.join(lib.fonts_dir, os.path.basename(font)))):
        font = None
    try:
        size = min(20.0, max(1.0, float(cap.get("size", captions.DEFAULT_SIZE))))
    except (TypeError, ValueError):
        size = captions.DEFAULT_SIZE
    badge = normalize_badge(st.get("badge"))
    if badge["font"] and not os.path.isfile(os.path.join(lib.fonts_dir, badge["font"])):
        badge["font"] = None
    title = normalize_title(st.get("title"))
    if title["font"] and not os.path.isfile(os.path.join(lib.fonts_dir, title["font"])):
        title["font"] = None
    name = st.get("name").strip()[:40] if isinstance(st.get("name"), str) else ""
    trans = normalize_transition(st["transition"]) if isinstance(st.get("transition"), dict) else None
    site = site or _site(lib)
    rules = cards.channel_rules(st, bool(site["pause_cards"]),
                                _template_names(lib, site) if names is None else names)
    return {"cards": rules, "follow": _follows(d), "card": card,
            "captions": {"on": bool(cap.get("on", True)), "font": font,
                         "size": size},
            "badge": badge, "title": title, "name": name, "transition": trans,
            "meta": normalize_meta(st.get("meta")), "shift": normalize_shift(st.get("shift")),
            "number": normalize_number(st.get("number"))}   # a hidden channel's number


def _font_choice(lib: Library, font) -> str | None:
    """A font picked in the page → its file name in movies/fonts (a system
    or --fonts font is copied in first)."""
    if isinstance(font, dict) and font.get("folder"):
        name = os.path.basename(str(font["folder"]))
        if not os.path.isfile(os.path.join(lib.fonts_dir, name)):
            raise ValueError(f"font {name} is not in {lib.fonts_dir}")
        return name
    if isinstance(font, dict) and font.get("path"):
        return lib.import_font(str(font["path"]))
    return None


def _badge_settings(lib: Library, b) -> dict:
    """Badge part of channel.json: only what differs from the default."""
    if not isinstance(b, dict):
        return {}
    font = _font_choice(lib, b.get("font"))
    full = normalize_badge({**b, "font": font})
    return {k: v for k, v in full.items() if v != BADGE_DEFAULT[k]}


def _title_settings(lib: Library, t) -> dict:
    """Title part of channel.json: only what differs from the default."""
    if not isinstance(t, dict):
        return {}
    font = _font_choice(lib, t.get("font"))
    full = normalize_title({**t, "font": font})
    return {k: v for k, v in full.items() if v != TITLE_DEFAULT[k]}


def _caption_settings(lib: Library, cap: dict) -> dict:
    """Captions part of channel.json ({} = defaults).  A font chosen from
    the system or a --fonts folder is copied into movies/fonts first, so
    every machine and browser gets the same file."""
    out: dict = {}
    if not cap.get("on", True):
        out["on"] = False
    try:
        size = round(min(20.0, max(1.0, float(cap.get("size", captions.DEFAULT_SIZE)))), 2)
    except (TypeError, ValueError):
        size = captions.DEFAULT_SIZE
    if size != captions.DEFAULT_SIZE:
        out["size"] = size
    font = _font_choice(lib, cap.get("font"))
    if font:
        out["font"] = font
    return out


def _write_settings(lib: Library, d: str, st: dict) -> None:
    """Write channel.json and the card link for folder *d*.

    st = {"cards": rules, "card": None | {"keep": name} | {"root", "rel"}, …}
    A channel that follows another ("follow") keeps only that, its shift
    and its name."""
    sf = os.path.join(d, SETTINGS_FILE)
    follow = str(st.get("follow") or "")
    if follow:
        if not _FOLLOW_RE.match(follow):
            raise ValueError(f"can't follow channel {follow!r}")
        for n in os.listdir(d):                    # its looks are the source's
            if CARD_RE.search(n) and os.path.islink(os.path.join(d, n)):
                os.remove(os.path.join(d, n))
        data = {"follow": follow, "shift": normalize_shift(st.get("shift"))}
        chname = str(st.get("name") or "").replace("\n", " ").strip()[:40]
        if chname:
            data["name"] = chname
        if _hidden_folder(lib, d) and normalize_number(st.get("number")) is not None:
            data["number"] = normalize_number(st.get("number"))
        with open(sf, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return
    old = _settings(lib, d)
    card = st.get("card")
    name = None
    if card and "keep" in card:
        name = old["card"]["name"] if old["card"] else None
    elif card:
        real = lib.resolve(int(card["root"]), str(card["rel"]))
        if not (os.path.isfile(real) and CARD_RE.search(real)):
            raise ValueError(f"not a card image: {card['rel']}")
        name = "card" + os.path.splitext(real)[1].lower()
    # drop the old card link if it is replaced or removed (real files stay)
    if old["card"] and old["card"]["name"] != name or card and "keep" not in card:
        fp = os.path.join(d, old["card"]["name"]) if old["card"] else None
        if fp and os.path.islink(fp):
            os.remove(fp)
    if card and "keep" not in card:
        fp = os.path.join(d, name)
        if os.path.lexists(fp):
            if not os.path.islink(fp):
                raise ValueError(f"{fp} is a real file – move it first")
            os.remove(fp)
        os.symlink(_link_target(lib, real, d), fp)
    names = _template_names(lib)
    rules = cards.normalize_rules(st["cards"], names) if isinstance(st.get("cards"), dict) \
        else cards.channel_rules({"up_next": st.get("up_next", True)}, True, names)
    # the default rules need no "cards" – unless the site has pause cards off
    if rules == cards.RULES_DEFAULT and _site(lib)["pause_cards"]:
        rules = None
    cap = _caption_settings(lib, st.get("captions") or {})
    badge = _badge_settings(lib, st.get("badge"))
    title = _title_settings(lib, st.get("title"))
    chname = str(st.get("name") or "").replace("\n", " ").strip()[:40]
    trans = normalize_transition(st["transition"]) if isinstance(st.get("transition"), dict) else None
    meta = normalize_meta(st.get("meta"))
    meta = {k: v for k, v in meta.items() if v}          # only what it has
    shift = normalize_shift(st.get("shift"))
    number = normalize_number(st.get("number")) if _hidden_folder(lib, d) else None
    if (not rules and not name and not cap and not badge and not title and not chname
            and not trans and not meta and not shift and number is None):
        if os.path.isfile(sf):
            os.remove(sf)                          # defaults: no file needed
        return
    data = {}
    if rules:
        data["cards"] = rules
    if name:
        data["card"] = name
    if cap:
        data["captions"] = cap
    if badge:
        data["badge"] = badge
    if title:
        data["title"] = title
    if chname:
        data["name"] = chname
    if trans:
        data["transition"] = trans
    if meta:
        data["meta"] = meta
    if shift:
        data["shift"] = shift
    if number is not None:
        data["number"] = number        # a hidden channel's: where viewers who opened it find it
    with open(sf, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def _relink(old: str, new: str) -> None:
    """The relative links of a channel folder moved from *old* to *new*
    (another depth): pointed at the same files again."""
    for n in os.listdir(new):
        fp = os.path.join(new, n)
        if not os.path.islink(fp):
            continue
        t = os.readlink(fp)
        if os.path.isabs(t):
            continue
        real = os.path.normpath(os.path.join(old, t))
        os.remove(fp)
        os.symlink(os.path.relpath(real, new), fp)


def _hidden_folder(lib: Library, d: str) -> bool:
    """Is *d* a hidden channel's folder (movies/hidden/<name>)?"""
    return os.path.dirname(os.path.realpath(d)) == os.path.realpath(os.path.join(lib.movies, HIDDEN_DIR))


def _video_info(name: str, real: str) -> dict:
    return {"name": name, "real": real, "size": os.path.getsize(real),
            "faststart": is_faststart(real),
            "subs": captions.find_srt(real) is not None}


# ── deleted originals that live on as copies (utilities/web_copies.py) ─────
# They stay where they were, for the page: listed in their old folder
# (a folder whose videos were all deleted too), found by Find, offered by
# "copies only" – and they can be put in channels again (the link points at
# the original's place; the players play the copy).
def _gone_info(lib: Library, real: str) -> dict:
    cp = copies(lib.movies)
    have = cp.files.get(real) or []
    return {"name": os.path.basename(real), "real": real,
            "size": os.path.getsize(have[0]) if have else 0,
            "faststart": True, "copy": True,
            "subs": copy_srt(real, lib.movies) is not None}


def _is_gone(lib: Library, real: str) -> bool:
    """A deleted original with copies, or a deleted folder that held some."""
    cp = copies(lib.movies)
    return real in cp.gone or real in cp.kids and not os.path.exists(real)


def gone_list(lib: Library) -> dict:
    """Every deleted original that has copies, as Find results, from the
    narrowest library folder that holds them all."""
    cp = copies(lib.movies)
    reals = sorted(r for r in cp.gone if lib.allowed(r))
    if not reals:
        return {"root": 0, "path": "", "q": "copies only", "videos": [],
                "images": [], "more": False, "gone": True}
    top = os.path.dirname(os.path.commonpath(reals)) if len(reals) == 1 \
        else os.path.commonpath(reals)
    while not os.path.isdir(top) and os.path.dirname(top) != top:
        top = os.path.dirname(top)
    loc = lib.locate(top) or {"root": 0, "rel": ""}
    root, base = loc["root"], "" if loc["rel"] == "." else loc["rel"]
    found = []
    for r in reals:
        where = os.path.relpath(os.path.dirname(r), top)
        found.append({**_gone_info(lib, r), "folder": "" if where == "." else where,
                      "rel": "/".join(p for p in (base, os.path.relpath(r, top)) if p)})
    found.sort(key=lambda v: (natural_key(v["name"]), natural_key(v["folder"])))
    return {"root": root, "path": base, "q": "copies only", "videos": found,
            "images": [], "more": False, "gone": True}


FIND_MAX = 2000                     # results; a whole disk can hold many more


def name_matcher(q: str):
    """Case-blind match of *q* anywhere in a file name; * is any text.  A
    number in *q* matches only that number: "Marker 2" finds "Marker 2.mov"
    but not "Marker 20.mov", "01_haru" not "101_haru"."""
    q = q.strip()
    if not q:
        raise ValueError("type part of a name to find")
    pat = ".*".join(re.escape(p) for p in q.split("*"))
    if q[0].isdigit():
        pat = r"(?<!\d)" + pat
    if q[-1].isdigit():
        pat += r"(?!\d)"
    return re.compile(pat, re.IGNORECASE).search


def copies_dir(lib: Library) -> str | None:
    """The real folder of the copies utilities/web_copies.py makes
    (movies/.web leads there), if there are any."""
    d = os.path.join(lib.movies, WEB_DIR)
    return os.path.realpath(d) if os.path.isdir(d) else None


def _in_dir(real: str, d: str | None) -> bool:
    return bool(d) and (real == d or real.startswith(d + os.sep))


def mark_copies(lib: Library, out: dict) -> dict:
    """A folder listing, with the copies' folder and the copies in it
    saying what they are: "dcopies" (its folders that hold copies),
    "in_copies" (this folder is one) and, for each copy, "copy_of" (its
    original) and "gone" (that original is deleted)."""
    cdir = copies_dir(lib)
    here = os.path.realpath(os.path.join(lib.roots[out["root"]], out["path"]))
    out["in_copies"] = _in_dir(here, cdir)
    out["dcopies"] = [n for n in out["dirs"] if _in_dir(out["dreal"].get(n, ""), cdir)]
    if cdir and any(_in_dir(v["real"], cdir) for v in out["videos"]):
        orig_of = {os.path.realpath(k): v for k, v in copies(lib.movies).orig_of.items()}
        for i, v in enumerate(out["videos"]):
            if _in_dir(v["real"], cdir):
                o = orig_of.get(v["real"], "")
                out["videos"][i] = {"name": v["name"], "real": v["real"], "size": v["size"],
                                    "copy_of": o, "gone": bool(o) and not os.path.lexists(o)}
    if here == os.path.realpath(lib.movies):
        # the copies' folder, wherever it is, shown at the top of movies/
        if cdir and not out["dcopies"]:
            try:
                r, p = lib.goto(cdir)
                out["copies_at"] = {"path": cdir, "root": r, "rel": p}
            except ValueError:                  # outside what the page may browse
                out["copies_at"] = {"path": cdir}
        # movies/ folders that are no videos: nothing to add from them
        out["dplain"] = {n: what for n, what in (
            (os.path.basename(lib.fonts_dir), "fonts for captions, badges and titles (Look & fonts tab)"),
            (HIDDEN_DIR, "the hidden channels' folders (they are on the right)"))
            if n in out["dirs"]}
    return out


def find(lib: Library, root: int, rel: str, q: str) -> dict:
    """Videos (and card images) whose names match *q*, in this folder and
    every folder below, in natural order of name (then folder)."""
    match = name_matcher(q)
    top = lib.resolve(root, rel)
    if not os.path.isdir(top):
        raise ValueError("not a folder")
    found, imgs, seen, more = [], [], set(), False
    stack, cdir = [top], copies_dir(lib)
    while stack and not more:
        d = stack.pop()
        real_d = os.path.realpath(d)
        if real_d in seen or real_d in SYSTEM_DIRS or _in_dir(real_d, cdir):
            continue            # (copies are found by their originals)
        seen.add(real_d)
        try:
            ents = list(os.scandir(d))
        except OSError:
            continue
        for ent in ents:
            if ent.name.startswith("."):
                continue
            try:
                if ent.is_dir():
                    stack.append(ent.path)
                    continue
            except OSError:
                continue
            is_vid, is_img = VIDEO_RE.search(ent.name), CARD_RE.search(ent.name)
            if (is_vid or is_img) and match(ent.name):
                real = os.path.realpath(ent.path)
                if not (os.path.isfile(real) and lib.allowed(real)):
                    continue
                if len(found) + len(imgs) >= FIND_MAX:
                    more = True
                    break
                where = os.path.relpath(d, top)
                where = "" if where == "." else where
                if is_vid:
                    found.append({**_video_info(ent.name, real), "folder": where})
                else:      # images, for pause cards
                    imgs.append({"name": ent.name, "real": real, "folder": where,
                                 "size": os.path.getsize(real)})
    have = {v["real"] for v in found}
    for real in copies(lib.movies).gone:              # deleted, copies kept
        if real not in have and Library._inside(real, top) and lib.allowed(real) \
                and VIDEO_RE.search(real) and match(os.path.basename(real)) and not more:
            where = os.path.relpath(os.path.dirname(real), top)
            found.append({**_gone_info(lib, real), "folder": "" if where == "." else where})
    for lst in (found, imgs):
        lst.sort(key=lambda v: (natural_key(v["name"]), natural_key(v["folder"])))
    base = os.path.relpath(top, lib.roots[root])
    base = "" if base == "." else base
    for v in found + imgs:   # library path of each result, for adding
        v["rel"] = "/".join(p for p in (base, v["folder"], v["name"]) if p)
    return {"root": root, "path": base, "q": q, "videos": found,
            "images": imgs, "more": more}


def tree(lib: Library, root: int, rel: str) -> dict:
    """The videos in each sub-folder of a folder (one level), for grouping."""
    d = lib.resolve(root, rel)
    cp = copies(lib.movies)
    folders = []
    names = set(os.listdir(d)) if os.path.isdir(d) else set()
    for name in sorted(names | cp.kids.get(d, set()), key=natural_key):
        real_dir = os.path.realpath(os.path.join(d, name))
        if name.startswith(".") or real_dir in SYSTEM_DIRS or not lib.allowed(real_dir) \
                or not (os.path.isdir(real_dir) or real_dir in cp.kids):
            continue
        vids = []
        inner = set(os.listdir(real_dir)) if os.path.isdir(real_dir) else set()
        for vname in sorted(inner | cp.kids.get(real_dir, set()), key=natural_key):
            real = os.path.realpath(os.path.join(real_dir, vname))
            if not VIDEO_RE.search(vname) or vname.startswith(".") or not lib.allowed(real):
                continue
            if os.path.isfile(real):
                vids.append(_video_info(vname, real))
            elif real in cp.gone:
                vids.append(_gone_info(lib, real))
        if vids:
            folders.append({"name": name, "videos": vids})
    if not lib._inside(d, lib.roots[root]):     # a link led elsewhere
        root = lib.goto(d)[0]
    rel = os.path.relpath(d, lib.roots[root])
    cdir = copies_dir(lib)            # (copies are found by their originals)
    folders = [f for f in folders if not _in_dir(os.path.realpath(os.path.join(d, f["name"])), cdir)]
    return {"root": root, "path": "" if rel == "." else rel, "folders": folders}


def listing(lib: Library, root: int, rel: str) -> dict:
    d = lib.resolve(root, rel)
    cp = copies(lib.movies)
    if not (os.path.isdir(d) or d in cp.kids):
        raise ValueError("not a folder")
    dirs, dreal, vids, imgs = [], {}, [], []
    for ent in sorted(os.scandir(d) if os.path.isdir(d) else [], key=lambda e: natural_key(e.name)):
        if ent.name.startswith("."):
            continue
        real = os.path.realpath(ent.path)
        if not lib.allowed(real) or real in SYSTEM_DIRS:
            continue
        try:
            is_dir = os.path.isdir(real)
        except OSError:
            continue
        if is_dir:
            # bootstrap.sh's empty chan_NN folders are nothing to pick from
            if d == lib.movies and CHAN_RE.match(ent.name) and not any(
                    not n.startswith(".") for n in os.listdir(real)):
                continue
            dirs.append(ent.name)
            dreal[ent.name] = real
        elif VIDEO_RE.search(ent.name) and os.path.isfile(real):
            vids.append(_video_info(ent.name, real))
        elif CARD_RE.search(ent.name) and os.path.isfile(real):
            imgs.append({"name": ent.name, "real": real,
                         "size": os.path.getsize(real)})
    gone_dirs = []
    for name in sorted(cp.kids.get(d, set()), key=natural_key):   # deleted, copies kept
        real = os.path.join(d, name)
        if name.startswith(".") or os.path.lexists(real) or not lib.allowed(real):
            continue
        if real in cp.gone and VIDEO_RE.search(name):
            vids.append(_gone_info(lib, real))
        elif real in cp.kids:
            dirs.append(name)
            dreal[name] = real
            gone_dirs.append(name)
    dirs.sort(key=natural_key)
    vids.sort(key=lambda v: natural_key(v["name"]))
    if os.path.isdir(d) and not lib._inside(d, lib.roots[root]):   # a link led elsewhere
        root = lib.goto(d)[0]
    rel = os.path.relpath(d, lib.roots[root])
    return {"root": root, "path": "" if rel == "." else rel, "gone_dirs": gone_dirs,
            "dirs": dirs, "dreal": dreal, "videos": vids, "images": imgs}


# ── applying a plan ────────────────────────────────────────────────────────
def _link_target(lib: Library, real: str, chan_dir: str) -> str:
    if Library._inside(real, lib.movies):
        return os.path.relpath(real, os.path.realpath(chan_dir))
    return real


def _link_name(name: str, real: str, is_dir: bool = False) -> str:
    """A safe link name that keeps the library file's extension."""
    name = name.replace("/", "-").replace("\\", "-").strip().lstrip(".")
    if is_dir or os.path.isdir(real):
        return name[:200] or "folder"
    stem = os.path.splitext(name)[0] if VIDEO_RE.search(name) else name
    stem = stem[:200] or "video"
    return stem + os.path.splitext(real)[1]


def _apply_one(lib: Library, label: str, d: str, entries: list,
               notes: list, settings: dict | None = None) -> None:
    """Make folder *d* hold exactly *entries* (links); real files stay."""
    keep = {e["keep"] for e in entries if "keep" in e}
    add, names, gone_dirs = [], {}, set()
    for e in entries:
        if "keep" in e:
            continue
        real = lib.resolve(int(e["root"]), str(e["rel"]))
        if os.path.isdir(real):
            # a folder plays everything in it; never one holding movies/
            if Library._inside(lib.movies, real):
                raise ValueError(f"{real} holds the movies folder "
                                 "itself – pick a folder further in")
        elif _is_gone(lib, real):
            if real not in copies(lib.movies).gone:
                gone_dirs.add(real)  # a deleted folder: plays its videos' copies
        elif not (os.path.isfile(real) and VIDEO_RE.search(real)):
            raise ValueError(f"not a video or folder: {e['rel']}")
        add.append(real)
        if e.get("name"):
            names[real] = _link_name(str(e["name"]), real, real in gone_dirs)

    have = {}                                      # real path → name
    if os.path.isdir(d):
        for name, fp in _videos(d):
            real = os.path.realpath(fp)
            if not os.path.islink(fp):
                have[real] = name
                if name not in keep:
                    notes.append(f"{label}: {name} is a real file in the "
                                 "folder – left in place")
            elif name in keep or (real in add and real not in have
                                  and names.get(real, name) == name):
                have[real] = name
            else:
                os.remove(fp)                      # only ever links

    new = [r for r in dict.fromkeys(add) if r not in have]
    if new:
        os.makedirs(d, exist_ok=True)
    for real in new:
        base, ext = os.path.splitext(names.get(real) or os.path.basename(real))
        if os.path.isdir(real) or real in gone_dirs:
            base, ext = names.get(real) or os.path.basename(real) or "folder", ""
        name, n = base + ext, 2
        while os.path.lexists(os.path.join(d, name)):
            name, n = f"{base} ({n}){ext}", n + 1
        os.symlink(_link_target(lib, real, d), os.path.join(d, name))

    if settings is not None and settings.get("follow"):
        os.makedirs(d, exist_ok=True)               # no videos: plays its source's
        _write_settings(lib, d, settings)
    elif os.path.isdir(d) and any(True for _ in _videos(d)):
        if settings is not None:
            _write_settings(lib, d, settings)
    elif os.path.isdir(d):
        # no videos left: remove what this tool wrote (playlist, settings,
        # card link) and the folder, if nothing else is in it
        for f in ("playlist.json", SETTINGS_FILE):
            if os.path.isfile(os.path.join(d, f)):
                os.remove(os.path.join(d, f))
        for name in os.listdir(d):
            fp = os.path.join(d, name)
            if CARD_RE.search(name) and os.path.islink(fp):
                os.remove(fp)
        try:
            os.rmdir(d)
            notes.append(f"{label}: removed (empty)")
        except OSError:
            if any(not n.startswith(".") for n in os.listdir(d)):
                notes.append(f"{label}: no videos left; folder kept "
                             "(it holds other files)")


def look_person(lib: Library, root: int, rel: str, who: str, after: str) -> dict:
    """people.look() for the page: each file with the library path it will have."""
    out = people.look(lib.resolve(root, rel), lib.chan_dirs(), who, after)
    for f in out["files"]:
        at = next((i for i, r in enumerate(lib.roots) if lib._inside(f["to"], r)), None)
        if at is None:
            raise ValueError(f"{os.path.dirname(f['to'])} is outside the library")
        f["src"] = {"root": at, "rel": os.path.relpath(f["to"], lib.roots[at])}
    return out


def apply(lib: Library, plan: dict, wait_player: bool = True) -> list[str]:
    """Save *plan* (_apply).  "sort": [[from, to], …] – a new person's files
    (people.py), sorted in first; back where they were if the Save fails."""
    done = people.move(plan.get("sort") or [], lib.allowed)
    try:
        notes = _apply(lib, plan, wait_player)
    except BaseException:
        people.undo(done)
        raise
    return ([f"{len(done)} files sorted into their question folders."] if done else []) + notes


def _apply(lib: Library, plan: dict, wait_player: bool = True) -> list[str]:
    """plan = {"channels": {"<n>": entries}, "hidden": {"<name>": entries},
               "renames": {"<old hidden name>": "<new>"},
               "renumber": {"<old n>": <new n>},
               "moves": [{"from": "<n>" | "~<name>", "to": "~<name>" | "<n>"}]
                        (hidden ⇄ not: the folder moves, links, card and all),
               "settings": {"<n>" | "~<name>": {"cards": rules (cards.py),
                            "follow": "" | "<n>" | "~<name>" (plays that one),
                            "card": None | {"keep": 1} | {"root", "rel"},
                            "shift": seconds ahead (negative: behind), …}}}
    entries = [{"keep": name} | {"root": i, "rel": path[, "name": n]}, …]

    "name" sets the link's file name (it decides the order in the channel);
    without it the library file's own name is used.

    *wait_player* False: the notes on the player and the copies are left to
    the caller (after_save), so it can wait for the player without the lock."""
    notes: list[str] = []
    want: dict[int, list] = {}
    for k, entries in plan.get("channels", {}).items():
        ch = int(k)
        if not (0 <= ch <= MAX_CHANNEL):
            raise ValueError(f"channel {ch} out of range")
        want[ch] = entries
    hidden_want = plan.get("hidden", {})
    for name in list(hidden_want) + list(plan.get("renames", {}).values()):
        if not HIDDEN_RE.match(name):
            raise ValueError(f"hidden channel name {name!r}: use letters, "
                             "digits, - and _ (up to 40)")

    # renumbered channels and renamed hidden ones first: their folders
    # move, keeping their links, cards and real files
    renum = {}
    for old, new in (plan.get("renumber") or {}).items():
        old, new = int(old), int(new)
        if not (0 <= new <= MAX_CHANNEL):
            raise ValueError(f"channel {new} out of range")
        if old != new:
            renum[old] = new
    if len(set(renum.values())) != len(renum):
        raise ValueError("two channels would get the same number")
    cdirs = lib.chan_dirs()
    moves = [(cdirs[o], os.path.join(lib.movies, f"chan_{n:02d}"),
              f"channel {o}: now channel {n}") for o, n in sorted(renum.items()) if o in cdirs]
    hroot = os.path.join(lib.movies, HIDDEN_DIR)
    for old, new in plan.get("renames", {}).items():
        src = os.path.join(hroot, old)
        if old != new and HIDDEN_RE.match(old) and os.path.isdir(src):
            moves.append((src, os.path.join(hroot, new), f"hidden {old}: renamed to {new}"))
    hdirs0 = lib.hidden_dirs()
    for m in plan.get("moves") or []:            # hidden ⇄ numbered: the folder moves
        a, b = str(m.get("from", "")), str(m.get("to", ""))
        src = (hdirs0.get(a[1:]) if a.startswith("~") else cdirs.get(int(a)) if a.isdigit() else None)
        if b.startswith("~") and HIDDEN_RE.match(b[1:]):
            dst, what = os.path.join(hroot, b[1:]), f"hidden as {b[1:]}"
        elif b.isdigit() and 0 <= int(b) <= MAX_CHANNEL:
            dst, what = os.path.join(lib.movies, f"chan_{int(b):02d}"), f"channel {int(b)}, not hidden"
        else:
            raise ValueError(f"can't move {a!r} to {b!r}")
        if src and os.path.isdir(src):
            os.makedirs(hroot, exist_ok=True)
            moves.append((src, dst, f"{'hidden ' + a[1:] if a.startswith('~') else 'channel ' + a}: now {what}"))
    leaving = {os.path.realpath(src) for src, _, _ in moves}
    for ch, d in cdirs.items():
        # a channel that keeps its number and is in the way of a moved one
        if ch in renum.values() and os.path.realpath(d) not in leaving:
            _apply_one(lib, f"channel {ch}", d, [], notes)   # removed: links go
            if os.path.lexists(d):
                raise ValueError(f"channel {ch} still holds files of its own "
                                 f"({d}) – move them, or pick another number")
    hdirs = lib.hidden_dirs()
    for old, new in plan.get("renames", {}).items():
        dst = hdirs.get(new)
        if dst and os.path.realpath(dst) not in leaving and new.lower() != old.lower():
            raise ValueError(f"hidden channel {new} already exists")
    for src, dst, note in moves:                     # nothing in the way (an empty folder is)
        if (os.path.isdir(dst) and os.path.realpath(dst) not in leaving
                and any(not n.startswith(".") for n in os.listdir(dst))):
            raise ValueError(f"{os.path.relpath(dst, lib.movies)} is taken ({note}) – pick another")
    staged = []
    for i, (src, dst, note) in enumerate(moves):     # two steps: swaps work
        tmp = os.path.join(os.path.dirname(src), f".pytv-moving-{i}")
        os.rename(src, tmp)                    # also works for a case change
        staged.append((tmp, dst, note, src))
    for tmp, dst, note, src in staged:
        os.rename(tmp, dst)
        if os.path.dirname(os.path.realpath(src)) != os.path.dirname(os.path.realpath(dst)):
            _relink(src, dst)                  # hidden ⇄ not: one folder deeper or less
        notes.append(note)

    if isinstance(plan.get("site"), dict):
        _write_site(lib, plan["site"])
    settings = plan.get("settings", {})
    dirs = {ch: d for ch, d in lib.chan_dirs().items()
            if ch in want or any(True for _ in _videos(d)) or _follows(d)}   # skip empty ones
    for ch in sorted(set(dirs) | set(want)):
        _apply_one(lib, f"channel {ch}",
                   dirs.get(ch) or os.path.join(lib.movies, f"chan_{ch:02d}"),
                   want.get(ch, []), notes, settings.get(str(ch)))
    hdirs = lib.hidden_dirs()
    for name in sorted(set(hdirs) | set(hidden_want)):
        _apply_one(lib, f"hidden {name}", hdirs.get(name) or
                   os.path.join(hroot, name), hidden_want.get(name, []), notes,
                   settings.get("~" + name))
    if os.path.isdir(hroot) and not os.listdir(hroot):
        os.rmdir(hroot)

    from playlist_builder import build_all_playlists
    build_all_playlists(lib.movies)
    # tell a running web_player.py to load the new channels
    stamp = os.path.join(lib.movies, CHANGED_STAMP)
    with open(stamp, "w") as f:
        f.write(f"{time.time()}\n")
    if wait_player:
        notes += after_save(lib)
    return notes


def after_save(lib: Library) -> list[str]:
    """The notes after a Save: has the player taken it (a wait of up to
    15 s), are copies missing."""
    try:
        stamp = os.stat(os.path.join(lib.movies, CHANGED_STAMP)).st_mtime
    except OSError:
        return _web_copy_note(lib)
    return _player_note(lib, stamp) + _web_copy_note(lib)


def _player_note(lib: Library, stamp: float, wait: float = 15) -> list[str]:
    """Wait (a few seconds) for the browser player's server to take this
    Save, and say how it went."""
    fp = os.path.join(lib.movies, LOADED_STAMP)

    def read() -> dict:
        try:
            with open(fp, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    first = read()
    if not first:
        return ["The browser player picks this up within seconds (if it is running)."]
    try:
        os.kill(int(first.get("pid", 0)), 0)
    except ProcessLookupError:
        if first.get("local"):
            return ["The TV player isn't running: it has the new settings when it starts."]
        return ["The browser player isn't running (sudo systemctl start pytv-web): "
                "it has the new settings when it starts."]
    except (OSError, ValueError, TypeError):
        pass                                    # another user's: assume it runs
    end = time.monotonic() + wait
    while time.monotonic() < end:
        d = read()
        if d.get("stamp") == stamp and d.get("local"):
            return ["The TV player restarted (its code was updated) and has the new "
                    "settings." if d.get("restarted") else "The TV player has the new settings."]
        if d.get("stamp") == stamp:
            if d.get("restarted"):
                return ["The browser player's server restarted (its code was updated) "
                        "and has the new settings; open players catch up within seconds."]
            n = int(d.get("players") or 0)
            return ["The browser player has the new settings" +
                    (f"; {n} open player(s) switched to them." if n else
                     " (nothing that players see changed)." if "players" in d else ".")]
        time.sleep(0.25)
    if first.get("local"):
        return ["The TV player hasn't taken the new settings yet – is it running?"]
    return ["The browser player hasn't taken the new settings yet – it may be busy, or "
            "stopped (sudo systemctl status pytv-web)."]


def _web_copy_note(lib: Library) -> list[str]:
    """Once lighter browser copies are in use, say which videos lack them."""
    try:
        import web_copies as wc
        index = wc.load_index(lib.movies)
        if not index:
            return []
        missing = [r for r in wc.played_videos(lib.movies)
                   if not (index.get(r) or {}).get("rungs")]
    except Exception:                      # noqa: BLE001 – only a hint
        return []
    if not missing:
        return []
    if os.path.exists(AUTO_COPIES):         # setup_server.sh: pytv-copies.path is on
        return [f"{len(missing)} video(s) have no lighter browser copies yet – they are "
                "being made now (pytv-copies.log); until then they play from the original."]
    return [f"{len(missing)} video(s) have no lighter browser copies yet – run on "
            "the server:  .venv/bin/python utilities/web_copies.py --auto"]


# enabled by setup_server.sh: a Save starts web_copies.py --auto
AUTO_COPIES = "/etc/systemd/system/multi-user.target.wants/pytv-copies.path"


# ── server ────────────────────────────────────────────────────────────────
NGINX_SITE = "/etc/nginx/sites-available/pytv"      # written by setup_server.sh


def site_link() -> tuple[str, list[str]] | None:
    """(base URL, host names) when setup_server.sh's nginx site passes
    /setup/ through to this page; None otherwise."""
    try:
        with open(NGINX_SITE, encoding="utf-8") as f:
            conf = f.read()
    except OSError:
        return None
    if "location /setup/" not in conf:
        return None
    m = re.search(r"^\s*server_name\s+([^;]+);", conf, re.M)
    names = [n for n in (m.group(1).split() if m else []) if n != "_"]
    if not names:
        return None
    scheme = "https" if "ssl_certificate" in conf else "http"
    return f"{scheme}://{names[0]}/setup/", names


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def stored_token(new: bool = False) -> str:
    """--stay: the same token every start (so the link and a bookmark keep
    working); --new-link makes a new one, which closes the old link."""
    if not new:
        try:
            with open(TOKEN_FILE, encoding="utf-8") as f:
                t = f.read().strip()
            if len(t) >= 20:
                return t
        except OSError:
            pass
    t = secrets.token_urlsafe(18)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(t + "\n")
    return t


def links(token: str, host: str, port: int) -> list[str]:
    shown = host if host not in ("", "0.0.0.0", "::") else "127.0.0.1"
    site = site_link() if port == 8190 else None
    out = [f"{site[0]}?t={token}"] if site else []
    return out + [f"http://{shown}:{port}/?t={token}"]


def serve(lib: Library, host: str, port: int, idle_min: float,
          new_token: bool = False) -> None:
    token = stored_token(new_token) if lib.stay else secrets.token_urlsafe(18)
    lock = threading.Lock()
    last = [time.monotonic()]
    local_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if host not in ("", "0.0.0.0", "::"):
        local_hosts.add(f"{host}:{port}")
    site = site_link() if port == 8190 else None   # nginx passes to 8190
    if site:
        local_hosts.update(site[1])

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # each reply out at once: headers and body are written apart, and
        # on a kept connection Nagle held the second for the delayed ACK –
        # 40 ms on every request after a connection's first
        disable_nagle_algorithm = True
        server_version = "pytv-configure"
        sys_version = ""

        def log_message(self, *a):
            return

        def _ok(self) -> bool:
            # Host check: no DNS-rebinding tricks against a local server
            if host in ("", "127.0.0.1", "localhost", "::1") and \
                    self.headers.get("Host", "") not in local_hosts:
                self._send(403, {"error": "bad host"})
                return False
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            # the link's token; after the first visit a cookie carries it, so
            # reloading the page (the URL no longer shows it) still works
            jar = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
            t = (self.headers.get("X-Token") or q.get("t", [""])[0]
                 or (jar["pytv_setup"].value if "pytv_setup" in jar else ""))
            if not hmac.compare_digest(t.encode(), token.encode()):
                self._send(403, {"error": "missing or wrong token – use the "
                                          "link configure.py printed"})
                return False
            last[0] = time.monotonic()
            return True

        def _send(self, code: int, obj=None, body: bytes | None = None,
                  ctype: str = "application/json", cookie: bool = False) -> None:
            if body is None:
                body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            if cookie:      # this run's token; gone when the browser closes
                keep = "; Max-Age=2592000" if lib.stay else ""   # --stay: a month
                self.send_header("Set-Cookie", f"pytv_setup={token}; HttpOnly; "
                                 f"SameSite=Strict; Path=/{keep}")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._ok():
                return
            u = urllib.parse.urlparse(self.path)
            try:
                if u.path == "/":
                    with open(PAGE, "rb") as f:
                        return self._send(200, body=f.read(),
                                          ctype="text/html; charset=utf-8",
                                          cookie=True)
                if u.path == "/static.js":           # the change-over, for the preview
                    with open(STATIC_JS, "rb") as f:
                        return self._send(200, body=f.read(),
                                          ctype="text/javascript; charset=utf-8")
                if u.path == "/api/state":
                    return self._send(200, state(lib))
                if u.path == "/api/export":          # the channels, for another machine
                    import channel_bundle
                    with lock:
                        body = channel_bundle.export_bundle(lib.movies)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Disposition", "attachment; filename="
                                     f"pytv-channels-{time.strftime('%Y%m%d-%H%M')}.zip")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if u.path == "/api/export_sizes":    # what an export with the videos weighs
                    import channel_bundle
                    sz = channel_bundle.export_sizes(lib.movies)
                    order = sorted(sz, key=lambda k: (k != "source", -int(k) if k.isdigit() else 0))
                    return self._send(200, {"sizes": [{"name": k, "files": sz[k][0], "bytes": sz[k][1]}
                                                      for k in order]})
                if u.path == "/api/fonts":
                    return self._send(200, lib.fonts())
                if u.path == "/api/fontfile":       # for the badge preview
                    q = urllib.parse.parse_qs(u.query)
                    fp = lib.font_file(q.get("folder", [""])[0],
                                       q.get("path", [""])[0])
                    with open(fp, "rb") as f:
                        return self._send(200, body=f.read(),
                                          ctype="font/" + fp.rsplit(".", 1)[-1].lower())
                if u.path == "/api/wordsfont":      # Century Schoolbook, for previews
                    fp = captions.words_font(lib.movies)
                    if not fp:
                        raise ValueError("Century Schoolbook (C059) is not installed")
                    with open(fp, "rb") as f:
                        return self._send(200, body=f.read(), ctype="font/otf")
                if u.path == "/api/image":          # a card image, for the Cards preview
                    q = urllib.parse.parse_qs(u.query)
                    real = os.path.realpath(q.get("real", [""])[0] or "/")
                    if not (lib.allowed(real) and CARD_RE.search(real) and os.path.isfile(real)):
                        raise ValueError("no such image")
                    ext = real.rsplit(".", 1)[-1].lower()
                    with open(real, "rb") as f:
                        return self._send(200, body=f.read(), ctype="image/" + (
                            "jpeg" if ext in ("jpg", "jpeg") else ext))
                if u.path == "/api/soundfile":      # a card's sound, to listen to
                    q = urllib.parse.parse_qs(u.query)
                    fp = lib.sound_file(q.get("name", [""])[0])
                    ext = fp.rsplit(".", 1)[-1].lower()
                    ctype = {"mp3": "audio/mpeg", "m4a": "audio/mp4", "aac": "audio/aac",
                             "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg",
                             "wav": "audio/wav", "flac": "audio/flac"}[ext]
                    with open(fp, "rb") as f:
                        return self._send(200, body=f.read(), ctype=ctype)
                if u.path == "/api/tree":
                    q = urllib.parse.parse_qs(u.query)
                    return self._send(200, tree(
                        lib, int(q.get("root", ["0"])[0]),
                        q.get("path", [""])[0]))
                if u.path == "/api/notice":          # the message on all screens, or the last one
                    return self._send(200, {"notice": notice.load(lib.movies), "look": notice.LOOK})
                if u.path == "/api/person":          # a folder of a new person's files: a look
                    q = urllib.parse.parse_qs(u.query)
                    return self._send(200, look_person(
                        lib, int(q.get("root", ["0"])[0]), q.get("path", [""])[0],
                        q.get("who", [""])[0], q.get("after", [""])[0]))
                if u.path == "/api/gone":
                    return self._send(200, gone_list(lib))
                if u.path == "/api/find":
                    q = urllib.parse.parse_qs(u.query)
                    return self._send(200, find(
                        lib, int(q.get("root", ["0"])[0]),
                        q.get("path", [""])[0], q.get("q", [""])[0]))
                if u.path == "/api/goto":
                    q = urllib.parse.parse_qs(u.query)
                    return self._send(200, mark_copies(lib, listing(
                        lib, *lib.goto(q.get("path", [""])[0]))))
                if u.path == "/api/list":
                    q = urllib.parse.parse_qs(u.query)
                    return self._send(200, mark_copies(lib, listing(
                        lib, int(q.get("root", ["0"])[0]),
                        q.get("path", [""])[0])))
            except (ValueError, OSError) as e:
                return self._send(400, {"error": str(e)})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._ok():
                return
            u = urllib.parse.urlparse(self.path)
            path = u.path
            if path == "/api/font":                  # upload: the file itself
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    if not 0 < n <= MAX_FONT:
                        raise ValueError(f"fonts up to {MAX_FONT >> 20} MB")
                    data = self.rfile.read(n)
                    name = urllib.parse.parse_qs(u.query).get("name", [""])[0]
                    with lock:
                        fname = lib.add_font(name, data)
                    return self._send(200, {"file": fname, "fonts": lib.fonts()})
                except (ValueError, OSError) as e:
                    self.close_connection = True
                    return self._send(400, {"error": str(e)})
            if path == "/api/sound":                 # upload: the file itself
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    if not 0 < n <= MAX_SOUND:
                        raise ValueError(f"sounds up to {MAX_SOUND >> 20} MB")
                    data = self.rfile.read(n)
                    name = urllib.parse.parse_qs(u.query).get("name", [""])[0]
                    with lock:
                        fname = lib.add_sound(name, data)
                    return self._send(200, {"file": fname, "sounds": cards.sounds(lib.movies)})
                except (ValueError, OSError) as e:
                    self.close_connection = True
                    return self._send(400, {"error": str(e)})
            if path == "/api/sound_remove":
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(min(n, 1 << 16)) or b"{}")
                    with lock:
                        lib.remove_sound(str(body.get("file", "")))
                    return self._send(200, {"sounds": cards.sounds(lib.movies)})
                except (ValueError, OSError) as e:
                    return self._send(400, {"error": str(e)})
            if path == "/api/font_remove":
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(min(n, 1 << 16)) or b"{}")
                    with lock:
                        lib.remove_font(str(body.get("file", "")))
                    return self._send(200, {"fonts": lib.fonts()})
                except (ValueError, OSError) as e:
                    return self._send(400, {"error": str(e)})
            if path == "/api/import":                # an export of another machine (zip)
                import channel_bundle
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    if not 0 < n <= channel_bundle.MAX_ZIP:
                        raise ValueError("not a channel export (empty or too big)")
                    data = self.rfile.read(n)
                    qq = urllib.parse.parse_qs(u.query)
                    flag = lambda k: qq.get(k, ["0"])[0] == "1"
                    libs = [r for r in lib.roots if r != "/"]     # not the whole disk
                    with lock:
                        if flag("apply"):
                            res = channel_bundle.apply_import(lib.movies, data, libs, site=flag("site"),
                                                              remove_others=flag("others"))
                        else:
                            res = channel_bundle.plan_import(lib.movies, data, libs, flag("others"))
                        res["plays"] = channel_bundle.plays(lib.movies, data)   # what plays differently here
                        res["text"] = channel_bundle.report(res)
                        if flag("apply"):
                            res["state"] = state(lib)
                    if flag("apply"):
                        res["player"] = after_save(lib)
                    return self._send(200, res)
                except (ValueError, KeyError, TypeError, OSError) as e:
                    self.close_connection = True
                    return self._send(400, {"error": str(e)})
            if path == "/api/notice":                # put a message on all screens, or take it down
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    d = json.loads(self.rfile.read(min(n, 1 << 14)) or b"{}")
                    with lock:
                        got = notice.save(lib.movies, d.get("notice"))
                    if d.get("notice") and not got:
                        raise ValueError("write a message first")
                    return self._send(200, {"notice": got})
                except (ValueError, OSError, AttributeError) as e:
                    return self._send(400, {"error": str(e)})
            if path not in ("/api/save", "/api/finish") or (path == "/api/finish" and lib.stay):
                return self._send(404, {"error": "not found"})
            if self.headers.get("Content-Type", "") != "application/json":
                return self._send(415, {"error": "JSON only"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                plan = json.loads(self.rfile.read(min(n, 4 << 20)) or b"{}")
                with lock:
                    notes = apply(lib, plan, wait_player=False)
                    st = state(lib)
            except (ValueError, KeyError, TypeError, OSError) as e:
                return self._send(400, {"error": str(e)})
            # waiting for the player to take it: without the lock, so
            # uploads and other requests aren't held up meanwhile
            notes += after_save(lib)
            self._send(200, {"notes": notes, "state": st,
                             "finished": path == "/api/finish"})
            if lib.stay and code_changed(CODE_AT_START):
                threading.Thread(target=restart_self, daemon=True).start()
            if path == "/api/finish":
                print("Finished – channels saved.  The configuration page "
                      "is closed.")
                threading.Thread(target=httpd.shutdown, daemon=True).start()

    def idle_watch():
        while True:
            time.sleep(30)
            if time.monotonic() - last[0] > idle_min * 60:
                print(f"No use for {idle_min:g} min – closing.")
                httpd.shutdown()
                return

    httpd = _Server((host, port), H)
    shown = host if host not in ("", "0.0.0.0", "::") else "127.0.0.1"
    ls = links(token, host, port)
    print(f"Channel setup:  {ls[0]}")
    if len(ls) > 1:
        print(f"  (or on this machine:  {ls[1]})")
    print(f"  library: {', '.join(r for r in lib.roots if r != '/')}"
          + (" – and any other folder on this computer" if "/" in lib.roots
             else ""))
    if not site and shown == "127.0.0.1" and os.path.isdir("/etc/nginx"):
        print("  (to open it from your own computer, re-run "
              "sudo ./setup_server.sh once)")
    if lib.stay:
        print("  always on (--stay): Save in the page and the player picks the "
              "changes up by itself; the link stays the same\n"
              "  (configure.py --show-link prints it again, --new-link replaces it)")
    else:
        print("  press Finish in the page when done – the player picks up the "
              "new channels by itself (Ctrl-C cancels)")
        threading.Thread(target=idle_watch, daemon=True).start()
    # stopped by kill / systemctl stop: close as for Ctrl-C (and tidy up)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        fd = os.open(RUN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
    except OSError:
        pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nCancelled.")
    finally:
        httpd.server_close()
        try:
            with open(RUN_FILE, encoding="utf-8") as f:
                mine = f.read().strip() == token
            if mine:
                os.remove(RUN_FILE)
        except OSError:
            pass


CODE_AT_START = code_files()        # the page is read fresh each time: not counted


def restart_self() -> None:
    """--stay: after a Save, start again with the updated code (same
    process, same link)."""
    time.sleep(0.5)                        # the Save's answer goes out first
    print("Restarting: the setup's code was updated", flush=True)
    argv = [x for x in sys.argv if x != "--new-link"]   # keep the link
    os.execv(sys.executable, [sys.executable] + argv)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--movies", default=config.MOVIES_PATH,
                    help="folder with the chan_<n> folders")
    ap.add_argument("--library", action="append", default=[],
                    help="another folder to choose videos from (repeatable)")
    ap.add_argument("--library-only", action="store_true",
                    help="offer only movies/ and --library folders, not "
                         "your home folder and the whole computer")
    ap.add_argument("--fonts", action="append", default=[],
                    help="a folder of .ttf/.otf fonts to choose caption fonts "
                         "from (repeatable; movies/fonts and the system's "
                         "fonts are always offered)")
    ap.add_argument("--host", default="127.0.0.1",
                    help="address to listen on (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8190)
    ap.add_argument("--idle-minutes", type=float, default=30)
    ap.add_argument("--stay", action="store_true",
                    help="always on, next to the player (e.g. as a service): no "
                         "Finish & close, no closing when unused, and the same "
                         "link every start")
    ap.add_argument("--new-link", action="store_true",
                    help="with --stay: a new link (the old one stops working)")
    ap.add_argument("--show-link", action="store_true",
                    help="print the --stay link and exit")
    a = ap.parse_args()
    if a.show_link:
        if not os.path.isfile(TOKEN_FILE):
            sys.exit("No always-on link yet – start configure.py --stay first.")
        print("\n".join(links(stored_token(), a.host, a.port)))
        return 0
    movies = a.movies if os.path.isabs(a.movies) else os.path.join(HERE, a.movies)
    if not os.path.isdir(movies):
        sys.exit(f"Movies folder not found: {movies}")
    for p in a.library:
        if not os.path.isdir(p):
            sys.exit(f"Library folder not found: {p}")
    for p in a.fonts:
        if not os.path.isdir(p):
            sys.exit(f"Fonts folder not found: {p}")
    serve(Library(movies, a.library, a.fonts, not a.library_only, a.stay),
          a.host, a.port, a.idle_minutes, a.new_link)
    return 0


if __name__ == "__main__":
    sys.exit(main())
