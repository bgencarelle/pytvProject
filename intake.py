"""
intake.py – new videos into the one place for them, movies/library.

movies/library is a folder, or a link to one on a bigger disk.  Videos put
there (over rsync, a USB disk …) are simply used.  For videos added on the
setup page from anywhere else the page asks: copy them in, or use them where
they are (a link to their folder is made in the library).  Copied in, a video
keeps its folder's name, its captions come along, and the original stays
where it is; on the library's own disk it takes no more room (a hard link).
"""
from __future__ import annotations

import os
import shutil

import channels_file

SPARE = 2_000_000_000                    # room left on the library's disk


def outside(store: channels_file.Store, reals) -> list[str]:
    """The files of *reals* that the library doesn't have."""
    return [r for r in dict.fromkeys(reals) if os.path.isfile(r) and store.known(r) is None]


def captions_of(video: str) -> list[str]:
    """The .srt files of *video*, beside it or in subs/ (as captions.find_srt)."""
    stem, out = os.path.splitext(os.path.basename(video))[0].lower() + ".", []
    for d in (os.path.dirname(video), os.path.join(os.path.dirname(video), "subs")):
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        out += [os.path.join(d, n) for n in names if n.lower().endswith(".srt") and n.lower().startswith(stem)]
    return out


def same(a: str, b: str) -> bool:
    try:
        x, y = os.stat(a), os.stat(b)
    except OSError:
        return False
    return x.st_size == y.st_size and abs(x.st_mtime_ns - y.st_mtime_ns) < 2_000_000_000


def places(store: channels_file.Store, reals) -> dict[str, str]:
    """{video outside the library: its place there}, the same each time it is
    asked: <the folder's name>/<its place in that folder>.  Nothing there is
    ever written over: another file of that name → "<folder> (2)"."""
    out, by = {}, {}
    todo = outside(store, reals)
    where, home = store.folders_for(todo), os.path.realpath(os.path.expanduser("~"))
    for r in todo:
        by.setdefault(where.get(r) or os.path.dirname(r), []).append(r)
    lib = os.path.realpath(store.library)
    taken: set[str] = set()
    for folder, rs in sorted(by.items()):
        base = "new" if folder in (home, "/") else os.path.basename(folder).lstrip(".").replace("\\", "-") or "new"
        name, n = base, 2
        while True:
            top = os.path.join(lib, name)
            if name not in taken and not os.path.islink(top) and (not os.path.lexists(top) or os.path.isdir(top)) and all(
                    not os.path.lexists(p) or same(r, p) for r in rs for p in [os.path.join(top, os.path.relpath(r, folder))]):
                break
            name, n = f"{base} ({n})", n + 1
        taken.add(name)
        out.update({r: os.path.join(top, os.path.relpath(r, folder)) for r in rs})
    return out


def look(store: channels_file.Store, reals) -> dict:
    """What the page asks about: how many, how big, from where."""
    to = places(store, reals)
    return {"n": len(to), "bytes": sum(os.path.getsize(r) for r in to),
            "folders": sorted({os.path.dirname(r) for r in to})}


def bring(store: channels_file.Store, reals, told=lambda done, all_: None) -> int:
    """Copy them in; told(bytes done, of).  Broken off, what is whole stays
    and is not copied again."""
    todo = {}
    for r, p in places(store, reals).items():
        todo[r] = p
        for c in captions_of(r):
            todo.setdefault(c, os.path.join(os.path.dirname(p), os.path.relpath(c, os.path.dirname(r))))
    todo = {a: b for a, b in todo.items() if not os.path.lexists(b)}
    lib = os.path.realpath(store.library)
    if os.path.islink(store.library) and not os.path.isdir(lib):
        raise ValueError(f"the library's folder {lib} isn't there – is its disk plugged in?")
    os.makedirs(lib, exist_ok=True)
    dev = os.stat(lib).st_dev
    size = {a: os.path.getsize(a) for a in todo}
    all_, done = sum(size.values()), 0
    need = sum(n for a, n in size.items() if os.stat(a).st_dev != dev)
    free = shutil.disk_usage(lib).free
    if need and need + SPARE > free:
        raise ValueError(f"no room in the library: {need / 1e9:.1f} GB to copy, {free / 1e9:.1f} GB free")
    told(0, all_)
    for a, b in todo.items():
        os.makedirs(os.path.dirname(b), exist_ok=True)
        part = b + ".part"
        try:
            if os.path.lexists(part):
                os.remove(part)
            try:
                if size[a] == 0 or os.stat(a).st_dev != dev:
                    raise OSError
                os.link(a, part)
            except OSError:
                with open(a, "rb") as f, open(part, "wb") as g:
                    at = 0
                    while chunk := f.read(8 << 20):
                        g.write(chunk)
                        at += len(chunk)
                        told(done + at, all_)
                shutil.copystat(a, part)
            os.rename(part, b)
        except BaseException:
            if os.path.lexists(part):
                os.remove(part)
            raise
        done += size[a]
        told(done, all_)
    return len(todo)
