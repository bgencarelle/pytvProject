"""
people.py – "Add a person" on the setup page (configure.py).

An interview project is one video per person and question, kept as one folder
per question (Marker 01/23_karla_H264_Marker 1.mov) and shown by channels that
play every question in turn ("Marker 01 - 23_karla_…") or every person in turn
("23 - Marker 01 - 23_karla_…").  A new person comes as a folder of loose files
(petra_H264_Marker 1.mov).  look() works out who that is, their number, where
each file goes and what it is called in each kind of channel; nothing is
touched.  move() sorts the files in, as part of a Save, and undo() takes that
back if the Save fails.  A link's name decides its place (ordering.py), so
someone put after person 10 of 23 is "10m" in the channels – nobody else's
links change – while the files keep the next free number.
"""
from __future__ import annotations

import os
import re

from ordering import VIDEO_RE, natural_key

LOOSE_RE = re.compile(r"^(?:\d+[a-z]?_)?([^_\s]+)((?:_[^_]+)*?)_(?:marker|question)[\s_-]*0*(\d+)(\.[a-z0-9.]+)$", re.I)
BY_QUESTION_RE = re.compile(r"^(.+?) - (\d+[a-z]?)_([^_\s]+)", re.I)
BY_PERSON_RE = re.compile(r"^(\d+[a-z]?) - (.+?) - \d+[a-z]?_([^_\s]+)", re.I)
MARKER_RE = re.compile(r"marker[\s_-]*0*(\d+)", re.I)


def _links(d: str) -> list[str]:
    try:
        return [n for n in os.listdir(d) if VIDEO_RE.search(n) and os.path.islink(os.path.join(d, n))]
    except OSError:
        return []


def channels(dirs: dict) -> tuple[dict, dict, dict]:
    """({channel: "question" | "person"}, {place key: word}, {question: its folder})
    of the channel folders *dirs* made of people and questions."""
    kinds, folk, folders = {}, {}, {}
    for ch, d in dirs.items():
        names = _links(d)
        per = [m for m in map(BY_PERSON_RE.match, names) if m]
        que = [] if per else [m for m in map(BY_QUESTION_RE.match, names) if m]
        if not names or len(per or que) < 0.9 * len(names):
            continue
        kinds[str(ch)] = "person" if per else "question"
        for m in per or que:
            folk.setdefault((m[1] if per else m[2]).lower(), m[3])
        for n in names:
            real = os.path.dirname(os.path.realpath(os.path.join(d, n)))
            mk = MARKER_RE.search(os.path.basename(real))
            if mk:
                folders.setdefault(int(mk[1]), real)
    return kinds, folk, folders


def between(key: str, nxt: str | None) -> str:
    """A place after *key* and before *nxt* ("10", "11" → "10m")."""
    num, low = re.match(r"(\d+)([a-z]?)", key).groups()
    high = nxt[len(num):] if nxt and re.fullmatch(num + r"[a-z]", nxt) else ""
    a, b = ord(low) if low else 96, ord(high) if high else 123
    if b - a < 2:
        raise ValueError(f"no room between {key} and {nxt} – choose another place")
    return num + chr((a + b) // 2)


def look(folder: str, dirs: dict, who: str = "", after: str = "") -> dict:
    """What adding the person in *folder* means; see the top."""
    kinds, folk, folders = channels(dirs)
    if not kinds:
        raise ValueError("no channel here is made of people and questions "
                         "(“Marker 01 - 23_karla_…”) – make those first")
    known = {w.lower() for w in folk.values()}
    found: dict[str, dict] = {}
    subs: dict = {}
    twice = []
    places = [folder] + sorted((e.path for e in os.scandir(folder) if e.is_dir()
                                and (MARKER_RE.search(e.name) or e.name.lower() == "subs")), key=natural_key)
    places += [os.path.join(p, "subs") for p in places[1:] if os.path.isdir(os.path.join(p, "subs"))]
    for d in places:
        for n in sorted(os.listdir(d), key=natural_key):
            m = LOOSE_RE.match(n)
            if not m or m[1].lower() in known:
                continue
            if VIDEO_RE.search(n):
                p = found.setdefault(m[1].lower(), {"who": m[1], "files": {}})
                if int(m[3]) in p["files"]:
                    twice.append(n)
                else:
                    p["files"][int(m[3])] = (os.path.join(d, n), m)
            elif n.lower().endswith(".srt"):
                subs.setdefault((m[1].lower(), int(m[3])), []).append((os.path.join(d, n), m))
    if not found:
        raise ValueError("no new person in this folder: their videos are named like “petra_H264_Marker 1.mov”")
    pick = found.get(who.lower()) or next(iter(found.values()))
    word = pick["who"]
    order = sorted(folk, key=natural_key)
    width = max(len(re.match(r"\d+", k)[0]) for k in order)
    num = str(max(int(re.match(r"\d+", k)[0]) for k in order) + 1).zfill(width)
    after = after.lower() if after.lower() in folk else order[-1]
    nxt = order[order.index(after) + 1] if after != order[-1] else None
    place = num if nxt is None else between(after, nxt)
    home = os.path.dirname(next(iter(folders.values()))) if folders else folder
    files, moves = [], []
    for q, (src, m) in sorted(pick["files"].items()):
        d = folders.get(q) or os.path.join(home, f"Marker {q:02d}")
        tail = f"{word}{m[2]}_Marker {q}"
        to = os.path.join(d, f"{num}_{tail}{m[4]}")
        fold = os.path.basename(d)
        files.append({"question": q, "file": os.path.basename(src), "to": to,
                      "hidden": f"{fold} - {num}_{tail}{m[4]}",
                      "names": {"question": f"{fold} - {place}_{tail}{m[4]}",
                                "person": f"{place} - {fold} - {place}_{tail}{m[4]}"}})
        if os.path.realpath(src) != os.path.realpath(to):
            moves.append([src, to])
        for s, sm in subs.get((word.lower(), q), []):
            sd = os.path.join(d, "subs") if os.path.isdir(os.path.join(d, "subs")) else d
            st = os.path.join(sd, f"{num}_{tail}{sm[4]}")
            if os.path.realpath(s) != os.path.realpath(st):
                moves.append([s, st])
    return {"who": word, "others": [p["who"] for p in found.values() if p is not pick],
            "number": num, "after": after, "people": [{"key": k, "who": folk[k]} for k in order],
            "channels": kinds, "files": files, "moves": moves, "twice": twice,
            "missing": sorted(set(folders) - set(pick["files"])),
            "taken": [t for _, t in moves if os.path.lexists(t)]}


def move(moves: list, allowed) -> list:
    """Sort the files in; returns what was done, for undo()."""
    todo = [(str(a), str(b)) for a, b in moves]
    for a, b in todo:
        if not (allowed(os.path.realpath(a)) and allowed(os.path.realpath(b)) and os.path.isfile(a)
                and all(VIDEO_RE.search(x) or x.lower().endswith(".srt") for x in (a, b))):
            raise ValueError(f"can't move {os.path.basename(a)} to {b}")
        if os.path.lexists(b):
            raise ValueError(f"{b} is there already – nothing was moved")
    done: list = []
    try:
        for a, b in todo:
            d = os.path.dirname(b)
            if not os.path.isdir(d):
                os.makedirs(d)
            try:
                os.rename(a, b)
            except OSError as e:
                raise ValueError(f"{os.path.basename(a)} can't be moved into {d} ({e.strerror}) – "
                                 "are both on the same disk?") from None
            done.append((a, b))
    except ValueError:
        undo(done)
        raise
    return done


def undo(done: list) -> None:
    for a, b in reversed(done):
        try:
            if not os.path.lexists(a):
                os.rename(b, a)
        except OSError:
            pass
