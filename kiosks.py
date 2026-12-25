"""
kiosks.py – the channels for kiosks (machines with the local player) and for
other web servers, from this website, each with a password of its own.

The setup page's Watching tab makes a kiosk's password: shown once, kept
here only as its SHA-256 (.kiosks.json, readable by its owner alone, never in
a clone or an export).  It is random and long, so it can't be guessed.  On the
kiosk utilities/kiosk_update.py asks (HTTP Basic: the kiosk's name, its
password):

    /media/kiosk/list?q=480      {"version", "made", "files": [[path, size, mtime_ns], …]}
    /media/kiosk/480/<path>      one of those files (Range: resumes)

*q*: the size the kiosk plays, as LOCAL_QUALITY; "web": what another web
server sends its viewers, hidden channels too; "all": everything.  What is
listed is an export folder (channel_bundle.export_folder) of links, made again
when the channels change.  Under /media/, which the bots' fail2ban filter
(setup_server.sh) already lets be.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, ".kiosks.json")
PREFIX = "/media/kiosk/"
STAGE = ".pytv-kiosk"                    # in movies: the lists' folders of links
QUALITIES = ("180", "360", "480", "720", "1080", "web", "all")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,30}$")
_LOCK, _BUILD = threading.Lock(), threading.Lock()
_LISTS: dict = {}                        # (movies, quality) → (stamp, the list, {path: file})
SEEN: dict = {}                          # kiosk → when it last asked (this run)


def _hash(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


def load(fp: str | None = None) -> list[dict]:
    try:
        with open(fp or FILE, encoding="utf-8") as f:
            got = json.load(f)["kiosks"]
        return [k for k in got if isinstance(k, dict) and isinstance(k.get("name"), str) and isinstance(k.get("hash"), str)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _save(kiosks: list[dict]) -> None:
    tmp = FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"kiosks": kiosks}, f, indent=1)
    os.replace(tmp, FILE)


def public() -> list[dict]:
    """For the setup page: no password, no hash."""
    return [{"name": k["name"], "made": k.get("made", 0)} for k in load()]


def add(name: str) -> str:
    """A new kiosk, or a new password for one there is; the password."""
    name = str(name or "").strip()
    if not NAME_RE.match(name):
        raise ValueError("a kiosk's name: letters, digits, - and _ (up to 31)")
    password = secrets.token_urlsafe(24)
    with _LOCK:
        _save([k for k in load() if k["name"].lower() != name.lower()]
              + [{"name": name, "hash": _hash(password), "made": int(time.time())}])
    return password


def remove(name: str) -> None:
    with _LOCK:
        _save([k for k in load() if k["name"] != name])


def who(header: str | None) -> str | None:
    """The kiosk an Authorization header is from (None: nobody's)."""
    try:
        kind, _, blob = (header or "").partition(" ")
        if kind.lower() != "basic":
            return None
        name, _, password = base64.b64decode(blob, validate=True).decode().partition(":")
    except ValueError:                   # (bad base64 and bad UTF-8 too)
        return None
    given, found = _hash(password), None
    for k in load():
        if hmac.compare_digest(k["hash"], given) and k["name"].lower() == name.lower():
            found = k["name"]
    return found


def _dirs(movies: str, quality: str) -> dict:
    """The channels sent (the local player leaves hidden ones out)."""
    import channel_bundle as cb
    return {k: d for k, d in cb.channel_dirs(movies).items() if quality == "web" or not k.startswith("hidden")}


def _stamp(movies: str, quality: str) -> tuple:
    """Changes when what a kiosk would get does."""
    import channel_bundle as cb
    out = []
    dirs = [d for _, d in sorted(_dirs(movies, quality).items())]
    for fp in [os.path.join(movies, "pytv.json"), os.path.join(movies, cb.WEB_DIR, cb.WEB_INDEX),
               *(os.path.join(d, n) for d in dirs for n in ("playlist.json", "channel.json"))]:
        try:
            st = os.stat(fp)
            out.append((fp, st.st_size, st.st_mtime_ns))
        except OSError:
            pass
    return tuple(out)


def listing(movies: str, quality: str) -> tuple[dict, dict]:
    """(the list as sent, {path: file}) – made again only after a change."""
    import channel_bundle as cb
    movies = os.path.realpath(movies)
    key = (movies, quality)
    with _BUILD:
        stamp = _stamp(movies, quality)
        got = _LISTS.get(key)
        if got and got[0] == stamp:
            return got[1], got[2]
        out = os.path.join(movies, STAGE, quality)
        s = cb.export_folder(movies, out, list(_dirs(movies, quality)), quality if quality in ("all", "web") else f"plays:{quality}",
                             static=quality != "web", links=True)
        table = {}
        for rel in [cb.BUNDLE_ZIP, cb.COPIES_JSON, *(f for f, _ in s["files"])]:
            fp = os.path.join(out, *rel.split("/"))
            if os.path.isfile(fp):
                table[rel.replace(os.sep, "/")] = fp
        files = []
        for rel, fp in table.items():
            st = os.stat(fp)
            files.append([rel, st.st_size, st.st_mtime_ns])
        sent = {"version": hashlib.sha256(repr(stamp).encode()).hexdigest()[:16],
                "made": max([x[2] for x in stamp], default=0) // 1_000_000_000,
                "files": files, "missing": len(s["missing"])}
        _LISTS[key] = (stamp, sent, table)
        return sent, table
