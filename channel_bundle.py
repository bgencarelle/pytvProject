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

With the videos (export_folder / import_folder): a folder holding the zip,
the chosen copy sizes and/or the originals (see "an export folder" below);
the import adds the copies to movies/.web, and a video whose original is
nowhere here plays from its copies ("copy only").  plays() says what each
video plays here next to what it plays there.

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
import shutil
import time
import zipfile

from channel_manager import (CHANGED_STAMP, HIDDEN_DIR, PAUSE_SENTINEL, ChannelManager,
                             normalize_max_quality, timeline_id)
from ordering import VIDEO_RE, WEB_DIR, WEB_INDEX, channel_videos, copy_path, local_file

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


def timeline_ids(root: str, write: bool = True) -> dict[str, str]:
    """{folder key: timeline id} of every channel that plays something
    (*write*: as ChannelManager's – False: no missing playlist written)."""
    cm = ChannelManager(root, write=write)
    out = {}
    for key in channel_dirs(root):
        chan = _key_of(cm, key)
        if chan is not None and chan.files:
            out[key] = timeline_id(chan)
    return out


def pick_channels(root: str, want, keys=None) -> list[str] | None:
    """The folder keys of the channels named in *want* (None: all): "3",
    "03", "chan_03", "hidden/EMC" or "EMC" (a hidden one).  A name that
    is none of them is an error.  *keys*: the channels to pick from (an
    export's), else those of the movies folder *root*."""
    if want is None:
        return None
    here = channel_dirs(root) if keys is None else list(keys)
    out = []
    for w in ([want] if isinstance(want, str) else want):
        for x in str(w).split(","):
            x = x.strip()
            if not x:
                continue
            key = (f"chan_{int(x):02d}" if x.isdigit() else x if x in here
                   else f"{HIDDEN_DIR}/{x}")
            if key not in here:
                raise ValueError(f"no channel {x!r} here")
            if key not in out:
                out.append(key)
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


def _century(root: str) -> list[str]:
    """The words' fonts in movies/fonts (captions.FONT_KEYS), and their italics."""
    import captions
    d, out = os.path.join(root, FONT_DIR), []
    for key in captions.FONT_KEYS.values():
        fp = os.path.join(d, key)
        if os.path.isfile(fp):
            out += [key, *(os.path.basename(x) for x in captions.font_faces(fp).values())]
    return out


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
def export_bundle(root: str, channels: list[str] | None = None, quality: str | None = None,
                  write: bool = True) -> bytes:
    """The channels of the movies folder *root* as a zip (see the top);
    *channels*: only these folder keys (pick_channels), else all.
    *quality*: this machine's LOCAL_QUALITY, to record what it plays.
    *write*: False – a channel without playlist.json is worked out, not
    written (nothing in *root* changes)."""
    root = os.path.realpath(root)
    if quality is None:
        import config
        quality = getattr(config, "LOCAL_QUALITY", "source")
    site = _read_json(os.path.join(root, "pytv.json")) or {}
    site = {k: v for k, v in site.items() if k not in PRIVATE}
    ids = timeline_ids(root, write)
    chans, settings_all = [], [site]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for key, d in channel_dirs(root).items():
            if channels is not None and key not in channels:
                continue
            st = _read_json(os.path.join(d, SETTINGS))
            pl = _read_json(os.path.join(d, PLAYLIST))
            if pl is None and not write and not (st or {}).get("follow"):
                from playlist_builder import channel_playlist
                pl = channel_playlist(d, root)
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
            if not entries and not (st and (st.get("follow") or st.get("hold"))):
                continue                                  # an empty folder
            playlist = None
            if pl and isinstance(pl.get("files"), list):
                playlist = {k: pl.get(k) for k in ("files", "durations_us", "start_us", "total_us", "cards")}
            chans.append({"dir": key, "settings": st, "card": card, "entries": entries,
                          "playlist": playlist, "tl": ids.get(key),
                          "videos": _videos(d, pl, root, quality)})
            if st:
                settings_all.append(st)
        # the fonts and sounds the settings name (card templates, captions,
        # badges, titles, guides, start screen)
        for sub, key in ((FONT_DIR, "font"), (SOUND_DIR, "sound")):
            # (the fonts: Century Schoolbook and its styles, always)
            names = _named_files(settings_all, key) | (set(_century(root)) if key == "font" else set())
            for name in sorted(names):
                fp = os.path.join(root, sub, name)
                if os.path.isfile(fp):
                    z.write(fp, f"{sub}/{name}")
        z.writestr("manifest.json", json.dumps({
            "format": FORMAT, "version": VERSION, "made": time.strftime("%Y-%m-%d %H:%M:%S %z"),
            "site": site, "channels": chans}, indent=1))
    return buf.getvalue()


def _videos(d: str, pl: dict | None, root: str, quality: str) -> list[dict]:
    """Each video the channel plays, once: its place in the folder (rel),
    its real path here (key – how movies/.web/index.json knows it), its
    length as played and what this machine plays for it."""
    out, seen = [], set()
    if not pl or not isinstance(pl.get("files"), list):
        return out
    for rel, dur in zip(pl["files"], pl.get("durations_us") or []):
        if rel == PAUSE_SENTINEL or rel in seen:
            continue
        seen.add(rel)
        fp = os.path.join(d, rel)
        out.append({"rel": rel, "key": os.path.realpath(fp), "dur_us": int(dur), "size": _size(fp),
                    "plays": local_file(fp, quality, root)[1]})
    return out


# ── with the videos: an export folder ─────────────────────────────────────
#
#   <out>/channels.zip      the bundle above (always)
#   <out>/copies.json       per video (by its real path there): its index entry,
#                           only the sizes exported, its length and captions
#   <out>/pytv-copies/…     the copies, named as in movies/.web
#   <out>/originals/…       the originals (videos "source"), by their real path
#
# Files are hard-linked when on the same disk, else copied; one already
# there with the same size is skipped, so a run can be repeated or resumed.
BUNDLE_ZIP = "channels.zip"
COPIES_JSON = "copies.json"
COPIES_DIR = "pytv-copies"
ORIGINALS_DIR = "originals"
COPIES_FORMAT = "pytv-copies"


def parse_videos(spec) -> tuple[list[str] | str, bool]:
    """*spec* ("none", "source", "480", "720,480", "copies", "all", "web",
    "plays:480", "web+source", "plays:480+source") → (copy sizes – a list,
    "all", "web" or "plays:480" – , and the originals too?).  "web": what the browser player sends (web_needs),
    nothing else; "plays:480": what a local player set to LOCAL_QUALITY 480
    plays (needs(): a copy up to 480, or the original where it is no
    bigger), nothing else."""
    sp = str(spec or "").strip().lower()
    # "web+source", "plays:480+source": that, and every original too
    plus = sp.endswith("+source") and (sp.startswith("web") or sp.startswith("plays:"))
    if plus:
        sp = sp[:-len("+source")]
    if sp == "web":
        return "web", plus
    if sp.startswith("plays:"):
        q = sp.split(":", 1)[1].rstrip("p")
        if not (q.isdigit() and 100 <= int(q) <= 4320):
            raise ValueError(f"--videos plays:{q}: a height, e.g. plays:480")
        return f"plays:{q}", plus
    sizes, source = [], False
    for x in str(spec or "none").lower().replace(" ", "").split(","):
        x = x.rstrip("p")
        if x in ("", "none"):
            continue
        if x == "web":
            raise ValueError("--videos web goes alone")
        if x == "source":
            source = True
        elif x in ("all", "copies"):
            sizes, source = "all", source or x == "all"
        elif x.isdigit():
            if sizes != "all":
                sizes.append(x)
        else:
            raise ValueError(f"--videos: {x!r} is not none, source, copies, all, web or a height")
    return sizes, source


def web_needs(rungs: dict, there: bool, cap: str) -> tuple[list[str], bool]:
    """What the browser player (web_player.py) can send for one video whose
    copies are *rungs* ({rung: entry}, usable ones) and whose original is
    *there*, with the best picture *cap* (pytv.json "max_quality"):
    (the copies, the original too?).  "source": every copy, the original;
    a height: every copy up to it (none: its lightest), the original only
    if it has no copies (web_player capped(), offered())."""
    sizes = sorted((r for r in rungs if str(r).isdigit()), key=int, reverse=True)
    if cap == "source" or not str(cap).isdigit():
        return sizes, there
    fit = [r for r in sizes if int(r) <= int(cap)]
    return (fit or sizes[-1:]), there and not sizes


STATIC_DIR = "static"
STATIC_FILES = ("static_video.mp4", "static_video.json")   # the local player's static (and how it was made)


def _put(src: str, dst: str, tally: dict, mode: str = "copy") -> bool:
    """*src* at *dst* – a hard link, else (on another disk) by *mode*: "copy",
    "symlink" (a staging folder rsync -L reads through: no space taken) or
    "move" (out of a staging folder: never two copies at once) – unless one
    the same size is there.  True if it was put there now."""
    size = os.stat(src).st_size
    if os.path.isfile(dst) and os.stat(dst).st_size == size:
        tally["skipped"] += 1
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".part"
    if os.path.lexists(tmp):
        os.remove(tmp)
    try:
        os.link(src, tmp)
    except OSError:
        if mode == "symlink":
            os.symlink(os.path.realpath(src), tmp)
        elif mode == "move":
            shutil.move(src, tmp)
        else:
            shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    tally["files"] += 1
    tally["bytes"] += size
    return True


def _in(base: str, rel: str) -> str | None:
    """*rel* inside *base*, or None if it would lead outside."""
    parts = str(rel or "").replace("\\", "/").split("/")
    if not rel or os.path.isabs(rel) or ".." in parts or "" in parts:
        return None
    return os.path.join(base, *parts)


def _load_index(root: str) -> dict:
    d = _read_json(os.path.join(root, WEB_DIR, WEB_INDEX))
    return d or {}


def export_folder(root: str, out: str, channels: list[str] | None = None, videos="none",
                  log=None, static: bool = False, links: bool = False) -> dict:
    """The channels (see the top) and, by *videos* (parse_videos), their
    copies and/or originals, into the folder *out*; *static*: the local
    player's static video too (<out>/static/).  Returns a summary: files
    and bytes put there, skipped, the sizes some videos lack, by kind
    ("480p copies", "originals", "captions", "static": [n, bytes]), each
    file (its path in *out*, bytes) and each original needed but not here.
    *links*: a file on another disk is put there as a symlink, not copied
    (a staging folder that rsync --copy-links sends: pytv_clone.py)."""
    import captions
    root = os.path.realpath(root)
    sizes, source = parse_videos(videos)
    os.makedirs(out, exist_ok=True)
    data = export_bundle(root, channels)
    with open(os.path.join(out, BUNDLE_ZIP), "wb") as f:
        f.write(data)
    man, _ = read_bundle(data)
    tally = {"files": 0, "bytes": 0, "skipped": 0}
    summary = {"channels": [c["dir"] for c in man["channels"]], "videos": 0, "lack": {}, "tally": tally,
               "zip": os.path.join(out, BUNDLE_ZIP), "no_copies": 0, "no_original": 0,
               "kinds": {}, "files": [], "missing": []}

    def put(src_fp, dst_fp, kind):
        _put(src_fp, dst_fp, tally, "symlink" if links else "copy")
        n = os.stat(src_fp).st_size
        k = summary["kinds"].setdefault(kind, [0, 0])
        k[0] += 1
        k[1] += n
        summary["files"].append((os.path.relpath(dst_fp, out), n))

    if static:
        for name in STATIC_FILES:
            fp = os.path.join(root, name)
            if os.path.isfile(fp):
                put(fp, os.path.join(out, STATIC_DIR, name), "static")
    if not sizes and not source:
        _prune(out, summary["files"], drop_json=True)
        return summary
    cap = "source"
    if sizes == "web":
        cap = normalize_max_quality((man.get("site") or {}).get("max_quality"))
    index = _load_index(root)
    cdir = os.path.join(out, COPIES_DIR)
    entries: dict = {}
    for c in man["channels"]:
        for v in c.get("videos") or []:
            k = v["key"]
            if k in entries:
                continue
            ent = index.get(k) if isinstance(index.get(k), dict) else {}
            rungs = ent.get("rungs") if isinstance(ent.get("rungs"), dict) else {}
            new = {x: ent[x] for x in ("src", "orig", "dur_src", "skip") if x in ent}
            new["dur_us"] = int(ent.get("dur_us") or v["dur_us"])     # as it plays there
            new["rungs"] = {}
            want_orig = source
            if sizes == "web" or str(sizes).startswith("plays:"):
                # as web_player.web_copies() / ordering.local_file() see them: a
                # copy of an original changed since is left out (its original
                # plays instead)
                there = os.path.isfile(k)
                fresh = not there or ent.get("src") == {"size": os.stat(k).st_size,
                                                        "mtime_ns": os.stat(k).st_mtime_ns}
                usable = {r: e for r, e in rungs.items() if isinstance(e, dict) and fresh
                          and copy_path(root, e.get("file")) and os.path.isfile(copy_path(root, e.get("file")))}
                if sizes == "web":
                    pick, want_orig = web_needs(usable, there, cap)
                    want_orig = want_orig or source
                else:
                    got = needs({**ent, "rungs": usable}, there, sizes.split(":")[1])
                    pick, want_orig = ([], True) if got == ["original"] else (got, source)
                if not usable and not there:
                    summary["missing"].append(k)
            else:
                pick = (sorted(rungs, key=lambda r: -int(r) if str(r).isdigit() else 0)
                        if sizes == "all" else sizes)
            for r in pick:
                e = rungs.get(r)
                fp = copy_path(root, (e or {}).get("file"))
                if fp and os.path.isfile(fp) and _in(cdir, e["file"]):
                    put(fp, _in(cdir, e["file"]), f"{r}p copies")
                    new["rungs"][r] = {**e, "bytes": os.stat(fp).st_size}
                elif isinstance(sizes, list):
                    summary["lack"][r] = summary["lack"].get(r, 0) + 1
            if sizes == "all" and not new["rungs"]:
                summary["no_copies"] += 1
            # its captions: kept with the copies, else beside the original
            srt = copy_path(root, ent.get("srt")) if ent.get("srt") else None
            name = ent.get("srt") if srt and os.path.isfile(srt) else None
            if not name:
                srt = captions.find_srt(k) if os.path.isfile(k) else None
                if srt:
                    name = k.lstrip(os.sep) + " [captions].srt"
            if name and srt and _in(cdir, name):
                put(srt, _in(cdir, name), "captions")
                new["srt"] = name
            if want_orig:
                if os.path.isfile(k):
                    rel = k.lstrip(os.sep)
                    put(k, os.path.join(out, ORIGINALS_DIR, rel), "originals")
                    new["original"] = rel
                    new.setdefault("src", {"size": os.stat(k).st_size, "mtime_ns": os.stat(k).st_mtime_ns})
                else:
                    summary["no_original"] += 1
                    if not new["rungs"] and k not in summary["missing"]:
                        summary["missing"].append(k)
            entries[k] = new
            summary["videos"] += 1
            if log and summary["videos"] % 50 == 0:
                log(f"  {summary['videos']} videos, {tally['bytes'] / 1e9:.1f} GB …")
    with open(os.path.join(out, COPIES_JSON), "w", encoding="utf-8") as f:
        json.dump({"format": COPIES_FORMAT, "version": 1, "made": man.get("made"),
                   "sizes": sizes, "source": source, "videos": entries}, f, indent=1)
    _prune(out, summary["files"])
    return summary


def _prune(out: str, files: list, drop_json: bool = False) -> None:
    """An export folder used again: what this export didn't put there goes
    (another run's copies, originals, static video – they would be sent and
    imported with it).  Only inside its own sub-folders."""
    keep = {os.path.normpath(rel) for rel, _ in files}
    if drop_json and os.path.isfile(os.path.join(out, COPIES_JSON)):
        os.remove(os.path.join(out, COPIES_JSON))
    for sub in (COPIES_DIR, ORIGINALS_DIR, STATIC_DIR):
        top = os.path.join(out, sub)
        for dp, ds, fs in os.walk(top, topdown=False):
            for n in fs:
                fp = os.path.join(dp, n)
                if os.path.normpath(os.path.relpath(fp, out)) not in keep:
                    os.remove(fp)
            if dp != top and not os.listdir(dp):
                os.rmdir(dp)
        if os.path.isdir(top) and not os.listdir(top):
            os.rmdir(top)


def export_sizes(root: str, channels: list[str] | None = None) -> dict:
    """What each choice of videos would weigh: {"source": (n, bytes),
    "480": (n, bytes), …} – n videos that have it."""
    root = os.path.realpath(root)
    index = _load_index(root)
    out: dict = {}
    seen = set()
    for key, d in channel_dirs(root).items():
        if channels is not None and key not in channels:
            continue
        pl = _read_json(os.path.join(d, PLAYLIST)) or {}
        for rel in pl.get("files") or []:
            if rel == PAUSE_SENTINEL:
                continue
            k = os.path.realpath(os.path.join(d, rel))
            if k in seen:
                continue
            seen.add(k)
            s = _size(k)
            if s is not None:
                n, b = out.get("source", (0, 0))
                out["source"] = (n + 1, b + s)
            ent = index.get(k) if isinstance(index.get(k), dict) else {}
            for r, e in (ent.get("rungs") or {}).items():
                s = _size(copy_path(root, (e or {}).get("file")) or "")
                if s is not None:
                    n, b = out.get(r, (0, 0))
                    out[r] = (n + 1, b + s)
    return out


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
        card = c.get("card")
        if card is not None and not CARD_RE.match(str(card)):
            raise ValueError(f"bad card name in the export: {card!r}")
        for e in c.get("entries") or []:
            n = str(e.get("name", ""))
            if not n or "/" in n or "\\" in n or n.startswith("."):
                raise ValueError(f"bad file name in the export: {n!r}")
    return man, z


def _of_entry(c: dict, e: dict) -> list[dict]:
    """The channel's videos (manifest "videos") that come from entry *e*."""
    n = e["name"]
    return [v for v in c.get("videos") or [] if v["rel"] == n or v["rel"].startswith(n + "/")]


def plan_import(root: str, data: bytes, libraries: list[str] = (),
                remove_others: bool = False, copies: dict | None = None) -> dict:
    """What an import would do here, nothing changed: per channel, each
    video found (and how), copy only (not here, but its copies are in the
    export: *copies*, copies.json's "videos") or missing; channels here it
    doesn't have."""
    man, _ = read_bundle(data)
    f = _Finder(root, list(libraries))
    here = channel_dirs(root)
    out = {"made": man.get("made"), "channels": [], "others": [], "remove_others": remove_others}
    for c in man["channels"]:
        found, missing, only = [], [], []
        for e in c["entries"]:
            p, how = f.find(e)
            vids = _of_entry(c, e)
            if p:
                found.append({"name": e["name"], "path": p, "how": how})
            elif copies and vids and all((copies.get(v["key"]) or {}).get("rungs") for v in vids):
                only.append({"name": e["name"], "path": None, "how": "copy only", "videos": len(vids)})
            else:
                missing.append({"name": e["name"], "path": None, "how": how})
        out["channels"].append({"dir": c["dir"], "tl": c.get("tl"), "exists": c["dir"] in here,
                                "follow": (c.get("settings") or {}).get("follow"),
                                "found": found, "missing": missing, "copy_only": only})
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
                 remove_others: bool = False, copies: dict | None = None,
                 before_build=None, expect: dict | None = None) -> dict:
    """Import (see the top).  Returns the plan, notes and, per channel,
    whether its timeline id now matches the export's.  *copies*: as for
    plan_import – a video that is copy only is linked where its original
    was (a link to nothing), as one deleted after its copies were made;
    *before_build(plan, man, notes)*: run once the links are in place,
    before the playlists are built (import_folder: the copies' index).
    *expect*: the videos come later – {original there: where it will be
    here}; a channel with none of them yet gets its timeline too."""
    root = os.path.realpath(root)
    plan = plan_import(root, data, libraries, remove_others, copies)
    man, z = read_bundle(data)
    notes: list[str] = []
    found = {c["dir"]: {x["name"]: x["path"] for x in c["found"]} for c in plan["channels"]}
    only = {c["dir"]: {x["name"] for x in c.get("copy_only", [])} for c in plan["channels"]}

    def was_at(e):                      # a link for a video that isn't here: to where it was, or will be
        return (not e["dir"] and (expect or {}).get(e.get("real"))) or \
            (os.path.join(root, e["in_movies"]) if e.get("in_movies") else e["real"])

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
        linked = 0                          # entries put in place (found or copy only)
        for e in c["entries"]:
            p = found[c["dir"]].get(e["name"])
            if not p and e["name"] not in kept and e["name"] not in only[c["dir"]] and e.get("real"):
                # not here: a link to where it was, so the builder holds its time
                os.symlink(was_at(e), os.path.join(d, e["name"]))
            if not p and e["name"] in only[c["dir"]]:
                if e["name"] not in kept:          # where it was: inside this movies folder, or its old path
                    os.symlink(was_at(e), os.path.join(d, e["name"]))
                    linked += 1
                continue
            if not p:
                continue
            if e["name"] in kept:
                notes.append(f"{c['dir']}: {e['name']} is a real file here – left as it is")
                continue
            _link(p, os.path.join(d, e["name"]), root)
            linked += 1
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
        # nothing of it here: no playlist – the builder writes none for an
        # empty folder, so the export's would stay and look the same
        if pl and (linked or expect is not None or any(e["name"] in kept for e in c["entries"])):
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

    if before_build:
        before_build(plan, man, notes)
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
        n, m, o = len(c["found"]), len(c["missing"]), len(c.get("copy_only", []))
        state = ""
        if "same" in c:
            state = ("  ✓ same timeline" + (f", {m} missing: a card (“Missing video”) holds their time" if m else "") if c["same"] else
                     f"  ✗ not the same timeline: {m} missing" if m else
                     f"  ✗ timeline differs ({c.get('tl_here')} here, {c['tl']} there)")
        what = (f"follows {c['follow']}" if c.get("follow") else
                f"{n} of {n + m + o} found" + (f", {o} copy only" if o else ""))
        lines.append(f"{c['dir']:<24} {what}{' (new here)' if not c['exists'] else ''}{state}")
        for x in c["missing"][:5]:
            lines.append(f"    missing: {x['name']} – {x['how']}")
        if m > 5:
            lines.append(f"    … and {m - 5} more missing")
    if plan["others"]:
        lines.append(("emptied" if plan.get("remove_others") and "notes" in plan else "not in the export, left as they are")
                     + ": " + ", ".join(plan["others"]))
    if plan.get("copies_tally"):
        t = plan["copies_tally"]
        lines.append(f"videos from the export: {t['files']} file(s) put here ({t['bytes'] / 1e9:.2f} GB), "
                     f"{t['skipped']} already here")
    if plan.get("plays"):
        lines.append("")
        lines.append(plays_report(plan["plays"]))
    lines += plan.get("notes", [])
    return "\n".join(lines)


# ── an export folder, imported ────────────────────────────────────────────
def read_source(src: str) -> tuple[bytes, str | None, dict | None]:
    """(the bundle, the export folder or None, its copies.json or None)
    from a zip or an export folder."""
    if os.path.isdir(src):
        fp = os.path.join(src, BUNDLE_ZIP)
        if not os.path.isfile(fp):
            raise ValueError(f"no {BUNDLE_ZIP} in {src}")
        with open(fp, "rb") as f:
            data = f.read()
        cj = _read_json(os.path.join(src, COPIES_JSON))
        if cj and cj.get("format") != COPIES_FORMAT:
            raise ValueError(f"{COPIES_JSON} in {src} is not a PyTV copies list")
        for k, ent in ((cj or {}).get("videos") or {}).items():   # nothing outside its folders
            if not isinstance(ent, dict):
                raise ValueError(f"bad entry in {COPIES_JSON}: {k!r}")
            names = [e.get("file") for e in (ent.get("rungs") or {}).values() if isinstance(e, dict)]
            for n in [ent.get("original")] + names + [ent.get("srt")]:
                if n is not None and not _in("x", n):
                    raise ValueError(f"bad file name in {COPIES_JSON}: {n!r}")
        return data, src, cj
    with open(src, "rb") as f:
        return f.read(), None, None


class _IndexLock:
    """web_copies.py's lock: the index is not written by two at once."""

    def __init__(self, root: str):
        self.fp = os.path.join(root, WEB_DIR + ".lock")

    def __enter__(self):
        import fcntl
        self.f = open(self.fp, "a+")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            raise ValueError("utilities/web_copies.py is running here – wait for it to finish") from None
        return self

    def __exit__(self, *a):
        self.f.close()


def import_folder(root: str, src: str, libraries: list[str] = (), apply: bool = False,
                  site: bool = True, remove_others: bool = False,
                  originals_to: str | None = None, originals_in_place: bool = False,
                  quality=None, move: bool = False, later: bool = False) -> dict:
    """An export folder (or zip) here.  Dry run unless *apply*.  The
    originals in it are copied to *originals_to* (default movies/library)
    and found there – or, *originals_in_place*, linked where they are in
    the export folder (it must stay where it is); its copies go into
    movies/.web and its index, keyed by where each video is here; a video
    whose original is nowhere here plays from its copies (copy only).
    *quality* (e.g. "480", "source"; None: everything in the export):
    only what this machine set to it plays – a copy of that size, or
    the original where it is no bigger (needs()).  *move*: a file that can't
    be hard-linked (another disk) is moved out of the export folder, not
    copied – a staging folder (pytv_clone.py), never two copies at once.
    *later*: the videos come after the schedule (kiosk_update.py) – every
    channel gets its timeline, a card holds the time of each video not here
    yet, and it is linked to where it will be."""
    root = os.path.realpath(root)
    data, folder, cj = read_source(src)
    how = "move" if move else "copy"
    vids = (cj or {}).get("videos") or {}
    if quality is not None:
        vids = {k: _only(ent, quality) for k, ent in vids.items()}
    libs = list(libraries)
    lib_to = os.path.realpath(originals_to or os.path.join(root, "library"))
    has_orig = any(v.get("original") for v in vids.values())
    if has_orig and folder and originals_in_place:
        libs.append(os.path.realpath(os.path.join(folder, ORIGINALS_DIR)))
    elif has_orig:
        libs.append(lib_to)
    if not apply:
        if has_orig and not originals_in_place:        # as found once they are put there
            libs.append(os.path.join(folder, ORIGINALS_DIR))
        plan = plan_import(root, data, libs, remove_others, vids)
        plan["incoming"] = _incoming(root, folder, vids, None if originals_in_place else lib_to)
        plan["originals"] = (None if not has_orig else "in place" if originals_in_place else lib_to)
        return plan
    tally = {"files": 0, "bytes": 0, "skipped": 0}
    pre_notes: list[str] = []
    for name in STATIC_FILES if folder else ():           # the local player's static
        s_fp = os.path.join(folder, STATIC_DIR, name)
        if os.path.isfile(s_fp):
            d_fp = os.path.join(root, name)
            if not (os.path.isfile(d_fp) and _same_file(s_fp, d_fp)):
                tmp = d_fp + ".part"
                shutil.copy2(s_fp, tmp)
                os.replace(tmp, d_fp)
                tally["files"] += 1
                tally["bytes"] += os.stat(d_fp).st_size
                pre_notes.append(f"{name}: the exporting machine's")
    if folder:
        web = os.path.join(root, WEB_DIR)
        os.makedirs(web, exist_ok=True)
        web = os.path.realpath(web)
        with _IndexLock(root):
            for k, ent in vids.items():
                names = [e.get("file") for e in (ent.get("rungs") or {}).values()] + [ent.get("srt")]
                for name in filter(None, names):
                    s, d = _in(os.path.join(folder, COPIES_DIR), name), _in(web, name)
                    if s and d and not os.path.isfile(s) and os.path.isfile(d):
                        tally["skipped"] += 1           # not sent: the same there already (a clone)
                        continue
                    if not (s and d and os.path.isfile(s)):
                        continue
                    if os.path.isfile(d) and os.stat(d).st_size != os.stat(s).st_size:
                        b = _index_owner(root, name)
                        if b and b != k:
                            pre_notes.append(f"{name}: another video's copy is there – left as it is")
                            continue
                    _put(s, d, tally, how)
                if ent.get("original") and not originals_in_place:
                    s = _in(os.path.join(folder, ORIGINALS_DIR), ent["original"])
                    d = _in(lib_to, ent["original"])
                    if s and d and os.path.isfile(s):
                        _put(s, d, tally, how)
                    elif s and d and os.path.isfile(d):
                        tally["skipped"] += 1

    def merge(plan, man, notes):
        if vids:
            n = index_copies(root, man, vids, notes)
            notes.append(f"copies of {n} video(s) in movies/{WEB_DIR}/{WEB_INDEX}")

    expect = {k: _in(lib_to, v["original"]) for k, v in vids.items() if v.get("original")} if later else None
    plan = apply_import(root, data, libs, site, remove_others, vids, merge, expect)
    plan["notes"] = pre_notes + plan["notes"]
    plan["copies_tally"] = tally if folder else None
    plan["plays"] = plays(root, data)
    return plan


def index_copies(root: str, man: dict, vids: dict, notes: list | None = None) -> int:
    """The copies of *vids* (copies.json's "videos") that are in movies/.web
    into its index, keyed by where each video is here; how many videos.  A
    copy that isn't here (yet: kiosk_update.py) is left out."""
    notes = [] if notes is None else notes
    web = os.path.join(root, WEB_DIR)
    os.makedirs(web, exist_ok=True)
    with _IndexLock(root):
        index = _load_index(root)
        n = 0
        for c in man["channels"]:
            d = os.path.join(root, *c["dir"].split("/"))
            for v in c.get("videos") or []:
                ent = vids.get(v["key"])
                if not ent or not (ent.get("rungs") or ent.get("srt")):
                    continue
                got = {r: e for r, e in (ent.get("rungs") or {}).items() if os.path.isfile(copy_path(root, e.get("file")) or "")}
                srt = ent.get("srt") if os.path.isfile(copy_path(root, ent.get("srt")) or "") else None
                if not got and not srt:
                    continue
                here = os.path.realpath(os.path.join(d, v["rel"]))
                new = {**{k: x for k, x in ent.items() if k not in ("original", "srt")}, "rungs": got, **({"srt": srt} if srt else {})}
                if os.path.isfile(here):          # its original is here: the copies are of it
                    st = os.stat(here)
                    if (ent.get("src") or {}).get("size") not in (None, st.st_size):
                        notes.append(f"{c['dir']}/{v['rel']}: not the same file here – its copies not added")
                        continue
                    new["src"] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
                old = index.get(here) if isinstance(index.get(here), dict) else {}
                rungs = {**new["rungs"], **(old.get("rungs") or {})}   # this machine's own win
                index[here] = {**new, **old, "rungs": rungs, "src": new.get("src", old.get("src"))}
                n += 1
        tmp = os.path.join(web, WEB_INDEX + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(index, f, indent=1)
        os.replace(tmp, os.path.join(web, WEB_INDEX))
    return n


def _same_file(a: str, b: str) -> bool:
    """The same bytes (size first: a static video is small)."""
    if os.path.getsize(a) != os.path.getsize(b):
        return False
    import hashlib
    h = lambda p: hashlib.sha1(open(p, "rb").read()).digest()   # noqa: E731
    return h(a) == h(b)


def _only(ent: dict, quality) -> dict:
    """An export's entry for a video, with only what *quality* plays:
    the one copy size (and not the original), or the original alone."""
    got = needs(ent, bool(ent.get("original")), quality)
    if not got:
        return ent
    if got[0] == "original":
        return {**ent, "rungs": {}}
    return {k: v for k, v in {**ent, "rungs": {got[0]: ent["rungs"][got[0]]}}.items() if k != "original"}


def _index_owner(root: str, name: str) -> str | None:
    """The video whose copy (or captions) in movies/.web is *name*."""
    for k, ent in _load_index(root).items():
        if isinstance(ent, dict) and (ent.get("srt") == name or any(
                (e or {}).get("file") == name for e in (ent.get("rungs") or {}).values())):
            return k
    return None


def _incoming(root: str, folder: str | None, vids: dict, lib_to: str) -> dict:
    """What an import of the folder would put here: files, bytes, already here."""
    t = {"files": 0, "bytes": 0, "skipped": 0}
    if not folder:
        return t
    web = os.path.join(root, WEB_DIR)
    for ent in vids.values():
        pairs = [(_in(os.path.join(folder, COPIES_DIR), n), _in(web, n))
                 for n in [e.get("file") for e in (ent.get("rungs") or {}).values()] + [ent.get("srt")] if n]
        if ent.get("original") and lib_to:
            pairs.append((_in(os.path.join(folder, ORIGINALS_DIR), ent["original"]),
                          _in(lib_to, ent["original"])))
        for s, d in pairs:
            if s and d and not os.path.isfile(s) and os.path.isfile(d):
                t["skipped"] += 1                     # not sent: the same there already
                continue
            if not (s and d and os.path.isfile(s)):
                continue
            size = os.stat(s).st_size
            if os.path.isfile(d) and os.stat(d).st_size == size:
                t["skipped"] += 1
            else:
                t["files"] += 1
                t["bytes"] += size
    return t


# ── two playlists, compared ───────────────────────────────────────────────
def _playlist_of(path: str):
    """(the Channel, where it was read) from a playlist.json or a channel
    folder (then its channel.json's shift counts too)."""
    from channel_manager import TICK_HZ, _channel_of, normalize_shift
    folder = os.path.isdir(path)
    fp = os.path.join(path, PLAYLIST) if folder else path
    data = _read_json(fp)
    chan = _channel_of(os.path.dirname(fp), data) if isinstance(data, dict) else None
    if chan is None or len(chan.durations_us) != len(chan.files):
        raise ValueError(f"{fp}: not a playlist")
    if folder:
        chan.shift_us = normalize_shift((_read_json(os.path.join(path, SETTINGS)) or {}).get("shift")) * TICK_HZ
    return chan, fp


def compare_playlists(a: str, b: str) -> dict:
    """Do two playlists (playlist.json files, or channel folders: their
    shift too) give the same timeline?  {"same", "tl": [a, b], "diff":
    the first difference – {"index", "field", "a", "b"} – or None}.  The
    fields are what the timeline id is made of: each entry's name (NFC,
    as timeline_id), length and card, then the total and the shift."""
    import unicodedata
    ca, fa = _playlist_of(a)
    cb_, fb = _playlist_of(b)

    def name(chan, i):
        f = chan.files[i]
        return f if f == PAUSE_SENTINEL else unicodedata.normalize("NFC", os.path.basename(f))

    def card(chan, i):
        return (chan.cards[i] if i < len(chan.cards) else "") or ""
    diff = None
    for i in range(max(len(ca.files), len(cb_.files))):
        if i >= len(ca.files) or i >= len(cb_.files):
            diff = {"index": i, "field": "files",
                    "a": name(ca, i) if i < len(ca.files) else "(no entry: the end)",
                    "b": name(cb_, i) if i < len(cb_.files) else "(no entry: the end)"}
            break
        for field, va, vb in (("files", name(ca, i), name(cb_, i)),
                              ("durations_us", ca.durations_us[i], cb_.durations_us[i]),
                              ("cards", card(ca, i), card(cb_, i))):
            if va != vb:
                diff = {"index": i, "field": field, "a": va, "b": vb}
                break
        if diff:
            break
    if not diff:
        for field in ("total_us", "shift_us"):
            if getattr(ca, field) != getattr(cb_, field):
                diff = {"index": None, "field": field, "a": getattr(ca, field), "b": getattr(cb_, field)}
                break
    return {"a": fa, "b": fb, "tl": [timeline_id(ca), timeline_id(cb_)], "same": diff is None, "diff": diff,
            "entries": [len(ca.files), len(cb_.files)]}


def compare_report(r: dict) -> str:
    lines = [f"A {r['a']}  ({r['entries'][0]} entries, timeline {r['tl'][0]})",
             f"B {r['b']}  ({r['entries'][1]} entries, timeline {r['tl'][1]})"]
    d = r["diff"]
    if d is None:
        lines.append("the same timeline")
    else:
        where = f"entry {d['index']}" if d["index"] is not None else "the channel"
        lines += [f"first difference: {where}, {d['field']}", f"  A: {d['a']}", f"  B: {d['b']}"]
    return "\n".join(lines)


# ── what plays differently here ───────────────────────────────────────────
def plays(root: str, data: bytes, quality: str | None = None) -> list[dict]:
    """Per channel of the export: what each video plays here (this
    machine's LOCAL_QUALITY) next to what it plays on the exporting
    machine, counted; and the videos missing here or of another length."""
    if quality is None:
        import config
        quality = getattr(config, "LOCAL_QUALITY", "source")
    root = os.path.realpath(root)
    man, _ = read_bundle(data)
    ids = timeline_ids(root)
    out = []
    for c in man["channels"]:
        d = os.path.join(root, *c["dir"].split("/"))
        pl = _read_json(os.path.join(d, PLAYLIST)) or {}
        dur_here = dict(zip(pl.get("files") or [], pl.get("durations_us") or []))
        pairs: dict = {}
        missing, longer = [], []
        for v in c.get("videos") or []:
            fp = os.path.join(d, v["rel"])
            here = local_file(fp, quality, root)[1] if os.path.isdir(d) else "missing"
            if v["rel"] not in dur_here:
                here = "missing"
            if here == "missing":
                missing.append(v["rel"])
            elif dur_here[v["rel"]] != v["dur_us"]:
                longer.append((v["rel"], dur_here[v["rel"]], v["dur_us"]))
            k = (here, v.get("plays") or "?")
            pairs[k] = pairs.get(k, 0) + 1
        out.append({"dir": c["dir"], "tl": c.get("tl"), "tl_here": ids.get(c["dir"]),
                    "pairs": sorted(pairs.items(), key=lambda x: -x[1]), "missing": missing,
                    "length": longer})
    return out


def plays_report(rows: list[dict]) -> str:
    """plays() as text: chan_01: 595 × 480p copy here (original there)."""
    lines = []
    for r in rows:
        same = "✓ same timeline" if r["tl"] and r["tl"] == r["tl_here"] else (
            f"✗ timeline differs ({r['tl_here'] or 'none'} here, {r['tl'] or 'none'} there)")
        what = ", ".join(f"{n} × {h} here ({t} there)" if h != t else f"{n} × {h} both"
                         for (h, t), n in r["pairs"]) or "no videos"
        lines.append(f"{r['dir']:<24} {what}  {same}")
        for x in r["missing"][:5]:
            lines.append(f"    missing here: {x}")
        if len(r["missing"]) > 5:
            lines.append(f"    … and {len(r['missing']) - 5} more missing")
        for rel, a, b in r["length"][:5]:
            lines.append(f"    another length: {rel} ({a / 1e6:.3f} s here, {b / 1e6:.3f} s there)")
        if len(r["length"]) > 5:
            lines.append(f"    … and {len(r['length']) - 5} more of another length")
    return "\n".join(lines)


# ── what a quality needs, and what a plain folder lacks ───────────────────
def needs(ent: dict, there: bool, quality) -> list[str]:
    """What a machine set to *quality* (LOCAL_QUALITY) plays for a video,
    as ordering.local_file chooses it: ["original"] or [a rung of *ent*
    (its index entry, copies usable only)], [] if it has nothing.
    *there*: its original exists."""
    q = str(quality or "source").lower().rstrip("p")
    rungs = {r: e for r, e in ((ent or {}).get("rungs") or {}).items() if isinstance(e, dict)}
    if rungs and there and q.isdigit():
        try:
            if 0 < int(((ent or {}).get("orig") or {}).get("height") or 0) <= int(q):
                return ["original"]                     # no bigger than asked for
        except (TypeError, ValueError):
            pass
    if rungs and (q.isdigit() or not there):
        def h(r):
            return int(rungs[r].get("height") or (r if str(r).isdigit() else 0))
        hs = sorted(rungs, key=h, reverse=True)
        if q.isdigit():
            return [next((r for r in hs if h(r) <= int(q)), hs[-1])]
        return [hs[0]]
    return ["original"] if there else []


class _Scan:
    """Every file under some plain folders (dot names left out, each real
    folder once, so links can't loop): name → [(path, real path)]."""

    def __init__(self, folders: list[str]):
        self.folders = [os.path.abspath(f) for f in folders]
        self.by_name: dict[str, list[tuple[str, str]]] = {}
        self.files = 0
        seen_dirs, seen_files = set(), set()
        for top0 in self.folders:
            for top, dirs, files in os.walk(top0, followlinks=True):
                rt = os.path.realpath(top)
                if rt in seen_dirs:
                    dirs[:] = []
                    continue
                seen_dirs.add(rt)
                dirs[:] = sorted(x for x in dirs if not x.startswith("."))
                for n in sorted(files):
                    if n.startswith(".") or n.endswith(".part"):
                        continue
                    p = os.path.join(top, n)
                    r = os.path.realpath(p)
                    if r in seen_files or not os.path.isfile(r):
                        continue
                    seen_files.add(r)
                    self.by_name.setdefault(n, []).append((p, r))
                    self.files += 1

    def match(self, want: str, size: int | None) -> dict:
        """The file *want* (a path there: only its tail counts) of *size*
        bytes (None: unknown): {"found": path, "how"} – the one sharing
        the longest tail of the path, if one alone does – , else
        {"ambiguous": [paths]}, else {"other_size": [paths]} or {}."""
        parts = [x for x in want.replace("\\", "/").split("/") if x]
        cands = self.by_name.get(parts[-1], []) if parts else []
        same = [c for c in cands if size is None or _size(c[1]) == size]
        if not same:
            return {"other_size": [p for p, _ in cands]} if cands else {}

        def tail(p):
            got = os.path.normpath(p).split(os.sep)
            n = 0
            while n < min(len(got), len(parts)) and got[-1 - n] == parts[-1 - n]:
                n += 1
            return n
        scored = sorted(((tail(p), p) for p, _ in same), reverse=True)
        best = [p for n, p in scored if n == scored[0][0]]
        if len(best) > 1:
            return {"ambiguous": sorted(best)}
        n = scored[0][0]
        how = (f"…/{'/'.join(parts[-n:])}" if n > 1 else
               "by name and size" if size is not None else "by name")
        return {"found": best[0], "how": how}


def missing(root: str, sources: list[str], bundle: str | None = None,
            channels=None, quality=None) -> dict:
    """Which files the channels need at *quality* (LOCAL_QUALITY – "480":
    copies of that size, or the original where it is no bigger; "source":
    the originals) and which of them some plain *sources* folders lack.
    The channels are an export's (*bundle*: a zip or an export folder)
    or this movies folder's; *channels*: some of them (pick_channels).
    Reads only – nothing is written.  Matching: the longest path tail,
    else name and size alone (one file only: more is "ambiguous")."""
    if quality is None:
        import config
        quality = getattr(config, "LOCAL_QUALITY", "source")
    root = os.path.realpath(root)
    for s in sources:
        if not os.path.isdir(s):
            raise ValueError(f"{s} is not a folder")
    if bundle:
        data, folder, cj = read_source(bundle)
        man, _ = read_bundle(data)
        ents = (cj or {}).get("videos") or {}
        cdir = os.path.join(folder, COPIES_DIR) if folder else None

        def copy_size(e):
            fp = _in(cdir, e.get("file")) if cdir else None
            return _size(fp) if fp and os.path.isfile(fp) else e.get("bytes")
    else:
        man, _ = read_bundle(export_bundle(root, None, quality, write=False))   # reads only
        ents = {}
        for k, ent in _load_index(root).items():
            if not isinstance(ent, dict):
                continue
            rungs = {r: e for r, e in (ent.get("rungs") or {}).items()
                     if isinstance(e, dict) and os.path.isfile(copy_path(root, e.get("file")) or "")}
            fresh = True
            if os.path.isfile(k):            # copies of an original changed since are not played
                st = os.stat(k)
                fresh = ent.get("src") == {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
            ents[k] = {**ent, "rungs": rungs if fresh else {}}

        def copy_size(e):
            return _size(copy_path(root, e.get("file")) or "")
    keys = [c["dir"] for c in man["channels"]]
    want = pick_channels(root, channels, keys)
    need: dict = {}                     # (kind, path there) → what it is
    nothing = []
    for c in man["channels"]:
        if want is not None and c["dir"] not in want:
            continue
        for v in c.get("videos") or []:
            ent = ents.get(v["key"]) or {}
            there = v.get("size") is not None
            got = needs(ent, there, quality)
            if not got:
                nothing.append(f"{c['dir']}/{v['rel']}")
                continue
            if got[0] == "original":
                k = ("original", v["key"])
                item = {"kind": "original", "want": v["key"], "size": v.get("size")}
            else:
                e = ent["rungs"][got[0]]
                k = ("copy", e["file"])
                item = {"kind": f"{e.get('height') or got[0]}p copy", "want": e["file"],
                        "size": copy_size(e), "of": v["key"]}
            n = need.setdefault(k, {**item, "channels": []})
            if c["dir"] not in n["channels"]:
                n["channels"].append(c["dir"])
    scan = _Scan(sources)
    out = {"quality": str(quality), "reference": (os.path.abspath(bundle) if bundle else root),
           "from": "export" if bundle else "movies folder", "made": man.get("made"),
           "sources": scan.folders, "scanned": scan.files,
           "channels": [k for k in keys if want is None or k in want],
           "found": [], "missing": [], "ambiguous": [], "unplayable": nothing}
    for n in need.values():
        m = scan.match(n["want"], n["size"])
        if "found" in m:
            out["found"].append({**n, "path": m["found"], "how": m["how"]})
        elif "ambiguous" in m:
            out["ambiguous"].append({**n, "candidates": m["ambiguous"]})
        else:
            out["missing"].append({**n, "other_size": m.get("other_size", [])})
    for x in ("found", "missing", "ambiguous"):
        out[x].sort(key=lambda n: n["want"])
    out["complete"] = not out["missing"] and not out["ambiguous"]
    return out


def missing_report(r: dict) -> str:
    """missing() as text: a summary, then every file missing (none left out)."""
    def gb(items):
        b = sum(n["size"] or 0 for n in items)
        unk = sum(1 for n in items if n["size"] is None)
        return f"{b / 1e9:.2f} GB" + (f", {unk} of unknown size" if unk else "")

    def chans(n):
        return ", ".join(n["channels"][:4]) + (f" +{len(n['channels']) - 4}" if len(n["channels"]) > 4 else "")
    total = len(r["found"]) + len(r["missing"]) + len(r["ambiguous"])
    lines = [f"channels of the {r['from']} {r['reference']}" + (f" (made {r['made']})" if r.get("made") and r["from"] == "export" else ""),
             f"quality {r['quality']}: {total} file(s) needed for {len(r['channels'])} channel(s)",
             f"searched {', '.join(r['sources'])} ({r['scanned']} files)",
             f"found {len(r['found'])} ({gb(r['found'])}), missing {len(r['missing'])} ({gb(r['missing'])})"
             + (f", ambiguous {len(r['ambiguous'])}" if r["ambiguous"] else "")]
    for n in r["missing"]:
        size = f"{n['size'] / 1e6:,.0f} MB" if n["size"] is not None else "size unknown"
        lines.append(f"  missing  {n['want']}  [{n['kind']}, {size}]  – {chans(n)}")
        for p in n["other_size"][:3]:
            lines.append(f"           same name, another size: {p}")
    for n in r["ambiguous"]:
        lines.append(f"  ambiguous  {n['want']}  [{n['kind']}]  – {chans(n)}")
        for p in n["candidates"]:
            lines.append(f"           could be: {p}")
    for x in r["unplayable"]:
        lines.append(f"  no original and no copy anywhere: {x}")
    lines.append("complete" if r["complete"] else "incomplete")
    return "\n".join(lines)
