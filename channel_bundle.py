"""
channel_bundle.py – carry the channels from one PyTV machine to another.

For two machines to show the same channel at the same moment they need the
same channels: movies/channels.json (channels_file.py) – and, for the same
looks, the site's settings.  An *export* is a zip of all that, everything
but the videos themselves:

  manifest.json   the site's settings (movies/pytv.json, without the remote
                  key), each channel's timeline id, what each video plays there
  channels.json   the channels: every video by its place in movies/library
  fonts/, sounds/, cards/   the files the settings use

An *import* takes them as they are, lengths included, so every channel's
timeline is the other machine's: they play in step.  Each video is looked
for here – in movies/library, or in the folders given, by the longest end of
its path, or by name and size; for one that isn't here a card holds its
time.  Channels here that the export doesn't have are left as they are
(remove_others=True: they go; no video is ever deleted).

With the videos (export_folder / import_folder): a folder holding the zip,
the chosen copy sizes and/or the originals (see "an export folder" below);
the import adds the copies to movies/.web, and a video whose original is
nowhere here plays from its copies ("copy only").  plays() says what each
video plays here next to what it plays there.

    python3 utilities/channels_sync.py export channels.zip
    python3 utilities/channels_sync.py import channels.zip --library /media/videos   # a dry run
    python3 utilities/channels_sync.py import channels.zip --library /media/videos --apply
    python3 utilities/channels_sync.py ids          # this machine's timeline ids
"""
from __future__ import annotations

import copy
import io
import json
import os
import shutil
import time
import zipfile

import channels_file
from channel_manager import CHANGED_STAMP, ChannelManager, normalize_max_quality, timeline_id
from channels_file import CARD_RE, read_json as _read_json
from ordering import WEB_DIR, WEB_INDEX, copy_path, local_file

FORMAT = "pytv-channels"
VERSION = 2
FONT_DIR, SOUND_DIR, CARD_DIR = "fonts", "sounds", channels_file.CARDS
PRIVATE = ("remote_key",)               # site settings that stay on their machine
MAX_ZIP = 512 * 1024 * 1024            # an import bigger than this is refused


# ── what is where ──────────────────────────────────────────────────────────
def say(key: str) -> str:
    """A channel's key ("1", "~EMC") in words."""
    return f"hidden {key[1:]}" if key.startswith("~") else f"channel {key}"


def files_of(chan: dict) -> list[str]:
    """The videos a channel of channels.json plays, each once."""
    return list(dict.fromkeys(e["file"] for e in chan.get("play", []) if "file" in e))


def timeline_ids(root: str) -> dict[str, str]:
    """{key: timeline id} of every channel that plays something."""
    cm = ChannelManager(root, write=False)
    return {**{str(k): timeline_id(c) for k, c in sorted(cm.channels.items())},
            **{"~" + k: timeline_id(c) for k, c in sorted(cm.hidden.items())}}


def pick_channels(root: str, want, keys=None) -> list[str] | None:
    """The keys of the channels named in *want* (None: all): "3", "03", or a
    hidden one's name, "EMC" or "~EMC".  A name that is none of them is an
    error.  *keys*: the channels to pick from (an export's), else those of
    the movies folder *root*."""
    if want is None:
        return None
    here = [k for k, _ in channels_file.load(root, write=False).items()] if keys is None else list(keys)
    out = []
    for w in ([want] if isinstance(want, str) else want):
        for x in filter(None, (x.strip() for x in str(w).split(","))):
            key = str(int(x)) if x.isdigit() else "~" + x.lstrip("~")
            if key not in here:
                raise ValueError(f"no channel {x!r} here")
            if key not in out:
                out.append(key)
    return out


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
def export_bundle(root: str, channels: list[str] | None = None, quality: str | None = None) -> bytes:
    """The channels of the movies folder *root* as a zip (see the top);
    *channels*: only these (pick_channels), else all.  *quality*: this
    machine's LOCAL_QUALITY, to record what it plays.  Changes nothing here."""
    root = os.path.realpath(root)
    if quality is None:
        import config
        quality = getattr(config, "LOCAL_QUALITY", "source")
    site = {k: v for k, v in (_read_json(os.path.join(root, "pytv.json")) or {}).items() if k not in PRIVATE}
    store = channels_file.load(root, write=False)
    for key, _ in store.items():
        if channels is not None and key not in channels:
            store.put(key, None)
    store.tidy()
    ids = timeline_ids(root)
    settings = [site, *({k: v for k, v in c.items() if k != "play"} for _, c in store.items())]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(channels_file.FILE, channels_file.dumps(store.data))
        for _, c in store.items():
            if c.get("card") and os.path.isfile(store.picture(c["card"])) and f"{CARD_DIR}/{c['card']}" not in z.namelist():
                z.write(store.picture(c["card"]), f"{CARD_DIR}/{c['card']}")
        # the fonts and sounds the settings name (card templates, captions,
        # badges, titles, guides, start screen)
        for sub, key in ((FONT_DIR, "font"), (SOUND_DIR, "sound")):
            # (the fonts: Century Schoolbook and its styles, always)
            names = _named_files(settings, key) | (set(_century(root)) if key == "font" else set())
            for name in sorted(names):
                fp = os.path.join(root, sub, name)
                if os.path.isfile(fp):
                    z.write(fp, f"{sub}/{name}")
        z.writestr("manifest.json", json.dumps({
            "format": FORMAT, "version": VERSION, "made": time.strftime("%Y-%m-%d %H:%M:%S %z"), "site": site,
            "tl": {k: ids[k] for k, _ in store.items() if k in ids},
            "gone": [f for f in store.data["videos"] if not os.path.isfile(store.at(f))],
            "plays": {f: local_file(store.at(f), quality, root)[1] for f in store.data["videos"]}}, indent=1))
    return buf.getvalue()


# ── with the videos: an export folder ─────────────────────────────────────
#
#   <out>/channels.zip      the bundle above (always)
#   <out>/copies.json       per video (its place in the library): its index entry,
#                           only the sizes exported, its length and captions
#   <out>/pytv-copies/…     the copies, named as in movies/.web
#   <out>/originals/…       the originals (videos "source"), as in the library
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
    (a staging folder that rsync --copy-links sends: sync_server.py)."""
    import captions
    root = os.path.realpath(root)
    sizes, source = parse_videos(videos)
    os.makedirs(out, exist_ok=True)
    data = export_bundle(root, channels)
    with open(os.path.join(out, BUNDLE_ZIP), "wb") as f:
        f.write(data)
    man, _ = read_bundle(data)
    store = channels_file.load(root, write=False)
    tally = {"files": 0, "bytes": 0, "skipped": 0}
    summary = {"channels": [k for k, _ in channels_file.items(man["channels"])], "videos": 0, "lack": {}, "tally": tally,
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
    for f, v in man["channels"]["videos"].items():
        k = os.path.realpath(store.at(f))
        ent = index.get(k) if isinstance(index.get(k), dict) else {}
        rungs = ent.get("rungs") if isinstance(ent.get("rungs"), dict) else {}
        new = {x: ent[x] for x in ("src", "orig", "dur_src", "skip") if x in ent}
        new["dur_us"] = int(ent.get("dur_us") or v["us"])     # as it plays there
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
                summary["missing"].append(f)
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
                name = f + " [captions].srt"
        if name and srt and _in(cdir, name):
            put(srt, _in(cdir, name), "captions")
            new["srt"] = name
        if want_orig:
            if os.path.isfile(k):
                put(k, _in(os.path.join(out, ORIGINALS_DIR), f), "originals")
                new["original"] = f
                new.setdefault("src", {"size": os.stat(k).st_size, "mtime_ns": os.stat(k).st_mtime_ns})
            else:
                summary["no_original"] += 1
                if not new["rungs"] and f not in summary["missing"]:
                    summary["missing"].append(f)
        entries[f] = new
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
    index, store = _load_index(root), channels_file.load(root, write=False)
    out: dict = {}

    def add(what, size):
        if size is not None:
            n, b = out.get(what, (0, 0))
            out[what] = (n + 1, b + size)
    for f in dict.fromkeys(f for k, c in store.items() if channels is None or k in channels for f in files_of(c)):
        real = os.path.realpath(store.at(f))
        add("source", _size(real))
        ent = index.get(real) if isinstance(index.get(real), dict) else {}
        for r, e in (ent.get("rungs") or {}).items():
            add(r, _size(copy_path(root, (e or {}).get("file")) or ""))
    return out


# ── import ─────────────────────────────────────────────────────────────────
def read_bundle(data: bytes) -> tuple[dict, zipfile.ZipFile]:
    """(the manifest, with channels.json's contents as "channels"; the zip)."""
    if len(data) > MAX_ZIP:
        raise ValueError("that export is too big")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        man = json.loads(z.read("manifest.json"))
    except (zipfile.BadZipFile, KeyError, ValueError) as e:
        raise ValueError(f"not a PyTV channel export ({e})") from None
    if man.get("format") != FORMAT:
        raise ValueError("not a PyTV channel export")
    if man.get("version") != VERSION:
        raise ValueError("an export of another PyTV version: update PyTV on both machines, and export again")
    try:
        man["channels"] = channels_file.check(json.loads(z.read(channels_file.FILE)))
    except KeyError as e:
        raise ValueError(f"not a PyTV channel export ({e})") from None
    man["site"] = man["site"] if isinstance(man.get("site"), dict) else {}
    for x in ("tl", "plays"):
        man[x] = man[x] if isinstance(man.get(x), dict) else {}
    man["gone"] = man["gone"] if isinstance(man.get("gone"), list) else []
    return man, z


def _find(store, man: dict, libraries: list[str]) -> dict[str, tuple[str, str] | None]:
    """{each video of the export: (its real path here, how it was found)} – None: not here."""
    out, scan = {}, None
    for f, v in man["channels"]["videos"].items():
        fp = store.at(f)
        if os.path.isfile(fp) and v.get("size") in (None, _size(fp)):
            out[f] = (os.path.realpath(fp), "in the library")
            continue
        if scan is None:
            scan = _Scan([p for p in [store.library, *libraries] if os.path.isdir(p)])
        m = scan.match(f, v.get("size"))
        hit = m.get("found") or min(m.get("ambiguous", []), key=len, default=None)      # (the same size and name: one is as good)
        out[f] = (os.path.realpath(hit), m.get("how") or "by name and size") if hit else None
    return out


def plan_import(root: str, data: bytes, libraries: list[str] = (),
                remove_others: bool = False, copies: dict | None = None) -> dict:
    """What an import would do here, nothing changed: per channel, each
    video found (and how), copy only (not here, but its copies are in the
    export: *copies*, copies.json's "videos") or missing; channels here it
    doesn't have."""
    man, _ = read_bundle(data)
    store = channels_file.load(os.path.realpath(root), write=False)
    at = _find(store, man, list(libraries))
    have = {k for k, _ in store.items()}
    out = {"made": man.get("made"), "channels": [], "others": [], "remove_others": remove_others, "at": at}
    for key, c in channels_file.items(man["channels"]):
        found, missing, only = [], [], []
        for f in files_of(c):
            if at[f]:
                found.append({"name": f, "path": at[f][0], "how": at[f][1]})
            elif ((copies or {}).get(f) or {}).get("rungs"):
                only.append({"name": f, "path": None, "how": "copy only"})
            else:
                missing.append({"name": f, "path": None, "how": "no file of that name and size is here"})
        out["channels"].append({"dir": say(key), "key": key, "tl": man["tl"].get(key), "exists": key in have,
                                "follow": c.get("follow"), "found": found, "missing": missing, "copy_only": only})
    new = {k for k, _ in channels_file.items(man["channels"])}
    out["others"] = [k for k, _ in store.items() if k not in new]
    return out


def install(root: str, man: dict, z: zipfile.ZipFile, site: bool = True, others: bool = False,
            at: dict | None = None) -> list[str]:
    """The export's channels, settings, fonts, sounds and card pictures here,
    lengths and all; → notes.  *others*: the channels here it doesn't have
    stay.  *at*: videos found elsewhere here (_find) – they are named by
    where they are."""
    notes: list[str] = []
    was = channels_file.load(root, write=False)
    new = channels_file.Store(root, copy.deepcopy(man["channels"]))
    if at:
        found = {f: hit[0] for f, hit in at.items() if hit and os.path.realpath(new.at(f)) != hit[0]}
        where = new.folders_for(list(found.values()))
        name = {f: new.name(real, where.get(real)) for f, real in found.items()}
        videos = new.data["videos"]
        for f, n in name.items():
            videos[n] = videos.pop(f)
        for _, c in new.items():
            for e in c.get("play", []):
                if "file" in e:
                    e["file"] = name.get(e["file"], e["file"])
    if others:
        have = {k for k, _ in new.items()}
        for k, c in was.items():
            if k in have:
                continue
            for e in c.get("play", []):
                if "file" in e:
                    us = was.length(e)
                    v = new.data["videos"].setdefault(e["file"], dict(was.data["videos"][e["file"]]))
                    e.pop("us", None)
                    if v["us"] != us:
                        e["us"] = us
            new.put(k, c)
    if site:
        fp = os.path.join(root, "pytv.json")
        old = _read_json(fp) or {}
        with open(fp + ".tmp", "w", encoding="utf-8") as fh:
            json.dump({**man["site"], **{k: old[k] for k in PRIVATE if k in old}}, fh, indent=2)
        os.replace(fp + ".tmp", fp)
    for name in z.namelist():
        sub, _, base = name.partition("/")
        if sub not in (FONT_DIR, SOUND_DIR, CARD_DIR) or not base or "/" in base or base.startswith(".") \
                or sub == CARD_DIR and not CARD_RE.search(base):
            continue
        dst, blob = os.path.join(root, sub, base), z.read(name)
        try:
            with open(dst, "rb") as fh:
                if fh.read() == blob:
                    continue
            notes.append(f"{sub}/{base} replaced by the export's")
        except OSError:
            pass
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst + ".part", "wb") as fh:
            fh.write(blob)
        os.replace(dst + ".part", dst)
    new.save()
    return notes


def changed(root: str) -> None:
    """Running players reload."""
    with open(os.path.join(root, CHANGED_STAMP), "w") as fh:
        fh.write(f"{time.time()}\n")


def apply_import(root: str, data: bytes, libraries: list[str] = (), site: bool = True,
                 remove_others: bool = False, copies: dict | None = None) -> dict:
    """Import (see the top).  Returns the plan, notes and, per channel,
    whether its timeline id now matches the export's.  *copies*: as for
    plan_import, put in movies/.web by import_folder."""
    root = os.path.realpath(root)
    plan = plan_import(root, data, libraries, remove_others, copies)
    man, z = read_bundle(data)
    notes = install(root, man, z, site, not remove_others, plan["at"])
    if copies:
        n = index_copies(root, copies, notes, {f: h[0] for f, h in plan["at"].items() if h})
        notes.append(f"copies of {n} video(s) in movies/{WEB_DIR}/{WEB_INDEX}")
    ids = timeline_ids(root)
    for c in plan["channels"]:
        c["tl_here"] = ids.get(c["key"])
        c["same"] = bool(c["tl"]) and c["tl"] == c["tl_here"]
    changed(root)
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
        what = (f"follows {say(str(c['follow']))}" if c.get("follow") else
                f"{n} of {n + m + o} found" + (f", {o} copy only" if o else ""))
        lines.append(f"{c['dir']:<24} {what}{' (new here)' if not c['exists'] else ''}{state}")
        for x in c["missing"][:5]:
            lines.append(f"    missing: {x['name']} – {x['how']}")
        if m > 5:
            lines.append(f"    … and {m - 5} more missing")
    if plan["others"]:
        lines.append(("taken off" if plan.get("remove_others") and "notes" in plan else "not in the export, left as they are")
                     + ": " + ", ".join(map(say, plan["others"])))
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


class IndexBusy(ValueError):
    pass


class _IndexLock:
    """web_copies.py's lock: the index is not written by two at once.  A
    short run of it (after each Save or update) is waited for."""
    WAIT = 20

    def __init__(self, root: str):
        self.fp = os.path.join(root, WEB_DIR + ".lock")

    def __enter__(self):
        import fcntl
        self.f, end = open(self.fp, "a+"), time.monotonic() + self.WAIT
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() > end:
                    self.f.close()
                    raise IndexBusy("utilities/web_copies.py is running here – wait for it to finish") from None
                time.sleep(.2)

    def __exit__(self, *a):
        self.f.close()


def import_folder(root: str, src: str, libraries: list[str] = (), apply: bool = False,
                  site: bool = True, remove_others: bool = False,
                  originals_to: str | None = None, originals_in_place: bool = False,
                  quality=None, move: bool = False) -> dict:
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
    copied – a staging folder, never two copies at once."""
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
                        if b and b != os.path.realpath(channels_file.Store(root).at(k)):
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

    plan = apply_import(root, data, libs, site, remove_others, vids)
    plan["notes"] = pre_notes + plan["notes"]
    plan["copies_tally"] = tally if folder else None
    plan["plays"] = plays(root, data)
    return plan


def index_copies(root: str, vids: dict, notes: list | None = None, at: dict | None = None,
                 only: bool = False) -> int:
    """The copies of *vids* (copies.json's "videos") that are in movies/.web
    into its index, keyed by where each video is here (*at*: found
    elsewhere); how many videos.  A copy that isn't here (yet:
    sync_client.py) is left out.  *only*: entries of the same copies under
    another place, from before, go."""
    notes = [] if notes is None else notes
    web = os.path.join(root, WEB_DIR)
    os.makedirs(web, exist_ok=True)
    store = channels_file.Store(root)
    with _IndexLock(root):
        index = _load_index(root)
        mine: dict = {}
        for f, ent in vids.items():
            if not (ent.get("rungs") or ent.get("srt")):
                continue
            got = {r: e for r, e in (ent.get("rungs") or {}).items() if os.path.isfile(copy_path(root, e.get("file")) or "")}
            srt = ent.get("srt") if os.path.isfile(copy_path(root, ent.get("srt")) or "") else None
            if not got and not srt:
                continue
            here = (at or {}).get(f) or os.path.realpath(store.at(f))
            new = {**{k: x for k, x in ent.items() if k not in ("original", "srt")}, "rungs": got, **({"srt": srt} if srt else {})}
            if os.path.isfile(here):          # its original is here: the copies are of it
                st = os.stat(here)
                if (ent.get("src") or {}).get("size") not in (None, st.st_size):
                    notes.append(f"{f}: not the same file here – its copies not added")
                    continue
                new["src"] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
            old = index.get(here) if isinstance(index.get(here), dict) else {}
            # this machine's own win – not another file of the very same copy, or one that is gone
            rungs = {**new["rungs"], **{r: e for r, e in (old.get("rungs") or {}).items()
                                        if r not in new["rungs"] or _another(root, e, new["rungs"][r])}}
            index[here] = {**new, **old, "rungs": rungs, "src": new.get("src", old.get("src"))}
            if srt and not _another(root, {"file": old.get("srt")}, {"file": srt}):
                index[here]["srt"] = srt
            mine.update({e["file"]: here for e in rungs.values() if isinstance(e, dict) and e.get("file")})
        if only:
            for k in [k for k, ent in index.items() if isinstance(ent, dict) and ent.get("rungs") and not os.path.isfile(k)
                      and all(mine.get((e or {}).get("file"), k) != k for e in ent["rungs"].values())]:
                del index[k]
        tmp = os.path.join(web, WEB_INDEX + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(index, fh, indent=1)
        os.replace(tmp, os.path.join(web, WEB_INDEX))
    return len(set(mine.values()))


def _another(root: str, old: dict, new: dict) -> bool:
    """Is *old*'s file here, and another copy than *new*'s?"""
    try:
        a, b = (os.stat(copy_path(root, (e or {}).get("file")) or "") for e in (old, new))
    except OSError:
        return os.path.isfile(copy_path(root, (old or {}).get("file")) or "")
    return a.st_size != b.st_size or abs(a.st_mtime_ns - b.st_mtime_ns) > 2_000_000_000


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


# ── two machines' channels, compared ──────────────────────────────────────
def _channels_at(path: str):
    """The channels of a channels.json, or of a movies folder."""
    if os.path.isdir(path):
        s = channels_file.load(path, write=False)
    elif os.path.isfile(path):
        s = channels_file.Store(os.path.dirname(os.path.abspath(path)), channels_file.check(_read_json(path)))
    else:
        raise ValueError(f"{path} isn't there")
    if not s.items():
        raise ValueError(f"no channels in {path}")
    return s


def compare(a: str, b: str) -> list[dict]:
    """Where the channels of *a* and *b* (a channels.json, or a movies folder
    each) differ in what they play when: per channel the first difference –
    {"key", "entry" (from 1; None: the whole channel), "what", "a", "b"}."""
    import unicodedata
    sa, sb, out = _channels_at(a), _channels_at(b), []

    def rows(s, c):
        return [(unicodedata.normalize("NFC", os.path.basename(e["name"])), s.length(e), "") if "file" in e
                else ("a card", e["us"], e["card"]) for e in c.get("play", [])]
    da, db = dict(sa.items()), dict(sb.items())
    for key in dict.fromkeys([*da, *db]):
        if key not in da or key not in db:
            out.append({"key": key, "entry": None, "what": "the channel", "a": "there" if key in da else "not there",
                        "b": "there" if key in db else "not there"})
            continue
        for what in ("follow", "shift"):
            x, y = (str(d[key].get(what) or 0) for d in (da, db))
            if x != y:
                out.append({"key": key, "entry": None, "what": what, "a": x, "b": y})
        ra, rb = rows(sa, da[key]), rows(sb, db[key])
        i = next((i for i in range(max(len(ra), len(rb))) if ra[i:i + 1] != rb[i:i + 1]), None)
        if i is not None:
            x, y = (r[i] if i < len(r) else ("the end", None, "") for r in (ra, rb))
            n = next(n for n in range(3) if x[n] != y[n])
            out.append({"key": key, "entry": i + 1, "what": ("video", "length (µs)", "card")[n], "a": x[n], "b": y[n]})
    return out


def compare_report(diff: list[dict]) -> str:
    return "\n".join(f"{say(d['key'])}: {'entry ' + str(d['entry']) + ', ' if d['entry'] else ''}{d['what']}:  A {d['a']}  –  B {d['b']}"
                     for d in diff) or "the same: every channel plays the same at the same time"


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
    store, ids, out = channels_file.load(root, write=False), timeline_ids(root), []
    there = channels_file.Store(root, man["channels"])
    for key, c in there.items():
        mine = {e["name"]: e for e in (store.get(key) or {}).get("play", []) if "file" in e}
        pairs: dict = {}
        missing, longer = [], []
        for e in {e["name"]: e for e in c.get("play", []) if "file" in e}.values():
            m = mine.get(e["name"])
            here = local_file(store.at(m["file"]), quality, root)[1] if m else "missing"
            if here == "missing":
                missing.append(e["name"])
            elif store.length(m) != there.length(e):
                longer.append((e["name"], store.length(m), there.length(e)))
            k = (here, man["plays"].get(e["file"]) or "?")
            pairs[k] = pairs.get(k, 0) + 1
        out.append({"dir": say(key), "tl": man["tl"].get(key), "tl_here": ids.get(key),
                    "pairs": sorted(pairs.items(), key=lambda x: -x[1]), "missing": missing, "length": longer})
    return out


def plays_report(rows: list[dict]) -> str:
    """plays() as text: channel 1: 595 × 480p copy here (original there)."""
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
        man, _ = read_bundle(export_bundle(root, None, quality))   # reads only
        ents, index, store = {}, _load_index(root), channels_file.load(root, write=False)
        for f in man["channels"]["videos"]:
            k = os.path.realpath(store.at(f))
            ent = index.get(k)
            if not isinstance(ent, dict):
                continue
            rungs = {r: e for r, e in (ent.get("rungs") or {}).items()
                     if isinstance(e, dict) and os.path.isfile(copy_path(root, e.get("file")) or "")}
            fresh = True
            if os.path.isfile(k):            # copies of an original changed since are not played
                st = os.stat(k)
                fresh = ent.get("src") == {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
            ents[f] = {**ent, "rungs": rungs if fresh else {}}

        def copy_size(e):
            return _size(copy_path(root, e.get("file")) or "")
    keys = [k for k, _ in channels_file.items(man["channels"])]
    want = pick_channels(root, channels, keys)
    need: dict = {}                     # (kind, path there) → what it is
    nothing = []
    for key, c in channels_file.items(man["channels"]):
        if want is not None and key not in want:
            continue
        for f in files_of(c):
            ent, v = ents.get(f) or {}, man["channels"]["videos"][f]
            got = needs(ent, f not in man["gone"], quality)
            if not got:
                nothing.append(f)
                continue
            if got[0] == "original":
                k = ("original", f)
                item = {"kind": "original", "want": f, "size": v.get("size")}
            else:
                e = ent["rungs"][got[0]]
                k = ("copy", e["file"])
                item = {"kind": f"{e.get('height') or got[0]}p copy", "want": e["file"], "size": copy_size(e), "of": f}
            n = need.setdefault(k, {**item, "channels": []})
            if say(key) not in n["channels"]:
                n["channels"].append(say(key))
    scan = _Scan(sources)
    out = {"quality": str(quality), "reference": (os.path.abspath(bundle) if bundle else root),
           "from": "export" if bundle else "movies folder", "made": man.get("made"),
           "sources": scan.folders, "scanned": scan.files,
           "channels": [say(k) for k in keys if want is None or k in want],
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
