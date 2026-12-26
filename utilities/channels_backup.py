#!/usr/bin/env python3
"""
channels_backup.py – the part of backup.sh that knows channels.json.

    channels_backup.py files MOVIES           # the videos the channels play, that are here (NUL between)
    channels_backup.py extra MOVIES BACKUP    # channels here that the backup doesn't have, one a line
    channels_backup.py put MOVIES BACKUP [--drop]   # its channels into MOVIES; --drop: those others go

BACKUP is the backup's library folder, unpacked.  One from before
channels.json has channel folders in it: read into the same.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import channels_file as cf  # noqa: E402


def backed_up(src: str, movies: str) -> cf.Store:
    if os.path.exists(os.path.join(src, cf.FILE)):
        return cf.Store(movies, cf.load(src, write=False).data)
    return cf.from_folders(src, movies=movies)


def here(movies: str) -> cf.Store | None:
    try:
        return cf.load(movies, write=False)
    except ValueError as e:
        print(f"  ! {e}", file=sys.stderr)
        return None


def links(src: str, movies: str) -> None:
    """The library's links as in the backup; one here that leads somewhere
    stays if the backup's would lead nowhere on this computer."""
    lib, mine = os.path.join(src, cf.LIBRARY), os.path.join(movies, cf.LIBRARY)
    if os.path.islink(lib):                      # the library itself was a link
        to = os.readlink(lib)
        if not os.path.lexists(mine) or os.path.islink(mine) and not os.path.exists(mine):
            if os.path.islink(mine):
                os.remove(mine)
            os.symlink(to, mine)
        elif os.path.isdir(to) and os.path.realpath(mine) != os.path.realpath(to):
            for top in sorted({f.split("/")[0] for f in backed_up(src, movies).data["videos"]}):
                if not os.path.lexists(os.path.join(mine, top)) and os.path.isdir(os.path.join(to, top)):
                    os.symlink(os.path.join(to, top), os.path.join(mine, top))
        return
    for d, dirs, files in os.walk(lib):
        for n in dirs + files:
            s = os.path.join(d, n)
            if not os.path.islink(s):
                continue
            to, at = os.readlink(s), os.path.join(movies, cf.LIBRARY, os.path.relpath(s, lib))
            if os.path.lexists(at):
                if not os.path.islink(at):
                    print(f"  ! kept {at} – a real file or folder is there", file=sys.stderr)
                    continue
                if os.readlink(at) == to or os.path.exists(at) and not os.path.exists(os.path.join(os.path.dirname(at), to)):
                    continue
                os.remove(at)
            os.makedirs(os.path.dirname(at), exist_ok=True)
            os.symlink(to, at)


def put(movies: str, src: str, drop: bool) -> None:
    now = here(movies)
    keep = []
    if now and not drop:
        have = {k for k, _ in backed_up(src, movies).items()}
        for key, c in now.items():
            if key not in have:
                keep.append((key, c, [(os.path.realpath(now.at(e["file"])), now.data["videos"][e["file"]]) if "file" in e else None
                                      for e in c.get("play", [])]))
    links(src, movies)
    s = backed_up(src, movies)
    for key, c, reals in keep:                  # (the library's links may lead elsewhere now)
        for e, r in zip(c.get("play", []), reals):
            if r:
                e["file"] = s.name(r[0])
                v = s.data["videos"].setdefault(e["file"], dict(r[1]))
                if v["us"] != r[1]["us"]:
                    e.setdefault("us", r[1]["us"])
        s.put(key, c)
    s.save()
    gone = [f for f in s.data["videos"] if not os.path.isfile(s.at(f))]
    print(f"  {len(s.items())} channels, {len(s.data['videos'])} videos.")
    if gone:
        print(f"{len(gone)} video(s) aren't on this computer, e.g.:\n" + "\n".join("  " + s.at(f) for f in gone[:3])
              + "\nPut the videos back (4, from its videos backup) or fix those channels on the setup page.")


def main() -> int:
    what, movies, *rest = sys.argv[1:]
    try:
        if what == "files":
            s = cf.load(movies, write=False)
            for r in sorted({os.path.realpath(s.at(f)) for f in s.data["videos"]}):
                if os.path.isfile(r):
                    sys.stdout.buffer.write(os.fsencode(r) + b"\0")
        elif what == "extra":
            now, have = here(movies), {k for k, _ in backed_up(rest[0], movies).items()}
            for key, c in now.items() if now else []:
                if key not in have:
                    print((f"hidden {key[1:]}" if key.startswith("~") else f"channel {key}") + (f" ({c['name']})" if c.get("name") else ""))
        else:
            put(movies, rest[0], "--drop" in rest)
    except ValueError as e:
        print(f"  ! {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
