"""
channel_bundle.py – carry the channels from one PyTV machine to another.

The web server (browser player) and a local player (main.py, offline) each
have their own movies folder; for them to show the same channel at the same
moment they need the same channels: the same videos in the same order with
the same lengths, the same cards, the same settings.  An *export* is a zip
of all that – everything but the videos themselves, which are copied to the
other machine as they are (rsync, a disk):

  manifest.json   the site's settings (movies/pytv.json, without the remote
                  key), and per channel: its folder, channel.json, its
                  playlist (entries, lengths, cards), what each link in the
                  folder pointed at (path, size), and its timeline id
  fonts/, sounds/ the files in movies/fonts and movies/sounds the settings use
  cards/<dir>/    each channel's card image

An *import* finds every video again on this machine – at the same place in
the movies folder, at the same absolute path, at the same path under a
library folder (the longest tail of the old path that exists here), or by
its name and size anywhere in the library folders – links it into the
channel folder as configure.py would, writes the settings and the exported
playlist (with the exported lengths: the builder keeps them for files of
the same size), and then checks each channel's timeline id against the
export's.  A channel whose id matches plays in step with the other machine.

Real files in a channel folder are never deleted or overwritten; only links
and the settings files there are replaced.  Channels here that the export
doesn't have are left as they are (remove_others=True: their links and
settings go, real files stay).

    python3 utilities/channels_sync.py export channels.zip
    python3 utilities/channels_sync.py import channels.zip --library /media/videos   # a dry run
    python3 utilities/channels_sync.py import channels.zip --library /media/videos --apply
    python3 utilities/channels_sync.py ids          # this machine's timeline ids
"""
from __future__ import annotations

import io
import json
import os
import re
import time
import zipfile

from channel_manager import (CHANGED_STAMP, HIDDEN_DIR, PAUSE_SENTINEL, ChannelManager,
                             timeline_id)
from ordering import VIDEO_RE, channel_videos

FORMAT = "pytv-channels"
VERSION = 1
CHAN_RE = re.compile(r"^chan_(\d+)$", re.IGNORECASE)
CARD_RE = re.compile(r"^card\.(?:png|jpe?g|gif|webp|bmp)$", re.IGNORECASE)
SETTINGS = "channel.json"
PLAYLIST = "playlist.json"
FONT_DIR, SOUND_DIR = "fonts", "sounds"
CARD_DIR = "cards"                      # imported card images (movies/cards/<dir>/)
PRIVATE = ("remote_key",)               # site settings that stay on their machine
MAX_ZIP = 512 * 1024 * 1024            # an import bigger than this is refused


# ── what is where ──────────────────────────────────────────────────────────
def channel_dirs(root: str) -> dict[str, str]:
    """{"chan_01": path, "hidden/<name>": path} – every channel folder."""
    out = {}
    for ent in sorted(os.scandir(root), key=lambda e: e.name):
        if ent.is_dir() and CHAN_RE.match(ent.name):
            out[ent.name] = ent.path
    hidden = os.path.join(root, HIDDEN_DIR)
    if os.path.isdir(hidden):
        for ent in sorted(os.scandir(hidden), key=lambda e: e.name):
            if ent.is_dir() and not ent.name.startswith("."):
                out[f"{HIDDEN_DIR}/{ent.name}"] = ent.path
    return out


def _key_of(cm: ChannelManager, key: str):
    """The loaded channel of a folder key ("chan_07", "hidden/x")."""
    m = CHAN_RE.match(key)
    if m:
        return cm.channels.get(int(m.group(1)))
    return cm.hidden.get(key.split("/", 1)[1]) if key.startswith(HIDDEN_DIR + "/") else None


def timeline_ids(root: str) -> dict[str, str]:
    """{folder key: timeline id} of every channel that plays something."""
    cm = ChannelManager(root)
    out = {}
    for key in channel_dirs(root):
        chan = _key_of(cm, key)
        if chan is not None and chan.files:
            out[key] = timeline_id(chan)
    return out


def _read_json(fp: str) -> dict | None:
    try:
        with open(fp, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _size(fp: str) -> int | None:
    try:
        return os.stat(fp).st_size
    except OSError:
        return None


def _named_files(obj, key: str) -> set[str]:
    """Every string value of *key* anywhere in a settings tree (fonts, sounds)."""
    out: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key and isinstance(v, str) and v:
                out.add(os.path.basename(v))
            else:
                out |= _named_files(v, key)
    elif isinstance(obj, list):
        for v in obj:
            out |= _named_files(v, key)
    return out


# ── export ─────────────────────────────────────────────────────────────────
def export_bundle(root: str) -> bytes:
    """The channels of the movies folder *root* as a zip (see the top)."""
    root = os.path.realpath(root)
    site = _read_json(os.path.join(root, "pytv.json")) or {}
    site = {k: v for k, v in site.items() if k not in PRIVATE}
    ids = timeline_ids(root)
    chans, settings_all = [], [site]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for key, d in channel_dirs(root).items():
            st = _read_json(os.path.join(d, SETTINGS))
            pl = _read_json(os.path.join(d, PLAYLIST))
            entries, card = [], None
            for name in sorted(os.listdir(d)):
                fp = os.path.join(d, name)
                if name in (SETTINGS, PLAYLIST) or name.startswith("."):
                    continue
                real = os.path.realpath(fp)
                if CARD_RE.match(name):
                    if os.path.isfile(real):
                        card = name
                        z.write(real, f"{CARD_DIR}/{key}/{name}")
                    continue
                is_dir = os.path.isdir(real)
                if not is_dir and not VIDEO_RE.search(name):
                    continue
                e = {"name": name, "link": os.path.islink(fp), "dir": is_dir, "real": real,
                     "in_movies": (os.path.relpath(real, root)
                                   if os.path.commonpath([real, root]) == root else None)}
                if is_dir:
                    # its videos, to know the folder again by what is in it
                    e["videos"] = [[r, _size(os.path.join(real, r))] for r in channel_videos(real, root)]
                else:
                    e["size"] = _size(real)
                entries.append(e)
            if not entries and not (st and st.get("follow")):
                continue                                  # an empty folder
            playlist = None
            if pl and isinstance(pl.get("files"), list):
                playlist = {k: pl.get(k) for k in ("files", "durations_us", "start_us", "total_us", "cards")}
            chans.append({"dir": key, "settings": st, "card": card, "entries": entries,
                          "playlist": playlist, "tl": ids.get(key)})
            if st:
                settings_all.append(st)
        # the fonts and sounds the settings name (card templates, captions,
        # badges, titles, guides, start screen)
        for sub, key in ((FONT_DIR, "font"), (SOUND_DIR, "sound")):
            for name in sorted(_named_files(settings_all, key)):
                fp = os.path.join(root, sub, name)
                if os.path.isfile(fp):
                    z.write(fp, f"{sub}/{name}")
        z.writestr("manifest.json", json.dumps({
            "format": FORMAT, "version": VERSION, "made": time.strftime("%Y-%m-%d %H:%M:%S %z"),
            "site": site, "channels": chans}, indent=1))
    return buf.getvalue()


# ── finding the videos again ───────────────────────────────────────────────
class _Finder:
    """Where a video (or folder of them) from the other machine is here."""

    def __init__(self, root: str, libraries: list[str]):
        self.root = os.path.realpath(root)
        self.libs = [os.path.realpath(p) for p in [root, *libraries] if os.path.isdir(p)]
        self._by_name: dict | None = None

    def _index(self) -> dict:
        """name → [paths] of every file and folder under the libraries (once)."""
        if self._by_name is None:
            self._by_name = {}
            seen = set()
            for lib in self.libs:
                for top, dirs, files in os.walk(lib, followlinks=True):
                    rt = os.path.realpath(top)
                    if rt in seen:
                        dirs[:] = []
                        continue
                    seen.add(rt)
                    dirs[:] = [x for x in dirs if not x.startswith(".")]
                    for n in files + dirs:
                        self._by_name.setdefault(n, []).append(os.path.join(top, n))
        return self._by_name

    @staticmethod
    def _same(e: dict, p: str) -> bool:
        if e["dir"]:
            if not os.path.isdir(p):
                return False
            want = {r: s for r, s in e.get("videos") or []}
            have = {r: _size(os.path.join(p, r)) for r in want}
            return all(have[r] == s for r, s in want.items())
        return os.path.isfile(p) and (e.get("size") is None or _size(p) == e["size"])

    def find(self, e: dict) -> tuple[str | None, str]:
        """(path here, how it was found) – (None, why not)."""
        if e.get("in_movies"):
            p = os.path.join(self.root, e["in_movies"])
            if self._same(e, p):
                return p, "same place in the movies folder"
        if self._same(e, e["real"]):
            return e["real"], "same path"
        parts = [x for x in e["real"].split("/") if x]
        for k in range(len(parts) - 1, 0, -1):          # the longest tail first
            tail = os.path.join(*parts[-k:])
            for lib in self.libs:
                p = os.path.join(lib, tail)
                if self._same(e, p):
                    return p, f"…/{tail}"
        name = os.path.basename(e["real"])
        hits = [p for p in self._index().get(name, []) if self._same(e, p)]
        if hits:
            return sorted(hits, key=len)[0], "by name and size"
        return None, ("a folder with the same videos" if e["dir"] else "a file of the same name and size") + " is not here"


# ── import ─────────────────────────────────────────────────────────────────
def read_bundle(data: bytes) -> tuple[dict, zipfile.ZipFile]:
    if len(data) > MAX_ZIP:
        raise ValueError("that export is too big")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        man = json.loads(z.read("manifest.json"))
    except (zipfile.BadZipFile, KeyError, ValueError) as e:
        raise ValueError(f"not a PyTV channel export ({e})") from None
    if man.get("format") != FORMAT or int(man.get("version", 0)) > VERSION:
        raise ValueError("not a PyTV channel export this version can read")
    for c in man.get("channels") or []:                  # nothing outside the movies folder
        d = str(c.get("dir", ""))
        if not (CHAN_RE.match(d) or re.fullmatch(rf"{HIDDEN_DIR}/[^/\\.][^/\\]*", d)):
            raise ValueError(f"bad channel folder in the export: {d!r}")
        for e in c.get("entries") or []:
            n = str(e.get("name", ""))
            if not n or "/" in n or "\\" in n or n.startswith("."):
                raise ValueError(f"bad file name in the export: {n!r}")
    return man, z


def plan_import(root: str, data: bytes, libraries: list[str] = (),
                remove_others: bool = False) -> dict:
    """What an import would do here, nothing changed: per channel, each
    video found (and how) or missing; channels here it doesn't have."""
    man, _ = read_bundle(data)
    f = _Finder(root, list(libraries))
    here = channel_dirs(root)
    out = {"made": man.get("made"), "channels": [], "others": [], "remove_others": remove_others}
    for c in man["channels"]:
        found, missing = [], []
        for e in c["entries"]:
            p, how = f.find(e)
            (found if p else missing).append({"name": e["name"], "path": p, "how": how})
        out["channels"].append({"dir": c["dir"], "tl": c.get("tl"), "exists": c["dir"] in here,
                                "follow": (c.get("settings") or {}).get("follow"),
                                "found": found, "missing": missing})
    want = {c["dir"] for c in man["channels"]}
    out["others"] = [k for k in here if k not in want and _has_content(here[k])]
    return out


def _has_content(d: str) -> bool:
    return any(not n.startswith(".") and n not in (PLAYLIST,) for n in os.listdir(d))


def _clear(d: str, notes: list) -> set[str]:
    """Links and settings out of a channel folder; real files stay (their names)."""
    kept = set()
    for n in os.listdir(d):
        fp = os.path.join(d, n)
        if os.path.islink(fp) or n in (SETTINGS, PLAYLIST):
            os.remove(fp)
        elif not n.startswith("."):
            kept.add(n)
    if kept:
        notes.append(f"{os.path.basename(d)}: kept {len(kept)} real file(s) that were there")
    return kept


def _link(target: str, at: str, root: str) -> None:
    """A link as configure.py makes them: relative inside the movies folder."""
    real = os.path.realpath(target)
    if os.path.commonpath([real, root]) == root:
        real = os.path.relpath(real, os.path.realpath(os.path.dirname(at)))
    os.symlink(real, at)


def apply_import(root: str, data: bytes, libraries: list[str] = (), site: bool = True,
                 remove_others: bool = False) -> dict:
    """Import (see the top).  Returns the plan, notes and, per channel,
    whether its timeline id now matches the export's."""
    root = os.path.realpath(root)
    plan = plan_import(root, data, libraries, remove_others)
    man, z = read_bundle(data)
    notes: list[str] = []
    found = {c["dir"]: {x["name"]: x["path"] for x in c["found"]} for c in plan["channels"]}

    if site:                                              # the site's settings
        sp = os.path.join(root, "pytv.json")
        old = _read_json(sp) or {}
        new = {**man.get("site", {}), **{k: old[k] for k in PRIVATE if k in old}}
        with open(sp, "w", encoding="utf-8") as fh:
            json.dump(new, fh, indent=2)
    for name in z.namelist():                             # fonts, sounds
        sub, _, base = name.partition("/")
        if sub in (FONT_DIR, SOUND_DIR) and base and "/" not in base and not base.startswith("."):
            dst = os.path.join(root, sub, base)
            blob = z.read(name)
            try:
                with open(dst, "rb") as fh:
                    if fh.read() == blob:
                        continue
            except OSError:
                pass
            if os.path.exists(dst):
                notes.append(f"{sub}/{base} replaced by the export's")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as fh:
                fh.write(blob)

    for c in man["channels"]:
        d = os.path.join(root, *c["dir"].split("/"))
        os.makedirs(d, exist_ok=True)
        kept = _clear(d, notes)
        sizes = {}
        for e in c["entries"]:
            p = found[c["dir"]].get(e["name"])
            if not p:
                continue
            if e["name"] in kept:
                notes.append(f"{c['dir']}: {e['name']} is a real file here – left as it is")
                continue
            _link(p, os.path.join(d, e["name"]), root)
            if not e["dir"]:
                sizes[e["name"]] = e.get("size")
        if c.get("card"):
            img = f"{CARD_DIR}/{c['dir']}/{c['card']}"
            if img in z.namelist():
                cd = os.path.join(root, CARD_DIR, *c["dir"].split("/"))
                os.makedirs(cd, exist_ok=True)
                with open(os.path.join(cd, c["card"]), "wb") as fh:
                    fh.write(z.read(img))
                if c["card"] not in kept:
                    _link(os.path.join(cd, c["card"]), os.path.join(d, c["card"]), root)
        if c.get("settings"):
            with open(os.path.join(d, SETTINGS), "w", encoding="utf-8") as fh:
                json.dump(c["settings"], fh, indent=2)
        pl = c.get("playlist")
        if pl:
            # the other machine's lengths, kept: a file of the same size is
            # taken as the same file, so the builder doesn't measure it again
            probe = {}
            for rel, dur in zip(pl["files"], pl["durations_us"]):
                if rel == PAUSE_SENTINEL:
                    continue
                fp = os.path.join(d, rel)
                try:
                    stt = os.stat(fp)
                except OSError:
                    continue
                top = rel.split("/", 1)[0]
                want = sizes.get(top) if "/" not in rel else next(
                    (s for e in c["entries"] if e["name"] == top
                     for r, s in e.get("videos") or [] if r == rel.split("/", 1)[1]), None)
                if want is None or want == stt.st_size:
                    probe[rel] = [stt.st_size, stt.st_mtime_ns, int(dur)]
            with open(os.path.join(d, PLAYLIST), "w", encoding="utf-8") as fh:
                json.dump({**pl, "probe": probe}, fh, indent=2)

    if remove_others:
        for k in plan["others"]:
            _clear(os.path.join(root, *k.split("/")), notes)
            notes.append(f"{k}: emptied (not in the export)")

    from playlist_builder import build_all_playlists     # cards, followers – the usual rules
    build_all_playlists(root)
    ids = timeline_ids(root)
    for c in plan["channels"]:
        c["tl_here"] = ids.get(c["dir"])
        c["same"] = bool(c["tl"]) and c["tl"] == c["tl_here"]
    with open(os.path.join(root, CHANGED_STAMP), "w") as fh:   # running players reload
        fh.write(f"{time.time()}\n")
    plan["notes"] = notes
    return plan


def report(plan: dict) -> str:
    """The plan (or what was done) as text."""
    lines = [f"export made {plan.get('made') or '?'}"]
    for c in plan["channels"]:
        n, m = len(c["found"]), len(c["missing"])
        state = ""
        if "same" in c:
            state = "  ✓ same timeline" if c["same"] else f"  ✗ timeline differs ({c.get('tl_here')} here, {c['tl']} there)"
        what = f"follows {c['follow']}" if c.get("follow") else f"{n} of {n + m} found"
        lines.append(f"{c['dir']:<24} {what}{' (new here)' if not c['exists'] else ''}{state}")
        for x in c["missing"][:5]:
            lines.append(f"    missing: {x['name']} – {x['how']}")
        if m > 5:
            lines.append(f"    … and {m - 5} more missing")
    if plan["others"]:
        lines.append(("emptied" if plan.get("remove_others") and "notes" in plan else "not in the export, left as they are")
                     + ": " + ", ".join(plan["others"]))
    lines += plan.get("notes", [])
    return "\n".join(lines)
