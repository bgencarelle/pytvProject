"""
new_videos.py – "Add new videos…" on the setup page (configure.py).

A channel is a list of videos; files put in its folders later are not in it.
look() finds them: the videos in a channel's folders (and in new folders named
like those: Marker 27 after Marker 26) that no channel plays yet, and for each
the channels it belongs in and its name there, which decides its place.  The
names follow the channel's own way of naming:

    01_hugo_Marker 1.mov                      the file
    Marker 01 - 01_hugo_Marker 1.mov          its folder, the file
    01 - Marker 01 - 01_hugo_Marker 1.mov     the person's number, folder, file
    Interviews/Marker 01/01_hugo_Marker 1.mov a folder added whole

Only a channel that has (nearly) everything from its folders gets the new ones,
not one that is a selection.  One that plays a single person gets that
person's.  Someone new gets a hidden channel if the others have one.
Nothing is written here: the page adds them, Save writes them.
"""
from __future__ import annotations

import os
import re
from collections import Counter

from ordering import VIDEO_RE, natural_key

FILE_RE = re.compile(r"^(\d+[a-z]?)_(?=.)", re.I)    # the person's number
PLACE = r"(\d+[a-z]?)"
MOST = 0.9                                           # "nearly everything"


def _file(real: str) -> tuple[str, str, str]:
    """(number or "", the rest, the person's word) of a file's name."""
    base = os.path.basename(real)
    m = FILE_RE.match(base)
    rest = base[m.end():] if m else base
    return (m[1].lower() if m else ""), rest, (re.split(r"[_.\s]", rest)[0] if m else "")


def person(real: str) -> tuple[str, str] | None:
    num, _, word = _file(real)
    return (num.lstrip("0") or "0", word.lower()) if num and word else None


def _shape(folder: str) -> str:
    return re.sub(r"\d+", "#", os.path.basename(folder).casefold())


class _Channel:
    """How a channel names its videos, and which it plays."""

    def __init__(self, videos: list):
        self.reals = {r for _, r in videos}
        self.dirs = {os.path.dirname(r) for r in self.reals}
        self.places: dict = {}                       # person → their place here ("10m")
        self.under: dict[str, str] = {}              # folder → what its videos' names begin with
        self.width = 0
        kinds: Counter = Counter()
        for name, real in videos:
            kinds[self._read(name, real)] += 1
        kind, n = kinds.most_common(1)[0] if kinds else ("", 0)
        self.kind = kind if n >= MOST * len(videos) else ""
        who = {person(r) for r in self.reals}
        self.only = next(iter(who)) if len(who) == 1 and len(self.dirs) > 1 else None

    def _read(self, name: str, real: str) -> str:
        base, folder = os.path.basename(real), os.path.basename(os.path.dirname(real))
        if "/" in name:
            if name.endswith("/" + base):
                self.under[os.path.dirname(real)] = name[:-len(base) - 1]
                return "under"
            return ""
        num, rest, _ = _file(real)
        file = f"{PLACE}_{re.escape(rest)}" if num else f"(){re.escape(rest)}"
        for kind, rx in (("file", file), ("folder", f"{re.escape(folder)} - {file}"),
                         ("person", f"(?P<k>{PLACE[1:-1]}) - {re.escape(folder)} - {file}")):
            m = re.fullmatch(rx, name, re.I)
            if m:
                at = m[m.re.groups]
                if at and person(real):
                    self.places.setdefault(person(real), at)
                if kind == "person":
                    self.width = max(self.width, len(re.match(r"\d+", m["k"])[0]))
                return kind
        return ""

    def folders(self, exists) -> set[str]:
        """Its folders, and new ones beside them that are named alike."""
        out = set(self.dirs)
        if self.kind in ("folder", "person", "under"):
            like = Counter((os.path.dirname(d), _shape(d)) for d in self.dirs if "#" in _shape(d))
            for (top, shape), n in like.items():
                if n > 1:
                    out |= {d for d in exists(top) if _shape(d) == shape}
        return out

    def takes(self, real: str) -> bool:
        return self.only is None or person(real) == self.only

    def whole(self, known: set) -> bool:
        """Does it play (nearly) all that any channel plays from its folders?"""
        all_ = [r for r in known if os.path.dirname(r) in self.dirs and self.takes(r)]
        return bool(self.kind) and len(self.reals) >= MOST * len(all_)

    def name(self, real: str) -> tuple[str, str] | None:
        """(name here, the folders it is under) of a new video; None: no place."""
        base, d = os.path.basename(real), os.path.dirname(real)
        folder = os.path.basename(d)
        if self.kind == "under":
            if d in self.under:
                return base, self.under[d]
            beside = next((u for x, u in self.under.items() if os.path.dirname(x) == os.path.dirname(d)
                           and u.split("/")[-1] == os.path.basename(x)), None)
            return None if beside is None else (base, "/".join([*beside.split("/")[:-1], folder]))
        num, rest, _ = _file(real)
        at = self.places.get(person(real), num and base[:len(num)])
        file = f"{at}_{rest}" if num else base
        if self.kind == "file":
            return file, ""
        if self.kind == "folder":
            return f"{folder} - {file}", ""
        if not num:
            return None
        n = re.match(r"\d+", at)[0]
        return f"{n.zfill(self.width)}{at[len(n):]} - {folder} - {file}", ""


def look(chans: dict, key: str, allowed=lambda p: True) -> dict:
    """The new videos of channel *key*'s folders; see the top.  *chans*:
    {channel: [(a video's name in it, its real path)]}, hidden ones "~name"."""
    if not chans.get(key):
        raise ValueError("this channel has no videos yet – add some first")

    def inside(d: str, want) -> list[str]:
        try:
            got = [os.path.realpath(e.path) for e in os.scandir(d) if not e.name.startswith(".") and want(e)]
        except OSError:
            return []
        return [p for p in got if allowed(p)]
    seen: dict[str, list] = {}

    def subfolders(d: str) -> list[str]:
        if d not in seen:
            seen[d] = inside(d, lambda e: e.is_dir())
        return seen[d]
    all_ = {k: _Channel(v) for k, v in chans.items() if v}
    known = set().union(*(c.reals for c in all_.values()))
    scope = all_[key].folders(subfolders)
    files = sorted({r for d in scope for r in inside(d, lambda e: e.is_file() and VIDEO_RE.search(e.name))
                    if VIDEO_RE.search(r)} - known, key=lambda r: [natural_key(p) for p in r.split(os.sep)])
    to = {k: c for k, c in all_.items() if c.whole(known)}
    where = {k: c.folders(subfolders) for k, c in to.items()}
    videos, used = [], set()
    for r in files:
        names = {}
        for k, c in to.items():
            if os.path.dirname(r) in where[k] and c.takes(r):
                got = c.name(r)
                if got:
                    names[k] = {"name": got[0], "under": got[1]}
                    used.add(k)
        num, _, word = _file(r)
        videos.append({"real": r, "folder": os.path.basename(os.path.dirname(r)), "number": num, "who": word, "names": names})

    # someone new: a hidden channel of their own, if (at least half of) the others have one
    folk = {p for r in known if os.path.dirname(r) in scope for p in [person(r)] if p}
    own = {c.only: k for k, c in to.items() if k.startswith("~") and c.only in folk}
    hidden = {}
    if len(folk) > 1 and len(own) * 2 >= len(folk):
        for v in videos:
            p = person(v["real"])
            if not p or p in folk:
                continue
            by = sorted(own, key=lambda q: natural_key(q[0]))
            before = [q for q in by if natural_key(q[0]) < natural_key(p[0])]
            like = own[(before or by)[-1]]
            got = all_[like].name(v["real"])
            if got:
                h = hidden.setdefault("|".join(p), {"who": v["who"], "number": v["number"], "like": like, "names": {}})
                h["names"][v["real"]] = {"name": got[0], "under": got[1]}
    return {"videos": videos, "channels": sorted(used, key=lambda k: (k.startswith("~"), natural_key(k))),
            "hidden": list(hidden.values()), "selection": key not in to,
            "known": sorted({p[1] for p in folk})}
