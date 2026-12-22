#!/usr/bin/env python3
"""
pytv_clone.py – copy one PyTV machine's channels to another over SSH: the
channels, the site's settings, fonts and sounds, and by preset the videos –
so both play the same channel at the same moment.

    python3 utilities/pytv_clone.py pull user@server                           # a web server: a look
    python3 utilities/pytv_clone.py pull user@server --apply                   # … for real
    python3 utilities/pytv_clone.py pull user@server --preset local --quality 480 --apply   # on a Pi
    python3 utilities/pytv_clone.py push pi@kiosk.local --preset local --apply # from the server: all

pull runs on the machine that receives, push on the one that sends.  Both
sides need this repository (--remote-repo, default the same path under the
remote home).  ssh logs in once – a key, or the password typed at its own
prompt (this tool never sees it) – and every later ssh and rsync of the
run goes over that one connection, closed at the end (--no-share: a
fresh login each time).

Presets – each brings the channels, the site's settings, fonts and sounds:
  web      … and what the browser player sends: the copies up to the
           site's best picture (setup page, max_quality), the original
           where it is sent (best picture "source", or no copy) – a web
           server that plays the same as soon as it is done
  local    … for the local player (a kiosk), with its static video:
           --quality all (the default): everything – originals, every
           copy, captions; --quality 480 (or 1080, 720, 360, 180): only
           what a player set to it plays – each video's copy up to that
           size (else its lightest), or the original where it is no
           bigger – far less to send; set LOCAL_QUALITY = "480" there
  full     … the originals only
--no-media: the channels and settings alone, no videos – the receiving
machine finds its own (--library DIR, as channels_sync.py import).
Originals go to --originals-to DIR there (default <movies>/library);
copies always into <movies>/.web, where the players look for them.

Without --apply it only looks: on the sending side an export is put in
<movies>/.pytv-clone/ (hard links where it can), only its small files come
over, rsync says what the videos would weigh, and the import shows its
plan; the export says what it brings by kind (copies, originals,
captions, static) with the total, every file with --list, and each video
it can't bring (no original, no copy there).  With --apply the export
goes over (rsync --partial: an interrupted run resumes) and is imported:
the receiving machine's players pick it up by themselves.  --clean
removes the .pytv-clone folders afterwards.

It stops when the two machines' REFERENCE_START_TIME or REFERENCE_TZ
differ (config.py): their schedules could never match.  It never sends
the remote key and never edits config.py.  The timeline id of every
channel is reported: "same timeline" means it plays in step.

--ssh "ssh -p 2222 -i key" changes how the other machine is reached.
It ends with "ready", or what isn't: a channel on another timeline, a
video missing, the receiving machine's clock not synced (chrony).
Exit 0: done, every channel the same timeline; 1: some differ or videos
are missing; 2: it stopped (an error, or the reference differs).
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config  # noqa: E402
import channel_bundle as cb  # noqa: E402

STAGE = ".pytv-clone"
PRESETS = {
    #           export --videos, import --quality, a LOCAL_QUALITY hint, the static video
    "web":    ("web", None, None, False),
    "local":  ("all", None, None, True),           # --quality 480: ("plays:480", "480", "480", True)
    "full":   ("source", "source", "source", False),
}
INFO = ("import json, os, config, chrony_status; print(json.dumps({'ref': config.REFERENCE_START_TIME, "
        "'tz': config.REFERENCE_TZ, 'movies': os.path.abspath(config.MOVIES_PATH), "
        "'quality': getattr(config, 'LOCAL_QUALITY', 'source'), 'home': os.path.expanduser('~'), "
        "'synced': bool(chrony_status.tracking().get('synced'))}))")


class Stop(Exception):
    pass


def default_remote_repo() -> str:
    home = os.path.expanduser("~")
    return ("~/" + os.path.relpath(ROOT, home)) if ROOT.startswith(home + os.sep) else ROOT


class Remote:
    """The other machine: commands over SSH, in its PyTV repository."""

    def __init__(self, host: str, ssh: str, repo: str):
        self.host, self.ssh, self.repo = host, shlex.split(ssh), repo

    def sh(self, cmd: str, capture: bool = True) -> subprocess.CompletedProcess:
        """*cmd* run there in the repository ("$P": its Python)."""
        repo = ('"$HOME"/' + shlex.quote(self.repo[2:]) if self.repo.startswith("~/")
                else shlex.quote(self.repo))
        # stop there if it isn't a PyTV repository: never run in some other folder
        full = (f'cd {repo} && [ -f utilities/channels_sync.py ] || '
                f'{{ echo "no PyTV repository at {self.repo}" >&2; exit 97; }}; '
                f'P=.venv/bin/python; [ -x "$P" ] || P=python3; {cmd}')
        return subprocess.run(self.ssh + [self.host, full], capture_output=capture, text=True)

    def py(self, args: list[str], capture: bool = True) -> subprocess.CompletedProcess:
        return self.sh('"$P" ' + " ".join(shlex.quote(a) for a in args), capture)

    def info(self) -> dict:
        r = self.py(["-c", INFO])
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise Stop(f"can't run PyTV on {self.host} (repo {self.repo}): "
                       f"{(r.stderr or r.stdout).strip()[-300:]}") from None


def local_info() -> dict:
    import chrony_status
    movies = config.MOVIES_PATH if os.path.isabs(config.MOVIES_PATH) else os.path.join(ROOT, config.MOVIES_PATH)
    return {"ref": config.REFERENCE_START_TIME, "tz": config.REFERENCE_TZ,
            "movies": movies, "quality": getattr(config, "LOCAL_QUALITY", "source"),
            "synced": bool(chrony_status.tracking().get("synced"))}


def media(a) -> tuple:
    """The preset's (export --videos, import --quality, hint, static),
    --quality and --no-media applied."""
    if a.no_media:
        return ("none", None, None, False)
    if a.preset == "local" and a.quality != "all":
        return (f"plays:{a.quality}", a.quality, a.quality, True)
    return PRESETS[a.preset]


def export_args(a, videos: str, static: bool) -> list[str]:
    return ["--videos", videos] + (["--static"] if static else []) + (["--list"] if a.list else [])


def ready(a, bad: list, target: dict, where: str) -> None:
    """The last word: plays in step as soon as it is done, or what isn't so."""
    if not a.apply:
        return
    why = ([f"{len(bad)} channel(s) not on the same timeline (above)"] if bad else [])
    if not target.get("synced"):
        why.append(f"the clock {where} isn't synced (chrony): the same timeline, but not the same moment")
    print("\nready: plays in step" if not why else "\nnot ready: " + "; ".join(why))


class Shared:
    """One ssh login for the whole run (OpenSSH connection sharing): the
    password, if any, is typed once at ssh's own prompt; the connection
    is closed and its socket folder removed at the end."""

    def __init__(self, ssh: str, host: str, on: bool):
        self.host, self.dir, self.ssh = host, None, ssh
        if not on:
            return
        base = "/tmp" if os.path.isdir("/tmp") else None    # a short socket path
        self.dir = tempfile.mkdtemp(prefix="pytv-ssh-", dir=base)
        # (ssh keeps an option's first value: ControlMaster is given once per call)
        self.base = f"{ssh} -o ControlPersist=yes -o ControlPath={shlex.quote(os.path.join(self.dir, '%C'))}"
        self.ssh = self.base + " -o ControlMaster=auto"

    def open(self) -> None:
        if not self.dir:
            return
        # the login, here: ssh's prompt on this terminal, then it waits in the background
        r = subprocess.run(shlex.split(self.base) + ["-o", "ControlMaster=yes", "-N", "-f", self.host])
        if r.returncode != 0:
            raise Stop(f"can't log in to {self.host} (ssh exit {r.returncode})")

    def close(self) -> None:
        if not self.dir:
            return
        subprocess.run(shlex.split(self.ssh) + ["-O", "exit", self.host], capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)


def same_reference(here: dict, there: dict, host: str) -> None:
    if here["tz"] != there["tz"] or abs(float(here["ref"]) - float(there["ref"])) > 1e-6:
        raise Stop(f"the reference differs – here {here['ref']} ({here['tz']}), on {host} "
                   f"{there['ref']} ({there['tz']}): their schedules can never match.  Make "
                   "REFERENCE_START_TIME / REFERENCE_TZ the same in both config.py first.")


def rsync(src: str, dst: str, ssh: str, dry: bool, only: list[str] | None = None) -> str:
    """rsync -a --partial *src*/ to *dst*/; *only*: these files alone.
    Returns its summary (dry: what would come over)."""
    # --delete: the staging folder mirrors this export (not an older run's files)
    cmd = ["rsync", "-a", "--partial", "--delete", "-e", ssh]
    if only:
        cmd += ["--include=" + n for n in only] + ["--exclude=*"]
    cmd += ["--dry-run", "--stats"] if dry else ["--info=progress2", "--stats"]
    r = subprocess.run(cmd + [src.rstrip("/") + "/", dst.rstrip("/") + "/"],
                       capture_output=dry, text=True)
    if r.returncode != 0:
        raise Stop(f"rsync failed (exit {r.returncode}): {(r.stderr or '').strip()[-300:]}")
    keep = ("Number of regular files transferred", "Total transferred file size", "Total file size")
    return "\n".join(ln for ln in (r.stdout or "").splitlines() if ln.startswith(keep))


def pull(a, remote: Remote, here: dict, there: dict) -> int:
    videos, quality, hint, static = media(a)
    movies = os.path.abspath(a.movies or here["movies"])
    r_movies = a.remote_movies or there["movies"]
    r_stage = os.path.join(r_movies, STAGE, "export")
    l_stage = os.path.join(movies, STAGE, "from-" + a.host.split("@")[-1])
    print(f"from {a.host}:{r_movies}  →  {movies}   preset {a.preset}"
          + ("" if a.apply else "   (a look: nothing changes here)"))

    r = remote.py(["utilities/channels_sync.py", "export", r_stage, *export_args(a, videos, static), "--movies", r_movies]
                  + sum((["--channels", c] for c in a.channels or []), []), capture=True)
    if r.returncode != 0:
        raise Stop(f"export on {a.host} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    print("\n".join("  " + ln for ln in r.stdout.strip().splitlines()))
    os.makedirs(l_stage, exist_ok=True)
    src = f"{a.host}:{r_stage}"
    if not a.apply:
        print("would come over:\n" + "\n".join("  " + ln for ln in rsync(src, l_stage, a.ssh, True).splitlines()))
        rsync(src, l_stage, a.ssh, False, only=[cb.BUNDLE_ZIP, cb.COPIES_JSON])
    else:
        print(rsync(src, l_stage, a.ssh, False))
    plan = cb.import_folder(movies, l_stage, a.library, apply=a.apply, site=not a.no_site,
                            originals_to=a.originals_to, quality=quality)
    print(cb.report(plan))
    if not a.apply and videos != "none":
        print("(the videos come over with --apply: until then they count as missing)")
    if hint and here["quality"] != hint:
        print(f"⚠ this machine plays LOCAL_QUALITY {here['quality']!r}; for this preset set "
              f"LOCAL_QUALITY = \"{hint}\" in its config.py (or PYTV_LOCAL_QUALITY={hint}) – not changed here")
    if a.clean:
        shutil.rmtree(os.path.join(movies, STAGE), ignore_errors=True)
        remote.sh("rm -rf " + shlex.quote(os.path.join(r_movies, STAGE)))
    if not a.apply:
        print("\n(a look – nothing changed here; --apply to clone)")
        return 0
    bad = [c for c in plan["channels"] if not c.get("same")]
    ready(a, bad, here, "here")
    return 1 if bad else 0


def push(a, remote: Remote, here: dict, there: dict) -> int:
    videos, quality, hint, static = media(a)
    movies = os.path.abspath(a.movies or here["movies"])
    r_movies = a.remote_movies or there["movies"]
    l_stage = os.path.join(movies, STAGE, "export")
    r_stage = os.path.join(r_movies, STAGE, "from-" + socket.gethostname())
    print(f"from {movies}  →  {a.host}:{r_movies}   preset {a.preset}"
          + ("" if a.apply else "   (a look: nothing changes there)"))
    chans = cb.pick_channels(movies, ",".join(a.channels)) if a.channels else None
    s = cb.export_folder(movies, l_stage, chans, videos, static=static)
    print(f"  exported {len(s['channels'])} channel(s), {s['videos']} video(s)")
    for kind, (n, b) in sorted(s["kinds"].items(), key=lambda x: -x[1][1]):
        print(f"  {kind:<16} {n:>6} file(s)  {b / 1e9:8.2f} GB")
    if s["kinds"]:
        print(f"  {'in all':<16} {sum(n for n, _ in s['kinds'].values()):>6} file(s)  "
              f"{sum(b for _, b in s['kinds'].values()) / 1e9:8.2f} GB")
    for rel, b in s["files"] if a.list else ():
        print(f"    {b / 1e6:9.1f} MB  {rel}")
    for k in s["missing"]:
        print(f"  ⚠ missing here (no original, no copy): {k}")
    remote.sh("mkdir -p " + shlex.quote(r_stage))
    dst = f"{a.host}:{r_stage}"
    if not a.apply:
        print("would go over:\n" + "\n".join("  " + ln for ln in rsync(l_stage, dst, a.ssh, True).splitlines()))
        rsync(l_stage, dst, a.ssh, False, only=[cb.BUNDLE_ZIP, cb.COPIES_JSON])
    else:
        print(rsync(l_stage, dst, a.ssh, False))
    args = ["utilities/channels_sync.py", "import", r_stage, "--movies", r_movies]
    args += ["--quality", quality] if quality else []
    args += sum((["--library", x] for x in a.library), [])
    args += ["--originals-to", a.originals_to] if a.originals_to else []
    args += ["--no-site"] if a.no_site else []
    args += ["--apply"] if a.apply else []
    r = remote.py(args, capture=False)
    if not a.apply and videos != "none":
        print("(the videos go over with --apply: until then they count as missing)")
    if hint and there["quality"] != hint:
        print(f"⚠ {a.host} plays LOCAL_QUALITY {there['quality']!r}; for this preset set "
              f"LOCAL_QUALITY = \"{hint}\" in its config.py – not changed there")
    if a.clean:
        shutil.rmtree(os.path.join(movies, STAGE), ignore_errors=True)
        remote.sh("rm -rf " + shlex.quote(os.path.join(r_movies, STAGE)))
    if r.returncode in (0, 1):
        ready(a, ["?"] * r.returncode, there, f"on {a.host}")
    return r.returncode if r.returncode in (0, 1) else 2


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["pull", "push"])
    ap.add_argument("host", help="user@machine (as ssh takes it)")
    ap.add_argument("--preset", choices=sorted(PRESETS), default="web")
    ap.add_argument("--apply", action="store_true", help="clone for real (else: a look)")
    ap.add_argument("--channels", action="append", help="only these channels (1,2,hidden/EMC; repeatable)")
    ap.add_argument("--library", action="append", default=[],
                    help="a folder of videos on the receiving machine (repeatable)")
    ap.add_argument("--no-site", action="store_true", help="keep the receiving machine's site settings")
    ap.add_argument("--no-media", action="store_true", help="the channels and settings alone, no videos")
    ap.add_argument("--quality", default="all",
                    help="local: all (the default), or a height – only what a player set to it plays")
    ap.add_argument("--originals-to", help="where originals go on the receiving machine (<movies>/library)")
    ap.add_argument("--list", action="store_true", help="list every file the export brings")
    ap.add_argument("--no-share", action="store_true", help="a fresh ssh login for each step")
    ap.add_argument("--movies", help="this machine's movies folder (default: config.py's)")
    ap.add_argument("--remote-movies", help="the other machine's movies folder (default: its config.py's)")
    ap.add_argument("--remote-repo", default=default_remote_repo(),
                    help="the PyTV repository there (default: %(default)s)")
    ap.add_argument("--ssh", default="ssh", help="how to reach it (default: ssh)")
    ap.add_argument("--clean", action="store_true", help="remove the .pytv-clone folders afterwards")
    a = ap.parse_args()
    a.quality = str(a.quality).lower().rstrip("p")
    if a.quality != "all" and not (a.quality.isdigit() and 100 <= int(a.quality) <= 4320):
        ap.error("--quality: all, or a height (1080, 720, 480, 360, 180)")
    if a.quality != "all" and a.preset != "local":
        ap.error("--quality goes with --preset local")
    if not shutil.which("rsync"):
        print("⚠ rsync not found (apt install rsync)", file=sys.stderr)
        return 2
    share = Shared(a.ssh, a.host, not a.no_share)
    a.ssh = share.ssh                                   # rsync -e too
    remote = Remote(a.host, a.ssh, a.remote_repo)
    try:
        share.open()
        here, there = local_info(), remote.info()
        same_reference(here, there, a.host)
        return (pull if a.what == "pull" else push)(a, remote, here, there)
    except (Stop, ValueError, OSError) as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 2
    finally:
        share.close()


if __name__ == "__main__":
    sys.exit(main())
