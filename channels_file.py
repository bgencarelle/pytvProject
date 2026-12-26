#!/usr/bin/env python3
"""
channels_file.py – movies/channels.json: every channel, in one file.

  {"format": 1,
   "videos":   {"Interviews/Marker 01/01_hugo.mov": {"us": 151360000, "size": 167459604}, …},
   "channels": {"1":  {"name": "Questions", …its settings…, "play": [
                         {"name": "Marker 01 - 01_hugo.mov", "file": "Interviews/Marker 01/01_hugo.mov"},
                         {"card": "Classic", "us": 5000000}, …]},
                "10": {"follow": "1", "shift": -21600, "name": "Questions EST"}},
   "hidden":   {"hugo": {"number": 87, "play": […], …}}}

"play" is what runs, in that order, cards included.  A video is named by its
place in movies/library, the same on every machine; its length ("us") is
measured once, on the machine whose setup page made the channels, and taken
as it is everywhere else.  An entry's "name" is what the setup page shows
and sorts by when it makes the order.  "us" in a video's entry: a length
of its own there, not the video's.

movies/library is the one place for the videos: a folder, or a link to one on
a bigger disk.  Videos used from elsewhere have a link there to their folder.
What is under it is up to each machine, and never part of channels.json.

Channels in the folders of before (movies/chan_01 …, hidden/<name>) are read
into the file once, when there is none; the folders are left as they are.

    .venv/bin/python channels_file.py [MOVIES]           # that, if it isn't done yet
    .venv/bin/python channels_file.py [MOVIES] --check   # is the file the same as the folders?
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time

from ordering import channel_videos, natural_key

FILE = "channels.json"
LIBRARY = "library"
CARDS = "cards"                          # the channels' own card pictures
HISTORY, KEEP = ".channels", 20          # the versions before
FORMAT = 1
PAUSE = "__PAUSE__"                      # channel_manager.PAUSE_SENTINEL
KEY_RE = re.compile(r"^(\d{1,3}|~[A-Za-z0-9][A-Za-z0-9_-]{0,39})$")
OLD_RE = re.compile(r"^chan_(\d+)$", re.IGNORECASE)
CARD_RE = re.compile(r"\.(?:png|jpe?g|webp|bmp|gif)$", re.IGNORECASE)


def read_json(fp: str) -> dict | None:
    try:
        with open(fp, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def safe(rel) -> bool:
    """A path that stays in its folder."""
    return isinstance(rel, str) and bool(rel) and not rel.startswith("/") and "\\" not in rel and "\0" not in rel \
        and not {"", ".", ".."} & set(rel.split("/"))


def check(data) -> dict:
    """*data* if it is what channels.json holds, else ValueError."""
    def bad(what):
        raise ValueError(f"not a {FILE} this version can read: {what}")

    if not isinstance(data, dict) or data.get("format") != FORMAT:
        bad("another format")
    for part in ("videos", "channels", "hidden"):
        if not isinstance(data.get(part), dict):
            bad(f"no {part}")

    def length(v):
        return isinstance(v, int) and not isinstance(v, bool) and v > 0
    for f, v in data["videos"].items():
        if not (safe(f) and isinstance(v, dict) and length(v.get("us"))):
            bad(f"video {f!r}")
    for key, c in items(data):
        if not (KEY_RE.match(key) and isinstance(c, dict) and isinstance(c.get("play", []), list)):
            bad(f"channel {key!r}")
        for e in c.get("play", []):
            if not isinstance(e, dict) or not (
                    safe(e.get("name")) and e.get("file") in data["videos"] and ("us" not in e or length(e["us"]))
                    if "file" in e else isinstance(e.get("card"), str) and length(e.get("us"))):
                bad(f"channel {key}: {e!r}")
    return data


def items(data: dict) -> list[tuple[str, dict]]:
    """(key, channel) of every one: "1", "2" … then "~name", the hidden ones."""
    return [*sorted(data["channels"].items(), key=lambda x: (len(x[0]), x[0])),
            *(("~" + n, c) for n, c in sorted(data["hidden"].items()))]


def dumps(data: dict) -> str:
    """One video and one entry a line: two versions compare line by line."""
    def j(x):
        return json.dumps(x, ensure_ascii=False)

    def rows(xs, pad):
        return ("\n" + ",\n".join(pad + x for x in xs) + "\n" + pad[:-1]) if xs else ""

    def chan(c):
        return "{" + rows([f"{j(k)}: {j(v)}" for k, v in c.items() if k != "play"]
                          + ([f'"play": [{rows([j(e) for e in c["play"]], "    ")}]'] if "play" in c else []), "   ") + "}"
    return ('{\n "format": ' + j(data["format"])
            + ',\n "videos": {' + rows([f"{j(f)}: {j(v)}" for f, v in data["videos"].items()], "  ") + "}"
            + "".join(f',\n "{part}": {{' + rows([f"{j(k)}: {chan(c)}" for k, c in sorted(
                data[part].items(), key=lambda x: natural_key(x[0]))], "  ") + "}" for part in ("channels", "hidden"))
            + "\n}\n")


class Store:
    """The channels of a movies folder.  .data is channels.json's contents;
    save() writes it, with the links in movies/library it needs."""

    def __init__(self, movies: str, data: dict | None = None):
        self.movies = os.path.realpath(movies)
        self.library = os.path.join(self.movies, LIBRARY)
        self.data = data or {"format": FORMAT, "videos": {}, "channels": {}, "hidden": {}}
        self.new: dict[str, str] = {}           # links to make: name in the library → folder
        self._tops: dict[str, str] | None = None
        self.pictures: dict[str, str] = {}      # card pictures to keep: name in movies/cards → file

    # ── channels ──
    def items(self) -> list[tuple[str, dict]]:
        return items(self.data)

    def get(self, key) -> dict | None:
        key = str(key)
        return self.data["hidden"].get(key[1:]) if key.startswith("~") else self.data["channels"].get(key)

    def put(self, key, chan: dict | None) -> None:
        """*chan* as channel *key* (None: no such channel any more)."""
        key = str(key)
        part, k = (self.data["hidden"], key[1:]) if key.startswith("~") else (self.data["channels"], key)
        if chan is None:
            part.pop(k, None)
        else:
            part[k] = chan

    def length(self, e: dict) -> int:
        return int(e.get("us") or self.data["videos"][e["file"]]["us"])

    def tidy(self) -> None:
        """Only the videos some channel plays, in order."""
        used = {e["file"] for _, c in self.items() for e in c.get("play", []) if "file" in e}
        v = self.data["videos"]
        self.data["videos"] = {f: v[f] for f in sorted(used, key=lambda f: [natural_key(p) for p in f.split("/")])}

    # ── videos ──
    def at(self, file: str) -> str:
        """Where the video *file* is here (there or not)."""
        top, _, rest = file.partition("/")
        if top in self.new:
            return os.path.join(self.new[top], rest)
        return os.path.join(self.library, *file.split("/"))

    def _links(self) -> dict[str, str]:
        """The library's links to folders: name → where it leads."""
        if self._tops is None:
            try:
                self._tops = {e.name: os.path.realpath(e.path) for e in os.scandir(self.library)
                              if e.is_symlink() and not e.name.startswith(".")}
            except OSError:
                self._tops = {}
        return {**self._tops, **self.new}

    def known(self, real: str) -> str | None:
        """The name of the file at *real* (a real path) in the library as it is."""
        lib = os.path.realpath(self.library)
        if real.startswith(lib + os.sep):
            return os.path.relpath(real, lib).replace(os.sep, "/")
        hit = max(((len(t), n, t) for n, t in self._links().items() if real.startswith(t + os.sep)), default=None)
        return f"{hit[1]}/{os.path.relpath(real, hit[2])}".replace(os.sep, "/") if hit else None

    def name(self, real: str, folder: str | None = None) -> str:
        """The same; a video outside the library gets a link to its folder
        there (*folder*: to that one, which holds it)."""
        got = self.known(real)
        if got:
            return got
        folder = folder or os.path.dirname(real)
        base = os.path.basename(folder).lstrip(".").replace("\\", "-") or "videos"
        n, i = base, 2
        while n in self.new or os.path.lexists(os.path.join(self.library, n)):
            n, i = f"{base} ({i})", i + 1
        self.new[n] = folder
        return self.known(real)

    def folders_for(self, reals) -> dict[str, str]:
        """{video outside the library: the folder to link for it}: one for all
        of them if they have one in common that isn't a whole disk or home."""
        out, dirs = {}, sorted({os.path.dirname(r) for r in reals if not self.known(r)}, key=len)
        if not dirs:
            return out
        top = os.path.commonpath(dirs)
        broad = top.count(os.sep) < 3 or (self.movies + os.sep).startswith(top + os.sep) or top == os.path.realpath(os.path.expanduser("~"))
        tops = [top] if not broad else []
        for d in dirs:
            if not any((d + os.sep).startswith(t + os.sep) for t in tops):
                tops.append(d)
        for r in reals:
            t = next((t for t in tops if r.startswith(t + os.sep)), None)
            if t:
                out[r] = t
        return out

    # ── a channel's own card picture ──
    def picture(self, name: str) -> str:
        """The file of the card picture *name*."""
        return self.pictures.get(name) or os.path.join(self.movies, CARDS, os.path.basename(name))

    def add_picture(self, fp: str) -> str:
        """The name the picture *fp* will have in movies/cards."""
        with open(fp, "rb") as f:
            sha = hashlib.sha1(f.read()).hexdigest()[:8]
        stem, ext = os.path.splitext(os.path.basename(fp))
        n = f"{re.sub(r'-[0-9a-f]{8}$', '', stem)[:60]}-{sha}{ext.lower()}"
        self.pictures[n] = fp
        return n

    # ── the file ──
    def save(self) -> None:
        self.tidy()
        text = dumps(check(self.data))
        if not os.path.islink(self.library):         # (a link to a bigger disk, maybe not plugged in now)
            os.makedirs(self.library, exist_ok=True)
        elif self.new and not os.path.isdir(self.library):
            raise ValueError(f"the library's folder {os.path.realpath(self.library)} isn't there – is its disk plugged in?")
        for n, folder in self.new.items():
            inside = folder.startswith(self.movies + os.sep)
            os.symlink(os.path.relpath(folder, os.path.realpath(self.library)) if inside else folder,
                       os.path.join(self.library, n))
        self.new, self._tops = {}, None
        for n, fp in self.pictures.items():
            dst = os.path.join(self.movies, CARDS, n)
            if not os.path.isfile(dst):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(fp, dst + ".part")
                os.replace(dst + ".part", dst)
        self.pictures = {}
        write(self.movies, text)


def write(movies: str, text: str) -> None:
    """*text* as channels.json, in one step; the one there is kept beside (HISTORY)."""
    fp = os.path.join(movies, FILE)
    try:
        with open(fp, encoding="utf-8") as f:
            if f.read() == text:
                return
        old = os.path.join(movies, HISTORY)
        os.makedirs(old, exist_ok=True)
        shutil.copy2(fp, os.path.join(old, time.strftime("channels-%Y%m%d-%H%M%S.json")))
        for n in sorted(n for n in os.listdir(old) if n.startswith("channels-"))[:-KEEP]:
            os.remove(os.path.join(old, n))
    except FileNotFoundError:
        pass
    tmp = f"{fp}.{os.getpid()}.tmp"              # (two services may start at once)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, fp)


def load(movies: str, write: bool = True) -> Store:
    """The channels of *movies*.  Without a channels.json: those of the
    folders of before, read into one (*write* False: only worked out).
    A channels.json that can't be read: ValueError, never other channels."""
    fp = os.path.join(movies, FILE)
    if os.path.exists(fp):
        try:
            with open(fp, encoding="utf-8") as f:
                return Store(movies, check(json.load(f)))
        except (OSError, ValueError) as e:
            raise ValueError(f"{fp}: {e} (the versions before are in {os.path.join(movies, HISTORY)})") from None
    s = from_folders(movies)
    if write and s.data["channels"] | s.data["hidden"]:
        s.save()
    return s


def load_to_start(movies: str, write: bool = True) -> Store:
    """The same, for a player that starts: a channels.json that can't be read
    (edited by hand, a bad disk) → the last version before that can be."""
    try:
        return load(movies, write)
    except ValueError as e:
        old = os.path.join(movies, HISTORY)
        for n in sorted(os.listdir(old) if os.path.isdir(old) else [], reverse=True):
            try:
                s = Store(movies, check(read_json(os.path.join(old, n))))
            except ValueError:
                continue
            print(f"⚠ {e}\n⚠ playing {n} instead", file=sys.stderr, flush=True)
            return s
        raise


# ── the folders of before ─────────────────────────────────────────────────
def old_folders(movies: str) -> dict[str, str]:
    """{key: folder} – chan_01 …, hidden/<name>."""
    out = {}
    if os.path.isdir(movies):
        for e in sorted(os.scandir(movies), key=lambda e: e.name):
            if e.is_dir() and OLD_RE.match(e.name):
                out.setdefault(str(int(OLD_RE.match(e.name)[1])), e.path)
    hidden = os.path.join(movies, "hidden")
    if os.path.isdir(hidden):
        for e in sorted(os.scandir(hidden), key=lambda e: e.name):
            if e.is_dir() and KEY_RE.match("~" + e.name):
                out["~" + e.name] = e.path
    return out


def from_folders(src: str, movies: str | None = None) -> Store:
    """The channels of the folders under *src*, for the movies folder
    *movies* (else *src*); nothing is written.  A playlist.json is taken as
    it is, entry by entry; a folder without one is worked out as ever."""
    from playlist_builder import build
    src = os.path.realpath(src)
    s = Store(movies or src)
    raw, reals, todo = {}, {}, []

    def real(fp):
        r = os.path.realpath(fp)                 # (*src* unpacked elsewhere: as if in *movies*)
        return s.movies + r[len(src):] if r.startswith(src + os.sep) else r
    for key, d in old_folders(src).items():
        st = read_json(os.path.join(d, "channel.json")) or {}
        pl = {} if st.get("follow") else read_json(os.path.join(d, "playlist.json")) or {}
        try:
            parts = pl["files"], [int(us) for us in pl["durations_us"]], pl.get("cards") or [""] * len(pl["files"])
            rows = list(zip(*parts)) if len({len(x) for x in parts}) == 1 else []
        except (KeyError, TypeError, ValueError):
            rows = []
        if not rows and not st.get("follow"):
            rows = [(rel, 0, "") for rel in channel_videos(d, src)]
            if not rows and not st.get("hold"):
                continue                         # an empty folder
            todo.append(key)
        play = []
        for rel, us, card in rows:
            if rel == PAUSE:
                play.append({"card": str(card or "Classic"), "us": us})
            else:
                r = reals[(key, rel)] = real(os.path.join(d, rel))
                play.append({"name": rel, "file": r, **({"us": us} if us else {})})
        card = st.get("card")
        if isinstance(card, str) and CARD_RE.search(card) and os.path.isfile(os.path.join(d, os.path.basename(card))):
            st["card"] = s.add_picture(os.path.join(d, os.path.basename(card)))
        else:
            st.pop("card", None)
        raw[key] = {**st, **({} if st.get("follow") else {"play": play})}
    where = s.folders_for(list(reals.values()))
    for key, c in raw.items():
        for e in c.get("play", []):
            if "file" in e:
                r = e["file"]
                e["file"] = f = s.name(r, where.get(r))
                us = e.pop("us", 0)
                v = s.data["videos"].setdefault(f, {"us": us, "size": _size(r)})
                if us and not v["us"]:
                    v["us"] = us
                elif us and v["us"] != us:
                    e["us"] = us                 # another length in this channel: kept
        s.put(key, c)
    if todo:
        build(s, only=todo)
    s.tidy()
    return s


def _size(fp: str) -> int | None:
    try:
        return os.stat(fp).st_size
    except OSError:
        return None


def same_as_folders(movies: str) -> list[str]:
    """What differs between channels.json and the folders of before: for every
    channel its videos (the files themselves), names, lengths, cards, settings."""
    a, out = load(movies, write=False), []
    want = {}
    for key, d in old_folders(movies).items():
        st = read_json(os.path.join(d, "channel.json")) or {}
        pl = {} if st.get("follow") else read_json(os.path.join(d, "playlist.json")) or {}
        if pl or st.get("follow"):
            want[key] = (st, [(PAUSE if f == PAUSE else f, None if f == PAUSE else os.path.realpath(os.path.join(d, f)), int(us), c)
                              for f, us, c in zip(pl.get("files", []), pl.get("durations_us", []), pl.get("cards", []))])
    have = dict(a.items())
    for key in sorted(want.keys() | have.keys()):
        if key not in want or key not in have:
            out.append(f"{key}: only in {'the file' if key in have else 'the folders'}")
            continue
        st, rows = want[key]
        c = have[key]
        got = [(PAUSE, None, e["us"], e["card"]) if "card" in e else
               (e["name"], os.path.realpath(a.at(e["file"])), a.length(e), "") for e in c.get("play", [])]
        if got != rows:
            i = next((i for i, (x, y) in enumerate(zip(got, rows)) if x != y), min(len(got), len(rows)))
            out.append(f"{key}: entry {i + 1} of {len(rows)} differs")
        if {k: v for k, v in c.items() if k not in ("play", "card")} != {k: v for k, v in st.items() if k != "card"}:
            out.append(f"{key}: its settings differ")
    return out


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        movies = args[0]
    else:
        import config
        movies = config.MOVIES_PATH
    movies = os.path.abspath(movies)
    if not os.path.isdir(movies):
        print(f"no movies folder at {movies}", file=sys.stderr)
        return 2
    try:
        had = os.path.exists(os.path.join(movies, FILE))
        if "--check" in sys.argv:
            diff = same_as_folders(movies)
            print("\n".join(f"⚠ {x}" for x in diff) or "the same as the folders")
            return 1 if diff else 0
        s = load(movies)
    except ValueError as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 1
    n = len(s.items())
    print(f"{FILE}: {n} channels, {len(s.data['videos'])} videos" + ("" if had or not n else " – read from the folders"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
