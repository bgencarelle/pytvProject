"""ordering.py – the play order of a channel folder, shared by
playlist_builder, channel_manager and configure.

A channel folder holds videos and folders (or links to either).  A folder
plays every video inside it, sub-folders included; at every level names
are sorted *naturally*: numbers by value, so "Marker 2" comes before
"Marker 10", and case is ignored.

Originals may be deleted once utilities/web_copies.py has made their
copies (movies/.web/): a video whose original is gone but has copies is
still part of its channel, in the same place, with the same length – it
plays from its copy (see stand_in()).  Everything that asks "what does
this channel play" asks channel_videos(), so the players, the playlist
builder and the setup page all agree.
"""
from __future__ import annotations

import json
import os
import re
import threading
import unicodedata

VIDEO_RE = re.compile(r"\.(?:mkv|mp4|mov|avi|webm|flv)$", re.IGNORECASE)
_NUM = re.compile(r"(\d+)")


def natural_key(name: str) -> tuple:
    """Sort key: text parts case-blind, digit runs by value.  Names are
    compared in one Unicode form (NFC): a Mac writes "é" as e + accent, Linux
    as one letter – the same folder must play in the same order on both."""
    norm = unicodedata.normalize("NFC", name)
    parts = _NUM.split(norm.casefold())
    return (tuple(int(p) if i % 2 else p for i, p in enumerate(parts)), norm)


def natural_sorted(names) -> list:
    return sorted(names, key=natural_key)


def channel_videos(top: str, root: str | None = None) -> list[str]:
    """Every video under *top*, as paths relative to it, in play order.
    Follows links; a folder already visited (a loop) is skipped.  Videos
    whose original was deleted after its copies were made count too
    (*root*: the movies folder; found by itself for folders inside it)."""
    out: list[str] = []
    seen: set[str] = set()
    cp = copies(root or movies_root_of(top))

    def walk(d: str, rel: str) -> None:
        real = os.path.realpath(d)
        if real in seen:
            return
        seen.add(real)
        try:
            names = set(os.listdir(d))
        except OSError:
            names = set()
        names |= cp.kids.get(real, set())        # deleted originals' places
        if not names:
            return
        for name in natural_sorted(n for n in names if not n.startswith(".")):
            fp = os.path.join(d, name)
            r = f"{rel}/{name}" if rel else name
            if VIDEO_RE.search(name) and (os.path.isfile(fp)
                                          or os.path.realpath(fp) in cp.gone):
                out.append(r)
            elif os.path.isdir(fp) or os.path.realpath(fp) in cp.kids:
                walk(fp, r)

    walk(top, "")
    return out


# ── copies standing in for deleted originals (utilities/web_copies.py) ────
WEB_DIR = ".web"                 # in the movies folder
WEB_INDEX = "index.json"


def copy_path(root: str, name) -> str | None:
    """A file named in the index (a path inside movies/.web, sub-folders
    and all, e.g. "library/Interviews/01_a.mov [720p].mp4"), or None if
    the name would lead outside it."""
    name = str(name or "")
    parts = name.replace("\\", "/").split("/")
    if not name or os.path.isabs(name) or ".." in parts or "" in parts:
        return None
    return os.path.join(root, WEB_DIR, name)


class Copies:
    """What movies/.web/index.json says, for originals that are gone."""

    def __init__(self, root: str | None = None, index: dict | None = None):
        self.root = root
        self.files: dict[str, list[str]] = {}   # original → its copies, biggest first
        self.entry: dict[str, dict] = {}        # original → its index entry
        self.gone: set[str] = set()             # originals deleted, copies kept
        self.kids: dict[str, set[str]] = {}     # folder → names of gone things in it
        self.orig_of: dict[str, str] = {}       # copy → its original
        self.sized: dict[str, dict[int, str]] = {}   # original → {height: copy}
        for real, ent in (index or {}).items():
            if not isinstance(ent, dict):
                continue
            rungs = ent.get("rungs") if isinstance(ent.get("rungs"), dict) else {}
            have = sorted(((int(e.get("height") or 0), int(e.get("kbps") or 0),
                            copy_path(root, e.get("file")) or "")
                           for e in rungs.values() if isinstance(e, dict)), reverse=True)
            have = [x for x in have if x[2] and os.path.isfile(x[2])]
            if not have:
                continue
            self.sized[real] = {h: fp for h, _, fp in reversed(have) if h}   # the lighter of two the same height loses
            have = [fp for _, _, fp in have]
            self.files[real], self.entry[real] = have, ent
            for fp in have:
                self.orig_of[fp] = real
            if os.path.lexists(real):
                continue
            self.gone.add(real)
            child, parent = real, os.path.dirname(real)
            while parent and parent != child:
                self.kids.setdefault(parent, set()).add(os.path.basename(child))
                if os.path.isdir(parent):
                    break
                child, parent = parent, os.path.dirname(parent)


_NONE = Copies()
_CACHE: dict[str, tuple] = {}
_LOCK = threading.Lock()


def copies(root: str | None) -> Copies:
    """The copies of *root* (the movies folder); re-read when the index changes."""
    if not root:
        return _NONE
    fp = os.path.join(root, WEB_DIR, WEB_INDEX)
    try:
        st = os.stat(fp)
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return _NONE
    with _LOCK:
        hit = _CACHE.get(root)
        if hit and hit[0] == key:
            return hit[1]
        try:
            with open(fp, encoding="utf-8") as f:
                index = json.load(f)
        except (OSError, ValueError):
            index = {}
        cp = Copies(root, index if isinstance(index, dict) else {})
        _CACHE[root] = (key, cp)
        return cp


def movies_root_of(path: str) -> str | None:
    """The movies folder *path* is in (the one with .web/index.json), by
    its own path – not where links lead."""
    d = os.path.abspath(path)
    for _ in range(12):
        if os.path.isfile(os.path.join(d, WEB_DIR, WEB_INDEX)):
            return d
        up = os.path.dirname(d)
        if up == d:
            break
        d = up
    return None


def stand_in(fp: str, root: str | None = None) -> str | None:
    """For a video whose original is gone: its biggest copy (else None)."""
    if os.path.isfile(fp):
        return None
    cp = copies(root or movies_root_of(fp))
    have = cp.files.get(os.path.realpath(fp))
    return have[0] if have else None


def playable(fp: str, root: str | None = None) -> str:
    """The file to play for *fp*: itself, or its copy if it was deleted."""
    return stand_in(fp, root) or fp


def local_file(fp: str, quality: str = "source", root: str | None = None) -> tuple[str, str]:
    """What this machine plays for *fp* (config.LOCAL_QUALITY), and what
    that is: (path, "original" | "480p copy" | "missing").  *quality*:
    "source" – the original (its copy if it was deleted); a height – the
    copy of that height, else the next smaller, else the lightest there
    is, else the original (and the original when it is no bigger than
    that height).  A copy of an original changed since it was
    made is out of date and not played."""
    q = str(quality or "source").lower().rstrip("p")
    cp = copies(root or movies_root_of(fp))
    real = os.path.realpath(fp)
    there = os.path.isfile(fp)
    sized = cp.sized.get(real, {})
    if sized and there and q.isdigit():
        ent = cp.entry.get(real, {})
        try:
            if 0 < int((ent.get("orig") or {}).get("height") or 0) <= int(q):
                return fp, "original"            # no bigger than asked for: itself
        except (TypeError, ValueError):
            pass
        try:
            s = os.stat(fp)
            if ent.get("src") != {"size": s.st_size, "mtime_ns": s.st_mtime_ns}:
                sized = {}                       # original changed: its copies are stale
        except OSError:
            sized = {}
    if sized and (q.isdigit() or not there):
        hs = sorted(sized, reverse=True)
        h = (next((x for x in hs if x <= int(q)), hs[-1]) if q.isdigit() else hs[0])
        return sized[h], f"{h}p copy"
    if there:
        return fp, "original"
    alt = stand_in(fp, root)
    return (alt, "copy") if alt else (fp, "missing")


def copy_info(fp: str, root: str | None = None) -> dict:
    """The index entry of a deleted original ({} if it isn't one): its
    "dur_us" (length, as the playlist builder measured the original) and
    "srt" (its captions, kept in movies/.web/)."""
    cp = copies(root or movies_root_of(fp))
    if not cp.root:
        return {}
    if os.path.isfile(fp):              # a copy playing for its original
        real = cp.orig_of.get(os.path.abspath(fp))
        return cp.entry.get(real, {}) if real in cp.gone else {}
    return cp.entry.get(os.path.realpath(fp), {})


def copy_srt(fp: str, root: str | None = None) -> str | None:
    """The captions kept for a deleted original, if any."""
    root = root or movies_root_of(fp)
    name = copy_info(fp, root).get("srt")
    if not (root and isinstance(name, str)):
        return None
    sp = copy_path(root, name)
    return sp if sp and os.path.isfile(sp) else None
