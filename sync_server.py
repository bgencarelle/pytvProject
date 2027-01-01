#!/usr/bin/env python3
"""
sync_server.py – what a kiosk or a backup web server may ask of this machine,
the main server, over SSH: the list of channel files, and those files (rsync).

Not started by hand.  machines.sh makes the account pytv-sync, whose keys (one
a machine) are all tied to a small script of root's that runs this, as the
user PyTV runs as – whatever the other machine asked for is only the last
argument here, never a command:

    sync_server.py <movies> <machine> "pytv-channels web"
    sync_server.py <movies> <machine> "rsync --server --sender -tLe.LsfxCIvu --partial . web/f/<id> …"

Anything else is refused.  A file is asked for by its <id> alone (its size,
then a hash: sorted by name they come the smallest first), never by a path,
so there is no way to name another file.  Sizes: a kiosk's, as LOCAL_QUALITY;
"web": what another web server sends its viewers, hidden channels too; "all":
everything, the originals too.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
STAGE = ".pytv-sync"                     # in movies: per size, a folder of links and its list
STATE = ".pytv-update.json"              # in movies: what sync_client.py fetched last, if this is a backup itself
LOG = os.path.join(HERE, "pytv-sync.log")      # who asked when (machines.sh shows it)
QUALITIES = ("180", "360", "480", "720", "1080", "web", "all")
_Q = "|".join(QUALITIES)
LIST_RE = re.compile(rf"pytv-channels ({_Q})")
# what our rsync asks (sync_client.py), its letters after "e." being what that version can do
RSYNC_RE = re.compile(rf"rsync --server --sender -[tLvz]+(?:e[0-9.]*[A-Za-z]*)?((?: --(?:partial|timeout=\d{{1,5}}))*) \.((?: (?:{_Q})/f/[0-9a-f]{{28}})+)")
FLAGS_RE = re.compile(r" (-[tLvz]+(?:e[0-9.]*[A-Za-z]*)?) ")


def _channels(movies: str, quality: str) -> list[str]:
    """The channels sent (the local player leaves hidden ones out)."""
    import channels_file
    return [k for k, _ in channels_file.load(movies).items() if quality == "web" or not k.startswith("~")]


def _stamp(movies: str, quality: str) -> str:
    """Changes when what a machine would get does."""
    import channel_bundle as cb
    out = [quality]
    for fp in [os.path.join(movies, n) for n in (cb.channels_file.FILE, "pytv.json", os.path.join(cb.WEB_DIR, cb.WEB_INDEX))]:
        try:
            st = os.stat(fp)
            out.append((fp, st.st_size, st.st_mtime_ns))
        except OSError:
            pass
    return hashlib.sha256(repr(out).encode()).hexdigest()[:16]


def file_id(rel: str, size: int, mtime_ns: int) -> str:
    return f"{size:012x}" + hashlib.sha256(f"{rel}\0{size}\0{mtime_ns}".encode()).hexdigest()[:16]


def listing(movies: str, quality: str) -> dict:
    """{"version", "made", "files": [[id, path in an export, size, mtime_ns], …]};
    made again only after a change.  Beside it f/: the ids, links to the files."""
    import channel_bundle as cb
    movies = os.path.realpath(movies)
    top = os.path.join(movies, STAGE)
    os.makedirs(top, exist_ok=True)
    fp, ids = os.path.join(top, quality + ".json"), os.path.join(top, quality, "f")
    with open(os.path.join(top, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        stamp = _stamp(movies, quality)
        got = cb._read_json(fp)
        if got and got.get("version") == stamp:
            return got
        out = os.path.join(top, quality, "export")
        s = cb.export_folder(movies, out, _channels(movies, quality), quality if quality in ("all", "web") else f"plays:{quality}",
                             static=quality != "web", links=True)
        os.makedirs(ids, exist_ok=True)
        files, made = [], 0
        for rel in dict.fromkeys([cb.BUNDLE_ZIP, cb.COPIES_JSON, *(f.replace(os.sep, "/") for f, _ in s["files"])]):
            real = os.path.realpath(os.path.join(out, *rel.split("/")))
            try:
                st = os.stat(real)
            except OSError:
                continue
            i = file_id(rel, st.st_size, st.st_mtime_ns)
            files.append([i, rel, st.st_size, st.st_mtime_ns])
            at = os.path.join(ids, i)
            if not (os.path.islink(at) and os.readlink(at) == real):
                if os.path.lexists(at):
                    os.remove(at)
                os.symlink(real, at)
            made = max(made, st.st_mtime_ns // 1_000_000_000)
        for old in set(os.listdir(ids)) - {f[0] for f in files}:
            os.remove(os.path.join(ids, old))
        sent = {"version": stamp, "made": made, "files": files}
        with open(fp + ".tmp", "w", encoding="utf-8") as f:
            json.dump(sent, f)
        os.replace(fp + ".tmp", fp)
        return sent


def as_of(movies: str) -> int | None:
    """When these channels were last saved – on the server they are edited on:
    a backup server passes on what it was told with them (None: nothing yet)."""
    import channel_bundle as cb
    saved = 0
    for n in (cb.channels_file.FILE, "pytv.json"):
        try:
            saved = max(saved, int(os.stat(os.path.join(movies, n)).st_mtime))
        except OSError:
            pass
    st = cb._read_json(os.path.join(movies, STATE)) or {}
    if isinstance(st.get("at"), int) and saved <= st["at"] + 5:
        return st.get("as_of")                 # (not edited here since)
    return saved


def rsync_args(asked: str) -> list[str] | None:
    """The rsync to run for *asked*, put together again from its checked
    parts (None: not one of ours)."""
    m = RSYNC_RE.fullmatch(asked)
    if not m:
        return None
    return ["rsync", "--server", "--sender", FLAGS_RE.search(asked)[1], *m[1].split(), ".", *m[2].split()]


def main() -> int:
    if len(sys.argv) != 4:
        print("for machines.sh – see the top of this file", file=sys.stderr)
        return 2
    movies, name, asked = os.path.realpath(sys.argv[1]), re.sub(r"[^A-Za-z0-9_-]", "", sys.argv[2])[:31], sys.argv[3]
    m = LIST_RE.fullmatch(asked)
    if m:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M')}  {name}  {m[1]}\n")
        json.dump({**listing(movies, m[1]), "as_of": as_of(movies)}, sys.stdout)
        return 0
    args = rsync_args(asked)
    if args:
        os.chdir(os.path.join(movies, STAGE))
        os.execv("/usr/bin/rsync", args)
    if asked.startswith("pytv-list "):       # (before channels.json)
        print("PyTV is newer there: update it here (git pull), then bash sync.sh", file=sys.stderr)
        return 1
    print("PyTV: this key only fetches the channels (bash sync.sh)", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
