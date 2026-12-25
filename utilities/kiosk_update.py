#!/usr/bin/env python3
"""
kiosk_update.py – the latest channels for this kiosk, from the website.

    .venv/bin/python utilities/kiosk_update.py --setup    # once: where from, name, password
    .venv/bin/python utilities/kiosk_update.py            # fetch what is new, then play it
    .venv/bin/python utilities/kiosk_update.py --check    # only say (exit 0 up to date, 10 something new)
    .venv/bin/python utilities/kiosk_update.py --nightly 04:00    # by itself every night (off: --nightly off)

The name and password come from the website's setup page (Watching tab,
Kiosks).  Several addresses may be given: each run asks them all and takes the
one with the newest channels, the quickest if they are the same.  Only what
isn't here comes over; a run that was cut off goes on where it was.  The
channels change in one step at the end, when every file is here, and the
player picks them up by itself.

By itself: off, until --nightly HH:MM turns it on for this kiosk (a line in
your crontab; --nightly off takes it out, --nightly alone says how it is).  It
starts fetching an hour before and changes the channels at that time, so
kiosks set to the same time change together, however long each one's download
takes (one that isn't done by then: as soon as it is).  The last run's words
are in pytv-update.log.  Kept in ~/.config/pytv/update.json (only you
can read it).  A password goes over https only, or inside your own network.
"""
from __future__ import annotations

import argparse
import base64
import datetime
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
EARLY = 60                               # minutes: fetching starts this long before


class Stop(Exception):
    pass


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
    part, url = dst + ".part", f"{site}{PREFIX}{c['quality']}/{urllib.parse.quote(rel)}"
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
                raise Stop(f"{rel}: {site} answers {e.code} – the channels may just have changed there; run it again") from e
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


def update(c: dict, movies: str, check: bool, at: str | None = None) -> int:
    movies = os.path.realpath(movies)
    os.makedirs(movies, exist_ok=True)
    st_fp, stage = os.path.join(movies, STATE), os.path.join(movies, STAGE)
    site, ls = ask(c)
    old = cb._read_json(st_fp) or {}
    if old.get("version") == ls["version"] and old.get("quality") == c["quality"]:
        print(f"up to date ({site})")
        return 0
    todo, want = [], set()
    for rel, size, mtime_ns in ls["files"]:
        dst = cb._in(stage, rel)
        if not dst:
            raise Stop(f"{site} names a file outside its folder: {rel!r}")
        want.add(dst)
        if rel in (cb.BUNDLE_ZIP, cb.COPIES_JSON) or not _same(here(movies, rel), size, mtime_ns):
            todo.append((rel, int(size), int(mtime_ns), dst))
    left = [t for t in todo if not _same(t[3], t[1], t[2])]
    total = sum(t[1] for t in left)
    print(f"new channels at {site}: {len(left)} file(s) to fetch, {total / 1e9:.2f} GB")
    if check:
        return 10
    free = shutil.disk_usage(movies).free
    if total > free - (500 << 20):
        raise Stop(f"not enough room: {total / 1e9:.1f} GB to come, {free / 1e9:.1f} GB free – nothing changed")
    for d, _, files in os.walk(stage):               # an earlier run's, not wanted any more
        for n in files:
            fp = os.path.join(d, n)
            if fp not in want and fp.removesuffix(".part") not in want:
                os.remove(fp)
    done, said = 0, time.monotonic()
    for rel, size, mtime_ns, dst in left:
        fetch(c, site, rel, size, mtime_ns, dst)
        done += size
        if time.monotonic() - said > 10:
            said = time.monotonic()
            print(f"  {done / 1e9:.2f} of {total / 1e9:.2f} GB", flush=True)
    if at:
        wait = until(at)
        if wait:
            print(f"fetched; the channels change at {at}", flush=True)
            time.sleep(wait)
    plan = cb.import_folder(movies, stage, apply=True, quality=None if c["quality"] == "all" else c["quality"], move=True)
    print(cb.report(plan))
    shutil.rmtree(stage, ignore_errors=True)
    bad = [x["dir"] for x in plan["channels"] if not x.get("same") or x["missing"]]
    if bad:
        print("⚠ not as at the website: " + ", ".join(bad))
        return 1
    with open(st_fp + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"version": ls["version"], "quality": c["quality"], "from": site, "at": int(time.time())}, f)
    os.replace(st_fp + ".tmp", st_fp)
    print("ready: plays the same as the website")
    return 0


def until(at: str, now: datetime.datetime | None = None) -> float:
    """Seconds until *at* today or tomorrow, if that is what this run was
    started ahead of; 0: it is past already."""
    now = now or datetime.datetime.now()
    h, m = map(int, at.split(":"))
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if t < now:
        t += datetime.timedelta(days=1)
    left = (t - now).total_seconds()
    return left if left <= EARLY * 60 + 5 else 0.0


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
            start = (h * 60 + m - EARLY) % 1440
            cmd = " ".join(map(shlex.quote, [os.path.join(ROOT, ".venv", "bin", "python"), os.path.join(ROOT, "utilities", "kiosk_update.py"),
                                             "--at", f"{h:02d}:{m:02d}", "--movies", os.path.abspath(movies)]))
            cmd += f" > {shlex.quote(os.path.join(ROOT, 'pytv-update.log'))} 2>&1"
            rest.append(f"{start % 60} {start // 60} * * * {cmd.replace('%', chr(92) + '%')} {MARK}")
        if at != "off" or mine:
            _crontab("".join(x + "\n" for x in rest))
        mine = [x for x in rest if x.endswith(MARK)]
    got = re.search(r"--at (\d\d:\d\d)", mine[0]) if mine else None
    print(f"every night: on, the channels change at {got[1]}" if got else "every night: off")


def setup(a) -> dict:
    sites = a.site or input("The website's address (several: with spaces between): ").split()
    name = a.name or input("This kiosk's name, as in the setup page: ").strip()
    q = a.quality or str(getattr(config, "LOCAL_QUALITY", "")).rstrip("p")
    q = q if q in QUALITIES else "all"
    password = os.environ.get("PYTV_UPDATE_PASSWORD") or getpass.getpass("Its password (not shown): ").strip()
    c = {"sites": [site_url(s) for s in sites], "name": name, "password": password, "quality": q}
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
    ap.add_argument("--quality", choices=QUALITIES, help="with --setup: the size to fetch (default: LOCAL_QUALITY)")
    ap.add_argument("--check", action="store_true", help="only say whether there is something new")
    ap.add_argument("--nightly", nargs="?", const="", metavar="HH:MM|off", help="every night by itself, changing the channels at "
                    "that time; off: not any more; nothing: say how it is (default: off)")
    ap.add_argument("--at", help=argparse.SUPPRESS)        # the nightly run: fetch now, change then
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
            return update(c, a.movies, a.check, a.at)
    except (Stop, ValueError) as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
