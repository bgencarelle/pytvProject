#!/usr/bin/env python3
"""
pytv_clone.py – copy one PyTV machine's channels to another over SSH: the
channels, the site's settings, fonts and sounds, and by preset the videos –
so both play the same channel at the same moment.

    python3 utilities/pytv_clone.py pull user@server                           # a web server: a look
    python3 utilities/pytv_clone.py pull user@server --apply                   # … for real
    python3 utilities/pytv_clone.py pull user@server --preset local --quality 480 --apply   # on a Pi
    python3 utilities/pytv_clone.py push pi@kiosk.local --preset local --apply # from the server: all

pull runs on the machine that receives, push on the one that sends.

Where PyTV is, on both machines, is found: the other machine's repository
(--remote-repo if it is one, else where its pytv-web / pytv-setup services
run, ~/pytvProject, or a search of its home), and on each machine the
movies folder its services play (their --movies), else config.py's.
Before the clone it checks the receiving machine is set up – its Python
(.venv, bootstrap.sh), rsync, the clock (chrony), the web player's service
(web preset) or GStreamer (local) – and that both run the same PyTV code,
and says what to fix.  --check: only that (exit 0 ready, 3 no PyTV there,
4 not set up, 5 no web player service).  --install: sets the receiving
machine up first – a push to a machine without PyTV copies this
repository there (git, at this commit; its origin as here) and runs its
bootstrap.sh (sudo asks for its password there).  On the receiving
machine, with or without --install: --server runs setup_server.sh (the web
player as a service, nginx; --domain NAME, else by its address);
--autostart runs setup_autostart.sh (the local player starts with the
desktop, and again if it stops; at the local preset's --quality; --login:
the desktop logs in by itself, a Raspberry Pi).

ssh logs in once – a key, or the password typed at its own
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
  everything … all of it: every original, every copy, the static video,
           captions – an exact copy, for a web server, a kiosk or a backup
           (as local --quality all, without needing either set up there)
--originals (web, local up to a size): every original too, besides the
copies – that machine can then serve the originals, make its own copies,
or keep them as a backup.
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
goes over (rsync --partial: an interrupted run resumes; a file already in
place there, the same size and time, isn't sent again) and is imported:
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
import re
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

# PyTV on the other machine: --remote-repo, the services' folder, the usual
# places, a search of the home – the first that is a PyTV repository
FIND_REPO = r"""
cand() { case "$1" in "~/"*) printf '%s\n' "$HOME/${1#\~/}" ;; "") ;; *) printf '%s\n' "$1" ;; esac; }
{ cand "$1"
  systemctl cat pytv-web pytv-setup 2>/dev/null | sed -n 's/^WorkingDirectory=//p'
  for d in "$HOME/pytvProject" "$HOME/PyTV" "$HOME/pytv"; do echo "$d"; done
  find "$HOME" -maxdepth 4 -path '*/utilities/pytv_clone.py' 2>/dev/null | sed 's|/utilities/pytv_clone.py$||'
} | while IFS= read -r d; do [ -f "$d/utilities/channels_sync.py" ] && { echo "$d"; break; }; done
"""
NEW_INFO = ("import sys, json; sys.path.insert(0, 'utilities'); import pytv_clone; "
            "print(json.dumps(pytv_clone.machine_info()))")


class NoPyTV(Exception):
    pass

STAGE = ".pytv-clone"
PRESETS = {
    #           export --videos, import --quality, a LOCAL_QUALITY hint, the static video
    "web":    ("web", None, None, False),
    "local":  ("all", None, None, True),           # --quality 480: ("plays:480", "480", "480", True)
    "full":   ("source", "source", "source", False),
    # all of it, for any use (web server, kiosk, backup): every original and
    # every copy, the static video, captions – as local --quality all, but
    # neither a web server nor GStreamer expected there
    "everything": ("all", None, None, True),
}
# on the receiving machine: where earlier clones put the originals – the next
# puts them there too and counts them all as there already (nothing sent twice)
STATE = ".pytv-clone.json"
MAX_BASES = 20                      # rsync's limit of --compare-dest folders
INFO = ("import json, os, config, chrony_status; print(json.dumps({'ref': config.REFERENCE_START_TIME, "
        "'tz': config.REFERENCE_TZ, 'movies': os.path.abspath(config.MOVIES_PATH), "
        "'quality': getattr(config, 'LOCAL_QUALITY', 'source'), 'home': os.path.expanduser('~'), "
        "'synced': bool(chrony_status.tracking().get('synced'))}))")


class Stop(Exception):
    pass


def default_remote_repo() -> str:
    """Where PyTV would be there: as here under the home (~/pytvProject)."""
    home = os.path.expanduser("~")
    return "~/" + (os.path.relpath(ROOT, home) if ROOT.startswith(home + os.sep) else os.path.basename(ROOT))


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

    def raw(self, cmd: str, tty: bool = False, capture: bool = True, stdin=None) -> subprocess.CompletedProcess:
        """*cmd* there, anywhere (tty: a terminal, for sudo's prompt)."""
        return subprocess.run(self.ssh + (["-t"] if tty else []) + [self.host, cmd], text=stdin is None,
                              capture_output=capture, stdin=stdin)

    def can(self) -> set:
        """What its channels_sync.py takes of the newer options (an older PyTV there)."""
        if not hasattr(self, "_can"):
            r = self.sh('for o in links move; do grep -q -- "\"--$o\"" utilities/channels_sync.py && echo $o; done')
            self._can = set((r.stdout or "").split())
        return self._can

    def find_repo(self) -> str | None:
        """Where PyTV is there (see FIND_REPO), or None."""
        r = self.raw("sh -c " + shlex.quote(FIND_REPO) + " sh " + shlex.quote(self.repo or ""))
        found = (r.stdout or "").strip().splitlines()
        return found[0] if r.returncode == 0 and found else None

    def info(self) -> dict:
        r = self.py(["-c", NEW_INFO])
        if r.returncode != 0 and r.returncode != 97:           # an older PyTV there
            r = self.py(["-c", INFO])
        try:
            info = json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise Stop(f"can't run PyTV on {self.host} (repo {self.repo}): "
                       f"{(r.stderr or r.stdout).strip()[-300:]}") from None
        # what is set up, asked of the shell (an older PyTV doesn't say)
        got = self.sh('[ -x .venv/bin/python ] && echo venv; command -v rsync >/dev/null && echo rsync; '
                      '{ [ -f ~/.config/autostart/pytv.desktop ] || [ -f ~/Library/LaunchAgents/fun.pytv.autostart.plist ]; }'
                      ' && echo autostart; '
                      'echo "repo=$(pwd -P)"; echo "commit=$(git rev-parse HEAD 2>/dev/null)"')
        lines = (got.stdout or "").splitlines()
        kv = dict(ln.split("=", 1) for ln in lines if "=" in ln)
        info.update(venv="venv" in lines, rsync="rsync" in lines, autostart="autostart" in lines)
        info.setdefault("repo", kv.get("repo") or self.repo)
        if not info.get("commit") and kv.get("commit"):
            info["commit"] = kv["commit"]
        return info


def services(repo: str = ROOT) -> dict:
    """PyTV's systemd services here: {unit: {"state", "dir", "movies"}} –
    the folder each runs in and the --movies it plays."""
    out = {}
    if not shutil.which("systemctl"):
        return out
    for unit in ("pytv-web", "pytv-setup"):
        try:
            cat = subprocess.run(["systemctl", "cat", unit], capture_output=True, text=True, timeout=10)
            if cat.returncode != 0:
                continue
            st = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        ent = {"state": st.stdout.strip() or "unknown", "dir": None, "movies": None}
        for ln in cat.stdout.splitlines():
            if ln.startswith("WorkingDirectory="):
                ent["dir"] = ln.split("=", 1)[1].strip()
            elif ln.startswith("ExecStart=") and "--movies" in ln:
                try:
                    parts = shlex.split(ln.split("=", 1)[1])
                    ent["movies"] = parts[parts.index("--movies") + 1]
                except (ValueError, IndexError):
                    pass
        out[unit] = ent
    return out


def machine_info(repo: str = ROOT) -> dict:
    """What the clone needs to know of this machine: its reference, where
    its movies are (as its services play them, else config.py's), its
    PyTV code and what is set up."""
    import chrony_status
    repo = os.path.realpath(repo)
    svc = services(repo)
    movies, frm = None, "config.py"
    for unit, ent in svc.items():                       # this repository's services
        if ent["movies"] and ent["dir"] and os.path.realpath(ent["dir"]) == repo:
            movies, frm = ent["movies"], f"the {unit} service"
            break
    if not movies:
        movies = config.MOVIES_PATH if os.path.isabs(config.MOVIES_PATH) else os.path.join(repo, config.MOVIES_PATH)

    def git(*args):
        try:
            r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=10)
            return r.stdout.strip() if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None
    # GStreamer as the local player loads it: in the repository's .venv
    # (not whichever python runs this – conda's, the system's: without it a
    # bootstrap.sh that worked was asked for again and again)
    venv_py = os.path.join(repo, ".venv", "bin", "python")
    try:
        r = subprocess.run([venv_py if os.path.isfile(venv_py) else sys.executable, "-c",
                            "import gi; gi.require_version('Gst', '1.0'); from gi.repository import Gst"],
                           capture_output=True, timeout=60)
        gst = r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        gst = False
    track = chrony_status.tracking()
    return {"ref": config.REFERENCE_START_TIME, "tz": config.REFERENCE_TZ, "repo": repo,
            "movies": os.path.abspath(movies), "movies_from": frm,
            "quality": getattr(config, "LOCAL_QUALITY", "source"), "home": os.path.expanduser("~"),
            "synced": bool(track.get("synced")), "chrony": bool(track.get("available")),
            "commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
            "venv": os.path.isfile(os.path.join(repo, ".venv", "bin", "python")), "gst": gst,
            "rsync": bool(shutil.which("rsync")), "git": bool(shutil.which("git")),
            "web_service": (svc.get("pytv-web") or {}).get("state"), "setup": True,
            "autostart": any(os.path.isfile(os.path.expanduser(f)) for f in
                             ("~/.config/autostart/pytv.desktop", "~/Library/LaunchAgents/fun.pytv.autostart.plist"))}


def local_info() -> dict:
    return machine_info(ROOT)


def checklist(here: dict, there: dict, a, host: str) -> int:
    """Both machines as the clone finds them, the receiving one checked for
    the preset; returns 0 (ready to clone), 4 (not set up) or 5 (no web
    player service – web preset)."""
    recv = here if a.what == "pull" else there
    names = ("here", host) if a.what == "pull" else (host, "here")
    print("the two machines:")
    for name, m, role in ((("here", here, "receives" if a.what == "pull" else "sends")),
                          ((host, there, "sends" if a.what == "pull" else "receives"))):
        if not m.get("setup", True):
            print(f"  {name:<20} PyTV at {m.get('repo')} – not set up (no working .venv)")
            continue
        commit = (m.get("commit") or "?")[:8] + (" + local changes" if m.get("dirty") else "")
        print(f"  {name:<20} {role}: PyTV at {m.get('repo', '?')} ({commit})")
        print(f"  {'':<20} movies {m['movies']} (from {m.get('movies_from', 'config.py')})")
    code, fix = 0, []
    if not recv.get("setup", True) or not recv.get("venv", True):
        code = 4
        fix.append(f"{names[0]}: no .venv – run bootstrap.sh there (--install does)")
    elif a.preset == "local" and not a.no_media and recv.get("gst") is False:
        code = 4
        fix.append(f"{names[0]}: the local player can't load GStreamer – run bootstrap.sh there (--install does)")
    for name, m in ((names[0], recv), (names[1], there if recv is here else here)):
        if m.get("rsync") is False:
            fix.append(f"{name}: rsync is missing – sudo apt install rsync")
            code = code or 4
    if recv.get("setup", True) and not recv.get("synced", True):
        fix.append(f"{names[0]}: the clock isn't synced (chrony) – the same timeline, not the same moment"
                   + ("" if recv.get("chrony", True) else " – sudo apt install chrony"))
    if a.preset == "web" and not a.no_media and recv.get("setup", True) and recv.get("web_service") != "active":
        fix.append(f"{names[0]}: no web player service (pytv-web) – setup_server.sh "
                   f"--movies {recv['movies']} (--server does)")
        code = code or 5
    notes = []
    if a.preset == "everything" and recv.get("setup", True):
        if recv.get("web_service") != "active":
            notes.append(f"{names[0]}: no web player service yet – --server sets it up (for a web server)")
        if recv.get("gst") is False:
            notes.append(f"{names[0]}: the local player can't load GStreamer – bootstrap.sh (for a kiosk)")
    if a.preset == "local" and not a.no_media and recv.get("setup", True) and recv.get("autostart") is False:
        notes.append(f"{names[0]}: the local player isn't started by itself – setup_autostart.sh "
                     "(--autostart does)")
    if (here.get("commit") and there.get("commit") and here["commit"] != there["commit"]):
        fix.append(f"the two run different PyTV code ({here['commit'][:8]} here, {there['commit'][:8]} "
                   f"on {host}): bring them to the same (git pull, bootstrap.sh) – a newer scheduler can "
                   "play another timeline")
    for f in fix:
        print(f"  ⚠ {f}")
    for n in notes:
        print(f"  · {n}")
    if not fix:
        print("  ✓ set up, the same PyTV code")
    return code


def install(a, remote: Remote, found: str | None) -> str:
    """Set the receiving machine up: with --install PyTV copied there if
    it hasn't it (push) and its bootstrap.sh if no .venv; setup_server.sh
    with --server, setup_autostart.sh with --autostart.  Returns the
    repository there (push) or here (pull)."""
    if a.what == "pull":
        run = lambda cmd, tty=False: subprocess.run(["bash", "-c", cmd], cwd=ROOT)  # noqa: E731
        repo = ROOT
    else:
        run = lambda cmd, tty=False: remote.raw(cmd, tty=tty, capture=False)  # noqa: E731
        repo = found
        if not repo:
            if not a.install:
                raise NoPyTV(f"PyTV isn't on {a.host} – --install copies it there first")
            repo = a.remote_repo or default_remote_repo()
            copy_repo(remote, repo)
    q = ('"$HOME"/' + shlex.quote(repo[2:])) if repo.startswith("~/") else shlex.quote(repo)
    has_venv = (os.path.isfile(os.path.join(ROOT, ".venv", "bin", "python")) if a.what == "pull"
                else remote.raw(f"[ -x {q}/.venv/bin/python ]").returncode == 0)
    if a.install and (not has_venv or a.bootstrap):
        if a.no_bootstrap:
            print("(--no-bootstrap: bootstrap.sh not run)")
        else:
            print(f"\n── bootstrap.sh on {'this machine' if a.what == 'pull' else a.host} (sudo may ask its password) ──",
                  flush=True)
            r = run(f"cd {q} && bash bootstrap.sh --no-pull", tty=True)   # this commit, as here
            if r.returncode != 0:
                raise Stop(f"bootstrap.sh failed (exit {r.returncode}) – see above")
    if a.server:
        movies = a.remote_movies if a.what == "push" and a.remote_movies else None
        args = ["--movies", movies] if movies else []
        args.append("--setup-always")     # the setup page too, as on the machine it comes from
        args += sum((["--domain", d] for d in a.domain), [])
        if a.domain:
            args.append("--certbot")      # its certificate too (its DNS must point there)
        print(f"\n── setup_server.sh on {'this machine' if a.what == 'pull' else a.host} (sudo asks its password) ──",
              flush=True)
        r = run(f"cd {q} && bash setup_server.sh " + " ".join(shlex.quote(x) for x in args), tty=True)
        if r.returncode != 0:
            raise Stop(f"setup_server.sh failed (exit {r.returncode}) – see above")
    if a.autostart:
        args = (["--quality", a.quality] if a.preset == "local" and a.quality != "all" else []) + \
               (["--login"] if a.login else [])
        there_ = "this machine" if a.what == "pull" else a.host
        has = (os.path.isfile(os.path.join(ROOT, "setup_autostart.sh")) if a.what == "pull"
               else remote.raw(f"[ -f {q}/setup_autostart.sh ]").returncode == 0)
        if not has:
            raise Stop(f"PyTV on {there_} is older – it has no setup_autostart.sh: update it first "
                       "(git pull there, or --install --bootstrap)")
        print(f"\n── setup_autostart.sh on {there_} ──", flush=True)
        r = run(f"cd {q} && bash setup_autostart.sh " + " ".join(shlex.quote(x) for x in args), tty=a.login)
        if r.returncode != 0:
            raise Stop(f"setup_autostart.sh failed (exit {r.returncode}) – see above")
    return repo


def copy_repo(remote: Remote, dest: str) -> None:
    """This repository to *dest* there: a git bundle at this commit, cloned
    there, its origin set as here (so bootstrap.sh's git pull works)."""
    def git(*args):
        return subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True)
    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "main"
    url = git("remote", "get-url", "origin").stdout.strip()
    if git("status", "--porcelain", "--untracked-files=no").stdout.strip():
        print("⚠ this repository has uncommitted changes – only what is committed goes over")
    if remote.raw("command -v git").returncode != 0:
        print(f"git isn't on {remote.host}: installing it (sudo asks its password there)", flush=True)
        r = remote.raw("command -v apt-get >/dev/null && sudo apt-get install -y git", tty=True, capture=False)
        if r.returncode != 0:
            raise Stop(f"no git on {remote.host} – install it (sudo apt install git), then again")
    q = ('"$HOME"/' + shlex.quote(dest[2:])) if dest.startswith("~/") else shlex.quote(dest)
    if remote.raw(f"[ -e {q} ] && [ -n \"$(ls -A {q} 2>/dev/null)\" ]").returncode == 0:
        raise Stop(f"{dest} on {remote.host} isn't empty and isn't PyTV – --remote-repo DIR for another folder")
    with tempfile.TemporaryDirectory() as td:
        bundle = os.path.join(td, "pytv.bundle")
        r = git("bundle", "create", bundle, "HEAD", branch)
        if r.returncode != 0:
            raise Stop(f"git bundle failed: {r.stderr.strip()[-300:]}")
        print(f"copying PyTV ({branch} at {git('rev-parse', '--short', 'HEAD').stdout.strip()}) to "
              f"{remote.host}:{dest} …", flush=True)
        with open(bundle, "rb") as f:
            r = remote.raw("cat > ~/.pytv-install.bundle", stdin=f)
        if r.returncode != 0:
            raise Stop(f"couldn't send it to {remote.host}")
    cmd = (f"git clone -q -b {shlex.quote(branch)} ~/.pytv-install.bundle {q}; rc=$?; "
           f"rm -f ~/.pytv-install.bundle; [ $rc -eq 0 ] || exit $rc; cd {q}"
           + (f" && git remote set-url origin {shlex.quote(url)}" if url else ""))
    r = remote.raw(cmd)
    if r.returncode != 0:
        raise Stop(f"git clone on {remote.host} failed: {(r.stderr or r.stdout).strip()[-300:]}")
    print(f"  ✓ PyTV at {remote.host}:{dest}")


def media(a) -> tuple:
    """The preset's (export --videos, import --quality, hint, static),
    --quality and --no-media applied."""
    if a.no_media:
        return ("none", None, None, False)
    if a.preset == "local" and a.quality != "all":
        if a.originals:                    # the import takes all the export has (its originals too)
            return (f"plays:{a.quality}+source", None, a.quality, True)
        return (f"plays:{a.quality}", a.quality, a.quality, True)
    if a.preset == "web" and a.originals:
        return ("web+source", None, None, False)
    return PRESETS[a.preset]


def export_args(a, videos: str, static: bool, links: bool = True) -> list[str]:
    # --links: a video on another disk is staged as a symlink (rsync -L sends it), never copied
    return (["--videos", videos] + (["--links"] if links else []) + (["--static"] if static else [])
            + (["--list"] if a.list else []))


# each path's disk and free KB (the nearest folder that exists): "dev kb"
FREE = r"""for p in "$@"; do
  case "$p" in "~/"*) p="$HOME/${p#\~/}" ;; esac
  d="$p"; while [ ! -e "$d" ]; do d=$(dirname "$d"); done
  df -Pk "$d" | awk 'NR==2 {print $1, $4}'
done"""
MARGIN = 512 * 1024 * 1024          # left free besides what comes


def to_come(stats: str) -> int:
    """Bytes rsync's dry run says it would send."""
    for ln in stats.splitlines():
        if ln.startswith("Total transferred file size"):
            return int(re.sub(r"\D", "", ln.split(":", 1)[1].split("bytes")[0]) or 0)
    return 0


def room(need: int, places: list[str], run, where: str, apply: bool) -> None:
    """Enough free space for *need* bytes on every disk of *places* (the
    staging folder, movies/.web, the originals' folder) on the receiving
    machine – else stop before anything is sent."""
    out = run("sh -c " + shlex.quote(FREE) + " sh " + " ".join(shlex.quote(p) for p in places))
    seen = {}
    for place, ln in zip(places, (out or "").splitlines()):
        try:
            dev, kb = ln.split()
            seen.setdefault(dev, (place, int(kb) * 1024))
        except ValueError:
            continue
    if not seen or not need:
        return
    short = [(pl, free) for pl, free in seen.values() if free < need + MARGIN]
    gb = lambda b: f"{b / 1e9:.1f} GB"  # noqa: E731
    for pl, free in seen.values():
        print(f"  space {where}: {gb(need)} to come, {pl}: {gb(free)} free" +
              ("  ⚠ not enough" if (pl, free) in short else "  ✓"))
    if short:
        pl, free = short[0]
        msg = (f"not enough space {where}: {pl} has {gb(free)} free, the clone needs {gb(need)} "
               f"(+{gb(MARGIN)}) – free some, or --originals-to a bigger disk")
        if apply:
            raise Stop(msg)
        print(f"  ⚠ {msg}")


def ready(a, bad: list, target: dict, where: str) -> None:
    """The last word: plays in step as soon as it is done, or what isn't so."""
    if not a.apply:
        return
    why = ([f"{len(bad)} channel(s) not on the same timeline, or with videos missing (above)"] if bad else [])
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


def bases_script(movies: str, originals_to: str | None, earlier: list[str]) -> tuple[list[str], str]:
    """basis_script for every folder originals went to (this run's first,
    then earlier clones'): (the basis folders, one script making them all)."""
    dirs = [originals_to or os.path.join(movies, "library")]
    dirs += [d for d in earlier if d not in dirs]
    out, scripts = [], []
    for i, d in enumerate(dirs[:MAX_BASES]):
        b, make = basis_script(movies, d, sub="basis" if i == 0 else f"basis{i}")
        out.append(b)
        scripts.append(make)
    return out, " ; ".join(f"( {m} )" for m in scripts)


def load_state(text: str | None) -> dict:
    try:
        st = json.loads(text or "{}")
        return st if isinstance(st, dict) else {}
    except ValueError:
        return {}


def state_after(st: dict, originals_to: str, exists=os.path.isdir) -> str:
    """The receiving machine's record with this clone's originals folder
    first – folders an original really went to (*exists*)."""
    dirs = [originals_to] + [d for d in st.get("originals", []) if d != originals_to]
    return json.dumps({"originals": [d for d in dirs if exists(d)][:MAX_BASES]}, indent=1)


def basis_script(movies: str, originals_to: str | None, sub: str = "basis") -> tuple[str, str]:
    """(the basis folder, a shell script making it) on the receiving
    machine: the staging folder's layout, pointing at where an import puts
    each file – copies/ → movies/.web, originals/ → the library, static/ →
    movies.  rsync --compare-dest skips what is there already, so a clone
    again sends only what changed (the staging folder is emptied by the
    import, or removed)."""
    b = os.path.join(movies, STAGE, sub)
    q = shlex.quote
    lib = originals_to or os.path.join(movies, "library")
    return b, (f"rm -rf {q(b)} && mkdir -p {q(b)} && cd {q(b)} && "
               f"{{ [ -d {q(os.path.join(movies, cb.WEB_DIR))} ] && ln -s {q(os.path.join(movies, cb.WEB_DIR))} "
               f"{q(cb.COPIES_DIR)}; [ -d {q(lib)} ] && ln -s {q(lib)} {q(cb.ORIGINALS_DIR)}; "
               f"ln -s {q(movies)} {q(cb.STATIC_DIR)}; true; }}")


def rsync(src: str, dst: str, ssh: str, dry: bool, only: list[str] | None = None,
          basis: list[str] | str | None = None) -> str:
    """rsync -a --partial *src*/ to *dst*/; *only*: these files alone;
    *basis*: files the same there (size and time) are not sent.
    Returns its summary (dry: what would come over)."""
    # --delete: the staging folder mirrors this export (not an older run's files)
    # --copy-links: a staged symlink (a file on another disk) is sent as the file
    cmd = ["rsync", "-a", "--copy-links", "--partial", "--delete", "-e", ssh]
    for b in ([basis] if isinstance(basis, str) else basis or []):
        cmd.append("--compare-dest=" + b)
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

    if "links" not in remote.can():
        print(f"⚠ {a.host} runs an older PyTV: a video on another disk there is copied to stage it "
              "(update it: git pull)")
    r = remote.py(["utilities/channels_sync.py", "export", r_stage,
                   *export_args(a, videos, static, "links" in remote.can()), "--movies", r_movies]
                  + sum((["--channels", c] for c in a.channels or []), []), capture=True)
    if r.returncode != 0:
        raise Stop(f"export on {a.host} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    print("\n".join("  " + ln for ln in r.stdout.strip().splitlines()))
    os.makedirs(l_stage, exist_ok=True)
    src = f"{a.host}:{r_stage}"
    st_fp = os.path.join(movies, STATE)
    st = load_state(open(st_fp, encoding="utf-8").read() if os.path.isfile(st_fp) else None)
    if not a.originals_to and st.get("originals"):
        a.originals_to = st["originals"][0]
        print(f"  originals to {a.originals_to} (where the last clone put them)")
    basis, make = bases_script(movies, a.originals_to, st.get("originals", []))
    subprocess.run(["bash", "-c", make], check=False)
    a.library = a.library + [d for d in st.get("originals", []) if d != a.originals_to and d not in a.library]
    stats = rsync(src, l_stage, a.ssh, True, basis=basis)
    if not a.apply:
        print("would come over:\n" + "\n".join("  " + ln for ln in stats.splitlines()))
    room(to_come(stats), [l_stage, os.path.join(movies, cb.WEB_DIR), a.originals_to or os.path.join(movies, "library")],
         lambda c: subprocess.run(["bash", "-c", c], capture_output=True, text=True).stdout, "here", a.apply)
    if not a.apply:
        rsync(src, l_stage, a.ssh, False, only=[cb.BUNDLE_ZIP, cb.COPIES_JSON])
    else:
        print(rsync(src, l_stage, a.ssh, False, basis=basis))
    plan = cb.import_folder(movies, l_stage, a.library, apply=a.apply, site=not a.no_site,
                            originals_to=a.originals_to, quality=quality, move=True)
    print(cb.report(plan))
    t = plan.get("incoming") or {}
    if not a.apply and (t.get("files") or t.get("skipped")):
        print(f"would put {t['files']} file(s) here ({t['bytes'] / 1e9:.2f} GB), {t['skipped']} already here")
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
    if videos != "none":
        with open(st_fp, "w", encoding="utf-8") as f:
            f.write(state_after(st, a.originals_to or os.path.join(movies, "library")))
    bad = [c for c in plan["channels"] if not c.get("same") or c["missing"]]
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
    s = cb.export_folder(movies, l_stage, chans, videos, static=static, links=True)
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
    st_fp = os.path.join(r_movies, STATE)
    st = load_state(remote.raw("cat " + shlex.quote(st_fp) + " 2>/dev/null").stdout)
    if not a.originals_to and st.get("originals"):
        a.originals_to = st["originals"][0]
        print(f"  originals to {a.originals_to} on {a.host} (where the last clone put them)")
    basis, make = bases_script(r_movies, a.originals_to, st.get("originals", []))
    remote.sh(make)
    # originals an earlier clone put elsewhere: not sent again, found there by the import
    a.library = a.library + [d for d in st.get("originals", []) if d != a.originals_to and d not in a.library]
    stats = rsync(l_stage, dst, a.ssh, True, basis=basis)
    if not a.apply:
        print("would go over:\n" + "\n".join("  " + ln for ln in stats.splitlines()))
    room(to_come(stats), [r_stage, os.path.join(r_movies, cb.WEB_DIR), a.originals_to or os.path.join(r_movies, "library")],
         lambda c: remote.raw(c).stdout, f"on {a.host}", a.apply)
    if not a.apply:
        rsync(l_stage, dst, a.ssh, False, only=[cb.BUNDLE_ZIP, cb.COPIES_JSON])
    else:
        print(rsync(l_stage, dst, a.ssh, False, basis=basis))
    args = ["utilities/channels_sync.py", "import", r_stage, "--movies", r_movies]
    args += ["--move"] if "move" in remote.can() else []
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
    if a.apply and videos != "none" and r.returncode in (0, 1):
        isdir = lambda d: remote.raw("test -d " + shlex.quote(d)).returncode == 0   # noqa: E731
        remote.sh("printf %s " + shlex.quote(state_after(st, a.originals_to or os.path.join(r_movies, "library"), isdir))
                  + " > " + shlex.quote(st_fp))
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
    ap.add_argument("--originals", action="store_true",
                    help="web, local up to a size: every original too (a backup; its own copies)")
    ap.add_argument("--quality", default="all",
                    help="local: all (the default), or a height – only what a player set to it plays")
    ap.add_argument("--originals-to", help="where originals go on the receiving machine (<movies>/library)")
    ap.add_argument("--list", action="store_true", help="list every file the export brings")
    ap.add_argument("--no-share", action="store_true", help="a fresh ssh login for each step")
    ap.add_argument("--check", action="store_true", help="only check both machines (exit 0 ready, 3 no PyTV "
                                                         "there, 4 not set up, 5 no web player service)")
    ap.add_argument("--install", action="store_true", help="set the receiving machine up first: PyTV copied "
                                                           "there if missing, its bootstrap.sh if no .venv")
    ap.add_argument("--bootstrap", action="store_true", help="with --install: run bootstrap.sh even if set up")
    ap.add_argument("--no-bootstrap", action="store_true", help=argparse.SUPPRESS)   # tests
    ap.add_argument("--server", action="store_true",
                    help="the receiving machine: setup_server.sh (the web player as a service)")
    ap.add_argument("--domain", action="append", default=[], help="with --server: its domain (else by its address)")
    ap.add_argument("--autostart", action="store_true",
                    help="the receiving machine: setup_autostart.sh (the local player starts with the desktop)")
    ap.add_argument("--login", action="store_true",
                    help="with --autostart: the desktop logs in by itself at boot (Raspberry Pi; sudo)")
    ap.add_argument("--movies", help="this machine's movies folder (default: config.py's)")
    ap.add_argument("--remote-movies", help="the other machine's movies folder (default: its config.py's)")
    ap.add_argument("--remote-repo", help="the PyTV repository there (default: found)")
    ap.add_argument("--ssh", default="ssh", help="how to reach it (default: ssh)")
    ap.add_argument("--clean", action="store_true", help="remove the .pytv-clone folders afterwards")
    a = ap.parse_args()
    a.quality = str(a.quality).lower().rstrip("p")
    if a.quality != "all" and not (a.quality.isdigit() and 100 <= int(a.quality) <= 4320):
        ap.error("--quality: all, or a height (1080, 720, 480, 360, 180)")
    if a.quality != "all" and a.preset != "local":
        ap.error("--quality goes with --preset local")
    if a.originals and (a.no_media or a.preset in ("full", "everything") or (a.preset == "local" and a.quality == "all")):
        ap.error("--originals: those bring every original already (or no videos: --no-media)")
    if not shutil.which("rsync"):
        print("⚠ rsync not found (apt install rsync)", file=sys.stderr)
        return 2
    share = Shared(a.ssh, a.host, not a.no_share)
    a.ssh = share.ssh                                   # rsync -e too
    if a.bootstrap and not a.install:
        ap.error("--bootstrap goes with --install")
    if (a.domain and not a.server) or (a.login and not a.autostart):
        ap.error("--domain goes with --server, --login with --autostart")
    remote = Remote(a.host, a.ssh, a.remote_repo or default_remote_repo())
    try:
        share.open()
        found = remote.find_repo()
        if found and found != remote.repo:
            print(f"PyTV on {a.host}: {found} (found)")
        if not found and a.what == "pull":
            raise Stop(f"no PyTV on {a.host} (the sending machine) – nothing to clone from there")
        if a.install or a.server or a.autostart:
            got = install(a, remote, found)
            if a.what == "push":
                found = got
        if not found:
            raise NoPyTV(f"PyTV isn't on {a.host} – --install copies it there (git, this commit) and runs "
                         "its bootstrap.sh")
        remote.repo = found
        here = local_info()
        try:
            there = remote.info()
        except Stop:
            if a.what == "pull":
                raise
            there = {"setup": False, "repo": found}          # there, not set up (no .venv)
        if a.movies:                                         # the folders used, as given
            here.update(movies=os.path.abspath(a.movies), movies_from="--movies")
        if a.remote_movies and there.get("setup", True):
            there.update(movies=a.remote_movies, movies_from="--remote-movies")
        code = checklist(here, there, a, a.host)
        if a.check:
            return code
        recv, name = (here, "this machine") if a.what == "pull" else (there, a.host)
        if not recv.get("setup", True) or recv.get("venv") is False:
            raise Stop(f"PyTV on {name} isn't set up (no .venv) – --install runs its bootstrap.sh")
        same_reference(here, there, a.host)
        return (pull if a.what == "pull" else push)(a, remote, here, there)
    except NoPyTV as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 3
    except (Stop, ValueError, OSError) as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 2
    finally:
        share.close()


if __name__ == "__main__":
    sys.exit(main())
