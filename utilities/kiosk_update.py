#!/usr/bin/env python3
"""
kiosk_update.py – the latest channels for this kiosk, or this web server,
from the main website.

    .venv/bin/python utilities/kiosk_update.py --setup    # once: where from, name, password
    .venv/bin/python utilities/kiosk_update.py            # fetch what is new
    .venv/bin/python utilities/kiosk_update.py --check    # only say (exit 0 up to date, 10 something new)
    .venv/bin/python utilities/kiosk_update.py --nightly 04:00    # by itself every night (off: --nightly off)

The name and password come from the website's setup page (Watching tab,
Kiosks).  Several addresses may be given: each run asks them all and takes the
one with the newest channels, the quickest if they are the same.

First the schedule: small, so this machine is in step within seconds.  Then
the videos it lacks, the smallest first; each plays as soon as it is here, the
card “Missing video” holds the time of the others.  A run that was cut off
goes on where it was.  Players pick everything up by themselves.

Another web server: --setup --quality web (every size its viewers may get,
hidden channels too).  Its channels and site settings become the main site's
at each update that brings something new; changes made there are lost.

By itself: off, until --nightly HH:MM turns it on for this machine (a line in
your crontab; --nightly off takes it out, --nightly alone says how it is).
Kiosks set to the same time change together: the schedule comes first.  The
last run's words are in pytv-update.log.  Settings are in
~/.config/pytv/update.json (only you can read it).  A password goes over
https only, or inside your own network.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import fcntl
import getpass
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import channel_bundle as cb  # noqa: E402
import config  # noqa: E402
from kiosks import PREFIX, QUALITIES  # noqa: E402

CONF = os.path.expanduser("~/.config/pytv/update.json")
STATE = ".pytv-update.json"              # in movies: what was fetched last
STAGE = os.path.join(".pytv-clone", "update")


MARK = "# pytv kiosk_update"              # our one line in the crontab
AT_ONCE = 3                              # downloads side by side
SPARE = 500 << 20                        # room always left on the disk
TELL = 30                                # s between two lists of what has arrived (each is read by the players)
PART = ".fetch"                          # a download going on, beside where it goes


class Stop(Exception):
    pass


class Gone(Stop):
    """A file of the list isn't there any more: the channels changed."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The password goes to the address that was given, nowhere else."""

    def redirect_request(self, *a, **k):
        return None


_open = urllib.request.build_opener(_NoRedirect).open


def site_url(s: str) -> str:
    """An address as typed → https://host (http only inside a private network)."""
    s = s.strip().rstrip("/")
    u = urllib.parse.urlsplit(s if "://" in s else "https://" + s)
    if u.scheme not in ("http", "https") or not u.hostname or u.username:
        raise Stop(f"not a website address: {s}")
    if u.scheme == "http":
        try:
            ip = ipaddress.ip_address(u.hostname)
            near = ip.is_private or ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")
        except ValueError:
            near = u.hostname == "localhost" or u.hostname.endswith(".local")
        if not near:
            raise Stop(f"{s}: the password would go over the internet in the open – use https://")
    return f"{u.scheme}://{u.netloc}"


def get(c: dict, url: str, headers: dict | None = None, timeout: float = 30):
    auth = base64.b64encode(f"{c['name']}:{c['password']}".encode()).decode()
    return _open(urllib.request.Request(url, headers={"Authorization": "Basic " + auth, "User-Agent": "pytv-kiosk",
                                                      **(headers or {})}), timeout=timeout)


def ask(c: dict) -> tuple[str, dict]:
    """(the best address, its list): the newest channels, then the quickest."""
    got = []
    for s in c["sites"]:
        t = time.monotonic()
        try:
            with get(c, f"{s}{PREFIX}list?q={c['quality']}", timeout=60) as r:
                ls = json.load(r)
            got.append((-int(ls["made"]), time.monotonic() - t, s, ls))
        except urllib.error.HTTPError as e:
            print(f"⚠ {s}: " + ("the name or password is wrong, or was withdrawn" if e.code == 401 else f"answers {e.code}"))
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"⚠ {s}: no answer ({getattr(e, 'reason', e)})")
    if not got:
        raise Stop("no address had channels for this kiosk – nothing changed, it plays on as it is")
    got.sort(key=lambda g: g[:2])
    return got[0][2], got[0][3]


def here(movies: str, rel: str) -> str | None:
    """Where an import puts the file *rel* of an export (None: only read)."""
    top, _, rest = rel.partition("/")
    base = {cb.COPIES_DIR: os.path.join(movies, cb.WEB_DIR), cb.ORIGINALS_DIR: os.path.join(movies, "library"),
            cb.STATIC_DIR: movies}.get(top)
    return cb._in(base, rest) if base and rest else None


def _same(fp: str | None, size: int, mtime_ns: int) -> bool:
    try:
        st = os.stat(fp) if fp else None
    except OSError:
        return False
    return bool(st) and st.st_size == size and abs(st.st_mtime_ns - mtime_ns) < 2_000_000_000


def fetch(c: dict, site: str, rel: str, size: int, mtime_ns: int, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    part, url = dst + PART, f"{site}{PREFIX}{c['quality']}/{urllib.parse.quote(rel)}"
    for attempt in range(5):
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if have > size:
            os.remove(part)
            have = 0
        if have < size or not size:
            # (If-Range: the file's validator, as web_player.py makes it – changed since: all of it again)
            h = {"Range": f"bytes={have}-", "If-Range": f'"{size:x}-{mtime_ns:x}"'} if have else {}
            try:
                with get(c, url, h) as r, open(part, "ab" if r.status == 206 else "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
            except urllib.error.HTTPError as e:
                raise (Gone if e.code == 404 else Stop)(f"{rel}: {site} answers {e.code}") from e
            except OSError as e:
                if attempt == 4:
                    raise Stop(f"{rel}: the connection broke ({e}) – run it again, it goes on from here") from e
                time.sleep(2 ** attempt)
                continue
        if os.path.getsize(part) == size:
            os.utime(part, ns=(mtime_ns, mtime_ns))
            os.replace(part, dst)
            return
    raise Stop(f"{rel}: came over incomplete – run it again")


def _tidy(movies: str) -> None:
    """Downloads begun for files no longer wanted."""
    for top in (os.path.join(movies, cb.WEB_DIR), os.path.join(movies, "library")):
        for d, _, files in os.walk(top):
            for n in files:
                if n.endswith(PART):
                    os.remove(os.path.join(d, n))


def update(c: dict, movies: str, check: bool) -> int:
    """0: all here; 1: something isn't; 3: it changed there meanwhile."""
    movies = os.path.realpath(movies)
    os.makedirs(movies, exist_ok=True)
    st_fp, stage = os.path.join(movies, STATE), os.path.join(movies, STAGE)
    site, ls = ask(c)
    old = cb._read_json(st_fp) or {}
    new = (old.get("version"), old.get("quality")) != (ls["version"], c["quality"])
    papers, lack = [], []
    for rel, size, mtime_ns in ls["files"]:
        f = (rel, int(size), int(mtime_ns))
        if rel in (cb.BUNDLE_ZIP, cb.COPIES_JSON):
            papers.append((*f, os.path.join(stage, rel)))
            continue
        dst = here(movies, rel)
        if not dst:
            raise Stop(f"{site} names a file outside its folder: {rel!r}")
        if not _same(dst, f[1], f[2]):
            lack.append((*f, dst))
    if not new and not lack:
        print(f"up to date ({site})")
        return 0
    total = sum(f[1] for f in lack)
    print(f"{site}: {'a new schedule, ' if new else ''}{len(lack)} file(s) to fetch, {total / 1e9:.2f} GB", flush=True)
    if check:
        return 10

    # the schedule
    for f in papers:
        if new or not _same(f[3], f[1], f[2]):
            fetch(c, site, *f)
    ok = True
    if new:
        for rel, _, _, dst in lack:       # another original of that name: its length would be the old one's
            if rel.startswith(cb.ORIGINALS_DIR + "/") and os.path.isfile(dst):
                os.remove(dst)
        plan = cb.import_folder(movies, stage, apply=True, later=True)
        off = [x["dir"] for x in plan["channels"] if not x.get("same")]
        ok = not off
        print("the schedule is in: " + ("in step with the website" if ok else "⚠ not the same here: " + ", ".join(off)), flush=True)
        with open(st_fp + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"version": ls["version"], "quality": c["quality"], "from": site, "at": int(time.time())}, f)
        os.replace(st_fp + ".tmp", st_fp)

    # the videos, the smallest first; each plays once it is here
    data, _, cj = cb.read_source(stage)
    man, vids = cb.read_bundle(data)[0], (cj or {}).get("videos") or {}

    def one(f):
        if shutil.disk_usage(movies).free < f[1] + SPARE:
            raise Stop("no room on the disk")
        fetch(c, site, *f)
        return f
    wrong, changed, done, told, said = {}, False, 0, 0.0, time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        jobs = [pool.submit(one, f) for f in sorted(lack, key=lambda f: f[1])]
        for job in concurrent.futures.as_completed(jobs):
            try:
                f = job.result()
            except Gone:
                changed = True
                continue
            except (Stop, OSError) as e:
                wrong[str(e)] = wrong.get(str(e), 0) + 1
                continue
            done += f[1]
            if f[0].startswith(cb.COPIES_DIR + "/") and time.monotonic() - told > TELL:
                cb.index_copies(movies, man, vids)
                told = time.monotonic()
            if time.monotonic() - said > 10:
                said = time.monotonic()
                print(f"  {done / 1e9:.2f} of {total / 1e9:.2f} GB", flush=True)
    if lack:
        cb.index_copies(movies, man, vids)
    for text, n in list(wrong.items())[:5]:
        print(f"⚠ {text}" + (f" ({n} files)" if n > 1 else ""))
    if changed:
        return 3
    if wrong:
        print("the rest: run it again, it goes on from here; until then a card holds their time")
        return 1
    # a channel's link to a whole folder of originals: put in place once they are all here
    if any(e["dir"] and not os.path.exists(os.path.join(movies, *x["dir"].split("/"), e["name"]))
           for x in man["channels"] for e in x["entries"]):
        plan = cb.import_folder(movies, stage, apply=True)
        ok = all(x.get("same") for x in plan["channels"])
    shutil.rmtree(stage, ignore_errors=True)
    _tidy(movies)
    print("ready: every video is here" if ok else "⚠ every video is here, but not every channel is in step")
    return 0 if ok else 1


def _crontab(new: str | None = None) -> str:
    """This user's crontab; *new*: written instead."""
    try:
        r = subprocess.run(["crontab", "-l"] if new is None else ["crontab", "-"], input=new, capture_output=True, text=True)
    except FileNotFoundError:
        raise Stop("this machine has no cron: sudo apt install cron") from None
    if r.returncode and not (new is None and "no crontab" in r.stderr):    # (never written over unread)
        raise Stop(f"crontab: {r.stderr.strip() or r.returncode} – nothing changed")
    return r.stdout if new is None and not r.returncode else ""


def nightly(at: str, movies: str) -> None:
    """*at* "HH:MM": on; "off"; "": only say."""
    old = _crontab()
    mine = [x for x in old.splitlines() if x.endswith(MARK)]
    if at:
        rest = [x for x in old.splitlines() if not x.endswith(MARK)]
        if at != "off":
            if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", at):
                raise Stop("a time as 04:00, or off")
            if not cb._read_json(CONF):
                raise Stop("not set up yet: utilities/kiosk_update.py --setup")
            h, m = map(int, at.split(":"))
            cmd = " ".join(map(shlex.quote, [os.path.join(ROOT, ".venv", "bin", "python"), os.path.join(ROOT, "utilities", "kiosk_update.py"),
                                             "--movies", os.path.abspath(movies)]))
            cmd += f" > {shlex.quote(os.path.join(ROOT, 'pytv-update.log'))} 2>&1"
            rest.append(f"{m} {h} * * * {cmd.replace('%', chr(92) + '%')} {MARK}")
        if at != "off" or mine:
            _crontab("".join(x + "\n" for x in rest))
        mine = [x for x in rest if x.endswith(MARK)]
    print("every night: on, at {1:0>2}:{0:0>2}".format(*mine[0].split()[:2]) if mine else "every night: off")


def setup(a) -> dict:
    sites = a.site or input("The website's address (several: with spaces between): ").split()
    name = a.name or input("This kiosk's name, as in the setup page: ").strip()
    q = a.quality or str(getattr(config, "LOCAL_QUALITY", "")).rstrip("p")
    q = q if q in QUALITIES else "all"
    sites, old = [site_url(s) for s in sites], cb._read_json(CONF) or {}
    # the password from before – for the same name, and never to another address
    kept = old.get("password") if old.get("name") == name and set(sites) <= set(old.get("sites") or []) else None
    if a.kept and not kept:
        raise Stop("no password kept for this")
    password = kept if a.kept else os.environ.get("PYTV_UPDATE_PASSWORD") or kept \
        or getpass.getpass("Its password (not shown): ").strip()
    c = {"sites": sites, "name": name, "password": password, "quality": q}
    if not (c["sites"] and name and password):
        raise Stop("an address, a name and a password are needed")
    ask(c)                                           # do they work?
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    fd = os.open(CONF + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=1)
    os.replace(CONF + ".tmp", CONF)
    print(f"works – kept in {CONF}.  Now: .venv/bin/python utilities/kiosk_update.py\n"
          "(by itself every night: off; turn it on with --nightly 04:00)")
    return c


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--setup", action="store_true", help="where from, this kiosk's name and password")
    ap.add_argument("--site", action="append", help="with --setup: the website's address (repeatable)")
    ap.add_argument("--name", help="with --setup: this kiosk's name")
    ap.add_argument("--kept", action="store_true", help="with --setup: the password from before, or fail")
    ap.add_argument("--quality", choices=QUALITIES, help="with --setup: the size to fetch (default: LOCAL_QUALITY); web: for another web server")
    ap.add_argument("--check", action="store_true", help="only say whether there is something new")
    ap.add_argument("--nightly", nargs="?", const="", metavar="HH:MM|off", help="every night at that time by itself; "
                    "off: not any more; nothing: say how it is (default: off)")
    ap.add_argument("--movies", default=config.MOVIES_PATH)
    a = ap.parse_args()
    try:
        if a.setup:
            setup(a)
            return 0
        if a.nightly is not None:
            nightly(a.nightly, a.movies)
            return 0
        c = cb._read_json(CONF)
        if not c:
            raise Stop("not set up yet: utilities/kiosk_update.py --setup")
        os.makedirs(a.movies, exist_ok=True)
        with open(os.path.join(a.movies, ".pytv-update.lock"), "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Stop("another update is running") from None
            for _ in range(3):                       # (changed there while fetching: the new list)
                rc = update(c, a.movies, a.check)
                if rc != 3:
                    return rc
            raise Stop("the channels keep changing there – run it again later")
    except (Stop, ValueError) as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
