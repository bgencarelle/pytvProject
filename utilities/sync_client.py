#!/usr/bin/env python3
"""
sync_client.py – the latest channels for this kiosk, or this web server, from
the main server: rsync over SSH.  bash sync.sh asks everything and runs
this; without questions, for scripts:

    .venv/bin/python utilities/sync_client.py            # fetch what is new
    .venv/bin/python utilities/sync_client.py --check    # only say (exit 0 up to date, 10 something new)
    .venv/bin/python utilities/sync_client.py --nightly 04:00    # by itself every night (off: --nightly off)
    .venv/bin/python utilities/sync_client.py --key      # this machine's key, for machines.sh there
    .venv/bin/python utilities/sync_client.py --setup --host tv.example.org --port 22 --name foyer --quality 480
    .venv/bin/python utilities/sync_client.py --backup --host tv2.example.org --port 22    # when that one is down (off: --no-backup)

This machine has a key of its own (~/.config/pytv/sync_key; it never leaves
here).  On the main server it opens the account pytv-sync, where it can fetch
channel files and nothing else (sync_server.py, machines.sh).

First the schedule: small, so this machine is in step within seconds.  Then
the videos it lacks, the smallest first; each plays as soon as it is here, the
card “Missing video” holds the time of the others.  A run that was cut off
goes on where it was.  Players pick everything up by themselves.

Another web server: --quality web (every size its viewers may get, hidden
channels too).  Its channels and site settings become the main site's at each
update that brings something new; changes made there are lost.

A backup server is asked only when the main one can't be reached, and its
channels are taken only if they aren't older than those here.

By itself: off, until --nightly HH:MM turns it on for this machine (a line in
your crontab; --nightly alone says how it is).  The last run's words are in
pytv-update.log.  Settings: ~/.config/pytv/update.json.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import channel_bundle as cb  # noqa: E402
import channels_file  # noqa: E402
import config  # noqa: E402
from sync_server import QUALITIES, STATE  # noqa: E402

CONF = os.path.expanduser("~/.config/pytv/update.json")
KEY = os.path.join(os.path.dirname(CONF), "sync_key")
ACCOUNT = os.environ.get("PYTV_SYNC_USER", "pytv-sync")      # (another: the tests)
STAGE = os.path.join(".pytv-clone", "update")
COMING = ".pytv-coming"                  # in movies: what rsync is bringing, under its ids

HELD = 20                                # s until a server that hung up is asked again
MARK = "# pytv kiosk_update"              # our one line in the crontab
AT_ONCE = 300                            # files a connection (rsync takes under 1000)
SPARE = 500 << 20                        # room always left on the disk
TELL = 30                                # s between two lists of what has arrived (each is read by the players)
TRIES = 5                                # connections in a row that bring nothing new


class Stop(Exception):
    pass


class Down(Stop):
    """The server can't be reached (not: it refused)."""


def ssh(c: dict, batch: bool = True) -> list[str]:
    """ssh with this machine's own key and nothing else; not *batch*: it may
    ask whether that is the right server (the first time)."""
    return ["ssh", "-i", KEY, "-p", str(c["port"]), "-o", "IdentitiesOnly=yes", "-o", "PreferredAuthentications=publickey",
            "-o", "ControlPath=none", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=20", "-o", "ClearAllForwardings=yes",
            *(["-o", "BatchMode=yes"] if batch else [])]


def ask(c: dict, batch: bool = True) -> dict:
    """The list of what this machine should have."""
    for again in (True, False):
        r = subprocess.run([*ssh(c, batch), f"{ACCOUNT}@{c['host']}", f"pytv-channels {c['quality']}"], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, stdin=subprocess.DEVNULL if batch else None, text=True)
        # after a few keys it didn't know, an SSH server hangs up on that address for some seconds
        if not (again and r.returncode == 255 and re.search(r"Connection (closed|reset) by|banner exchange", r.stderr or "")):
            break
        time.sleep(HELD)
    try:
        ls = json.loads(r.stdout) if r.returncode == 0 else None
        for i, rel, size, mtime_ns in ls["files"]:
            if not (re.fullmatch(r"[0-9a-f]{28}", i) and isinstance(rel, str) and isinstance(size, int) and isinstance(mtime_ns, int)):
                raise ValueError
        return ls
    except (ValueError, KeyError, TypeError):
        why = ((r.stderr or "").strip().splitlines() or [f"exit {r.returncode}"])[-1]
        if "only fetches the channels" in why:
            why = "PyTV is older there: update it on that server first (git pull)"
        down = r.returncode == 255 and not re.search(r"Permission denied|verification failed|Too many auth", r.stderr or "")
        raise (Down if down else Stop)(f"{c['host']}: {why} – nothing changed, this machine plays on as it is") from None


def source(c: dict) -> tuple[dict, dict, bool]:
    """(where to fetch from, its list, is it the backup server?)"""
    try:
        return c, ask(c), False
    except Down:
        b = c.get("backup")
        if not b:
            raise
        print(f"⚠ {c['host']} can't be reached – asking the backup server, {b['host']}", flush=True)
        c = {**c, **b}
        return c, ask(c), True


def here(movies: str, rel: str) -> str | None:
    """Where an import puts the file *rel* of an export (None: only read)."""
    top, _, rest = rel.partition("/")
    base = {cb.COPIES_DIR: os.path.join(movies, cb.WEB_DIR), cb.ORIGINALS_DIR: os.path.join(movies, channels_file.LIBRARY),
            cb.STATIC_DIR: movies}.get(top)
    return cb._in(base, rest) if base and rest else None


def _same(fp: str | None, size: int, mtime_ns: int) -> bool:
    try:
        st = os.stat(fp) if fp else None
    except OSError:
        return False
    return bool(st) and st.st_size == size and abs(st.st_mtime_ns - mtime_ns) < 2_000_000_000


def own(movies: str, rel: str) -> bool:
    """Is the original *rel* in a folder of this machine's own – the library,
    or its folder there, is a link?"""
    lib = os.path.join(movies, channels_file.LIBRARY)
    return os.path.islink(lib) or os.path.islink(os.path.join(lib, rel.split("/")[1]))


def moved(movies: str, lack: list) -> list:
    """The originals of *lack* that are in the library under another name (as
    before a folder was renamed there) are put in place; the rest."""
    if os.path.islink(os.path.join(movies, channels_file.LIBRARY)):
        return lack                              # (nothing is moved in a folder of this machine's own)
    want = {(os.path.basename(f[1]), f[2]): f for f in lack if f[1].startswith(cb.ORIGINALS_DIR + "/")}
    used = {os.path.realpath(channels_file.Store(movies).at(x)) for x in channels_file.load(movies).data["videos"]} if want else set()
    got = set()
    for top, _, names in os.walk(os.path.join(movies, channels_file.LIBRARY)) if want else ():
        for n in names:
            fp = os.path.join(top, n)
            f = want.get((n, os.path.getsize(fp))) if os.path.isfile(fp) and not os.path.islink(fp) else None
            if f and f[0] not in got and os.path.realpath(fp) not in used and _same(fp, f[2], f[3]):
                os.makedirs(os.path.dirname(f[4]), exist_ok=True)
                os.replace(fp, f[4])
                got.add(f[0])
    return [f for f in lack if f[0] not in got]


def under_other_names(movies: str, lack: list) -> dict:
    """{id: file here}: copies of *lack* that are in movies/.web in another
    folder there (as web_copies.py named them once): name, size and date."""
    want: dict = {}
    for f in lack:
        if f[1].startswith(cb.COPIES_DIR + "/"):
            want.setdefault((os.path.basename(f[1]), f[2]), []).append(f)
    out: dict = {}
    for top, _, names in os.walk(os.path.realpath(os.path.join(movies, cb.WEB_DIR))) if want else ():
        for n in names:
            fp = os.path.join(top, n)
            for f in want.get((n, os.path.getsize(fp)), ()) if os.path.isfile(fp) else ():
                if _same(fp, f[2], f[3]):
                    out.setdefault(f[0], fp)
    return out


def put_in_place(lack: list, found: dict) -> list:
    """Those get their name as a second one of the same file (no room taken);
    the rest of *lack*, also where a disk can't do that."""
    rest = []
    for f in lack:
        try:
            if f[0] not in found:
                raise OSError
            os.makedirs(os.path.dirname(f[4]), exist_ok=True)
            tmp = f[4] + ".tmp"
            if os.path.lexists(tmp):
                os.remove(tmp)
            os.link(found[f[0]], tmp)
            os.replace(tmp, f[4])
        except OSError:
            rest.append(f)
    return rest


def fetch(c: dict, files: list, movies: str, arrived) -> list:
    """*files* [(id, rel, size, mtime_ns, dst), …] by rsync, the smallest first;
    arrived(file) as each is in its place.  → those that are not there any more."""
    coming = os.path.join(movies, COMING)
    os.makedirs(coming, exist_ok=True)
    left = {f[0]: f for f in sorted(files, key=lambda f: f[0])}
    gone: list = []

    def settle() -> int:                  # what is whole: to its place
        n = 0
        for i in sorted(set(os.listdir(coming)) & left.keys()):
            f, at = left[i], os.path.join(coming, i)
            if _same(at, f[2], f[3]):
                os.makedirs(os.path.dirname(f[4]), exist_ok=True)
                os.replace(at, f[4])
                del left[i]
                arrived(f)
                n += 1
        return n
    idle, why = 0, ""
    while left:
        batch, room = [], shutil.disk_usage(movies).free - SPARE
        for f in list(left.values())[:AT_ONCE]:
            room -= f[2]
            if room < 0 and "/" in f[1]:         # (the schedule: always)
                break
            batch.append(f)
        if not batch:
            raise Stop("no room on the disk")
        before = sum(e.stat().st_size for e in os.scandir(coming))
        with tempfile.TemporaryFile("w+") as err:
            p = subprocess.Popen(["rsync", "-tL", "--partial", "--timeout=120", "-e", shlex.join(ssh(c)),
                                  *(f"{ACCOUNT}@{c['host']}:{c['quality']}/f/{f[0]}" for f in batch), coming + "/"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err)
            try:
                n = 0
                while p.poll() is None:
                    time.sleep(.3)
                    n += settle()
            finally:
                if p.poll() is None:
                    p.terminate()
                    p.wait()
            n += settle()
            err.seek(0)
            said = err.read().strip().splitlines()
        if p.returncode in (0, 23, 24):   # it went through: what didn't come has changed there, or can't be read
            for f in batch:
                if f[0] in left:
                    gone.append(left.pop(f[0]))
            continue
        why = next((x for x in said if not x.startswith("rsync error")), f"rsync: exit {p.returncode}")
        idle = 0 if n or sum(e.stat().st_size for e in os.scandir(coming)) > before else idle + 1
        if idle >= TRIES:
            raise Stop(f"the connection broke ({why})")
        time.sleep(min(2 ** idle, 15))
    return gone


def update(c: dict, movies: str, check: bool) -> int:
    """0: all here; 1: something isn't; 3: it changed there meanwhile."""
    movies = os.path.realpath(movies)
    os.makedirs(movies, exist_ok=True)
    st_fp, stage = os.path.join(movies, STATE), os.path.join(movies, STAGE)
    c, ls, spare = source(c)
    site = c["host"]
    old = cb._read_json(st_fp) or {}
    new = (old.get("version"), old.get("quality")) != (ls["version"], c["quality"])
    if spare and old.get("version"):
        mine, theirs = old.get("as_of"), ls.get("as_of")
        if mine is None or theirs is None or theirs < mine:
            print(f"the channels here are newer than {site}'s, or it can't be told: kept")
            return 0
        if theirs == mine and old.get("quality") == c["quality"]:
            new = False                          # the same ones: only what is missing
    papers, lack = [], []
    for i, rel, size, mtime_ns in ls["files"]:
        f = (i, rel, size, mtime_ns)
        if rel in (cb.BUNDLE_ZIP, cb.COPIES_JSON):
            papers.append((*f, os.path.join(stage, rel)))
            continue
        dst = here(movies, rel)
        if not dst:
            raise Stop(f"{site} names a file outside its folder: {rel!r}")
        if _same(dst, size, mtime_ns):
            continue
        if rel.startswith(cb.ORIGINALS_DIR + "/") and os.path.isfile(dst) and own(movies, rel):
            if os.path.getsize(dst) != size:     # a folder of this machine's own: nothing in it is replaced
                print(f"⚠ another file is here, left as it is: {dst}")
            continue
        lack.append((*f, dst))
    if not new and not spare and not check and ls.get("as_of") is not None and old.get("as_of") != ls["as_of"]:
        with open(st_fp + ".tmp", "w", encoding="utf-8") as f:       # (fetched before this was kept, or saved unchanged)
            json.dump({**old, "as_of": ls["as_of"]}, f)
        os.replace(st_fp + ".tmp", st_fp)
    if not new and not lack:
        print(f"up to date ({site})")
        return 0
    found = under_other_names(movies, lack)
    if found:
        print(f"{len(found)} file(s) are here already, in another folder: used, not fetched")
        lack = [f for f in lack if f[0] not in found] if check else put_in_place(lack, found)
    total = sum(f[2] for f in lack)
    print(f"{site}: {'a new schedule, ' if new else ''}{len(lack)} file(s) to fetch, {total / 1e9:.2f} GB", flush=True)
    if check:
        return 10

    # what an earlier run began and is no longer wanted
    if os.path.isdir(os.path.join(movies, COMING)):
        for i in set(os.listdir(os.path.join(movies, COMING))) - {f[0] for f in papers + lack}:
            os.remove(os.path.join(movies, COMING, i))

    # the schedule
    if fetch(c, [f for f in papers if not _same(f[4], f[2], f[3])], movies, lambda f: None):
        return 3
    data, _, cj = cb.read_source(stage)
    (man, z), vids = cb.read_bundle(data), (cj or {}).get("videos") or {}
    ok = True
    if new:
        lib = os.path.join(movies, channels_file.LIBRARY)
        for top in {f.split("/")[0] for f in man["channels"]["videos"]}:
            at = os.path.join(lib, top)
            if os.path.islink(at) and not os.path.exists(at):
                os.remove(at)                    # a link that leads nowhere: the videos come here
        cb.install(movies, man, z)
        lack = moved(movies, lack)
        cb.index_copies(movies, vids, only=True)
        cb.changed(movies)
        ids = cb.timeline_ids(movies)
        off = [cb.say(k) for k, tl in man["tl"].items() if ids.get(k) != tl]
        ok = not off
        print("the schedule is in: " + ("in step with the website" if ok else "⚠ not the same here: " + ", ".join(off)), flush=True)
        with open(st_fp + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"version": ls["version"], "quality": c["quality"], "from": site, "at": int(time.time()), "as_of": ls.get("as_of")}, f)
        os.replace(st_fp + ".tmp", st_fp)

    # the videos, the smallest first; each plays once it is here
    done, told, said, wrong, gone = 0, 0.0, time.monotonic(), "", []

    def arrived(f):
        nonlocal done, told, said
        done += f[2]
        if f[1].startswith(cb.COPIES_DIR + "/") and time.monotonic() - told > TELL:
            with contextlib.suppress(cb.IndexBusy):      # (the copy maker is at it: next time)
                cb.index_copies(movies, vids)
            told = time.monotonic()
        if time.monotonic() - said > 10:
            said = time.monotonic()
            print(f"  {done / 1e9:.2f} of {total / 1e9:.2f} GB", flush=True)
    try:
        gone = fetch(c, lack, movies, arrived)
    except Stop as e:
        wrong = str(e)
    if lack or found:
        try:
            cb.index_copies(movies, vids)
        except cb.IndexBusy as e:                # the next run does it
            with contextlib.suppress(OSError):
                os.remove(st_fp)
            wrong = wrong or str(e)
    if wrong:
        print(f"⚠ {wrong}\nthe rest: run it again, it goes on from here; until then a card holds their time")
        return 1
    if gone:
        return 3
    shutil.rmtree(stage, ignore_errors=True)
    shutil.rmtree(os.path.join(movies, COMING), ignore_errors=True)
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
    """*at* "HH:MM": every night; "5m": every 5 minutes; "off"; "": only say."""
    old = _crontab()
    mine = [x for x in old.splitlines() if x.endswith(MARK)]
    if at:
        rest = [x for x in old.splitlines() if not x.endswith(MARK)]
        if at != "off":
            often = re.fullmatch(r"(5|10|15|20|30)m", at)
            if not often and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", at):
                raise Stop("a time as 04:00, minutes as 5m (5, 10, 15, 20 or 30), or off")
            if not (cb._read_json(CONF) or {}).get("host"):
                raise Stop("not set up yet: bash sync.sh")
            h, m = ("*", f"*/{often[1]}") if often else map(int, at.split(":"))
            cmd = " ".join(map(shlex.quote, [os.path.join(ROOT, ".venv", "bin", "python"), os.path.join(ROOT, "utilities", "sync_client.py"),
                                             "--movies", os.path.abspath(movies), "--log", os.path.join(ROOT, "pytv-update.log")]))
            cmd += " > /dev/null 2>&1"
            rest.append(f"{m} {h} * * * {cmd.replace('%', chr(92) + '%')} {MARK}")
        if at != "off" or mine:
            _crontab("".join(x + "\n" for x in rest))
        mine = [x for x in rest if x.endswith(MARK)]
    if mine and mine[0].startswith("*/"):
        print(f"by itself: every {mine[0].split()[0][2:]} minutes")
    else:
        print("every night: on, at {1:0>2}:{0:0>2}".format(*mine[0].split()[:2]) if mine else "every night: off")


def key() -> str:
    """This machine's public key; made the first time."""
    if not os.path.isfile(KEY):
        os.makedirs(os.path.dirname(KEY), mode=0o700, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "pytv", "-f", KEY], check=True, stdin=subprocess.DEVNULL)
    return " ".join(subprocess.run(["ssh-keygen", "-y", "-f", KEY], check=True, capture_output=True, text=True).stdout.split()[:2])


def setup(a) -> None:
    if not (a.host and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]*", a.host) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,30}", a.name or "")):
        raise Stop("--setup needs --host (the main server) and --name (this machine's)")
    q = a.quality or str(getattr(config, "LOCAL_QUALITY", "")).rstrip("p")
    c = {"host": a.host, "port": a.port, "name": a.name, "quality": q if q in QUALITIES else "all"}
    key()
    ask(c, batch=not sys.stdin.isatty())              # does it work?
    b = (cb._read_json(CONF) or {}).get("backup")
    save({**c, "backup": b} if b and b["host"] != a.host else c)
    print(f"{a.host} lets this machine fetch the channels")


def backup(a) -> None:
    """--backup: the server asked when the main one is down; --no-backup: none."""
    c = cb._read_json(CONF) or {}
    if not c.get("host"):
        raise Stop("not set up yet: bash sync.sh")
    c.pop("backup", None)
    if a.backup:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]*", a.host or "") or (a.host, a.port) == (c["host"], c["port"]):
            raise Stop("--backup needs --host: another server than the main one")
        b = {"host": a.host, "port": a.port}
        ask({**c, **b}, batch=not sys.stdin.isatty())
        c["backup"] = b
    save(c)
    print(f"when {c['host']} is down: {a.host}" if a.backup else "no backup server")


def save(c: dict) -> None:
    fd = os.open(CONF + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=1)
    os.replace(CONF + ".tmp", CONF)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--setup", action="store_true", help="where from (its key has to be let in there first)")
    ap.add_argument("--backup", action="store_true", help="another server (--host, --port), asked when the main one is down")
    ap.add_argument("--no-backup", action="store_true", help="no backup server any more")
    ap.add_argument("--host", help="with --setup: the main server's address for SSH (--backup: the backup server's)")
    ap.add_argument("--port", type=int, default=22, help="with --setup, --backup: its SSH port (22)")
    ap.add_argument("--name", help="with --setup: this machine's name")
    ap.add_argument("--quality", choices=QUALITIES, help="with --setup: the size to fetch (default: LOCAL_QUALITY); web: for another web server")
    ap.add_argument("--key", action="store_true", help="print this machine's public key (made the first time)")
    ap.add_argument("--check", action="store_true", help="only say whether there is something new")
    ap.add_argument("--nightly", nargs="?", const="", metavar="HH:MM|5m|off", help="every night at that time by itself; 5m: every 5 minutes; "
                    "off: not any more; nothing: say how it is (default: off)")
    ap.add_argument("--log", help="write there instead of on the screen (not while another update is running: it writes there)")
    ap.add_argument("--movies", default=config.MOVIES_PATH)
    a = ap.parse_args()
    try:
        if a.key:
            print(key())
            return 0
        if a.setup:
            setup(a)
            return 0
        if a.backup or a.no_backup:
            backup(a)
            return 0
        if a.nightly is not None:
            nightly(a.nightly, a.movies)
            return 0
        c = cb._read_json(CONF)
        if not (c and c.get("host")):           # (none, or one of the web download before)
            raise Stop("not set up yet: bash sync.sh")
        os.makedirs(a.movies, exist_ok=True)
        with open(os.path.join(a.movies, ".pytv-update.lock"), "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Stop("another update is running") from None
            if a.log:
                with open(a.log, "w", encoding="utf-8") as f:
                    os.dup2(f.fileno(), 1)
                    os.dup2(f.fileno(), 2)
            for _ in range(3):                       # (changed there while fetching: the new list)
                rc = update(c, a.movies, a.check)
                if rc != 3:
                    return rc
            raise Stop("the channels keep changing there (or a video can't be read) – run it again later")
    except (Stop, ValueError, OSError, subprocess.CalledProcessError) as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
