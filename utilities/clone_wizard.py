#!/usr/bin/env python3
"""
clone_wizard.py – utilities/pytv_clone.py, asked step by step.

    python3 utilities/clone_wizard.py

It asks which way (this machine receives or sends), the other machine
(user@host, its ssh port), what to bring – a web server (what the browser
player sends), a whole machine for the local player (a kiosk: everything),
a Pi's 480p copies, or the settings alone – and where the originals go.
Then it shows the look (what would come over, the import's plan) and asks
before cloning for real; the end says "ready: plays in step" or what isn't.

ssh logs in once for the whole wizard – a key, or the password at ssh's
own prompt (never seen or kept here) – and the look and the clone both go
over that connection, closed when the wizard ends.

Anything given on the command line isn't asked (for scripts and tests):
    --direction pull|push  --host user@host  --port N  --what web|local|full|settings  --quality all|480
    --remote-repo PATH  --originals-to DIR  --ssh "ssh -i key"  --movies DIR  --remote-movies DIR
    --yes (apply without asking)
"""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))

import pytv_clone  # noqa: E402

TOOL = [sys.executable, os.path.join(ROOT, "utilities", "pytv_clone.py")]
WHAT = [  # (answer, preset, extra flags, what it is)
    ("web", "web", [], "a web server: what the browser player sends (copies up to the best picture)"),
    ("local", "local", [], "a machine for the local player (a kiosk, a Pi): all files, or only those up to a size"),
    ("full", "full", [], "the originals only"),
    ("settings", "web", ["--no-media"], "the channels and settings alone, no videos"),
]


class Quit(Exception):
    pass


def ask(q: str, default: str = "", check=None) -> str:
    while True:
        try:
            got = input(f"{q}{f' [{default}]' if default else ''}: ").strip()
        except EOFError:
            raise Quit() from None
        got = got or default
        why = check(got) if check else (None if got else "an answer, please")
        if not why:
            return got
        print(f"  ⚠ {why}")


def choose(q: str, options: list[tuple[str, str]], default: str) -> str:
    print(q)
    for i, (key, text) in enumerate(options, 1):
        print(f"  {i}. {key:<9} {text}")
    keys = [k for k, _ in options]

    def ok(x):
        return None if x in keys or (x.isdigit() and 1 <= int(x) <= len(keys)) else f"one of 1–{len(keys)} or {', '.join(keys)}"
    got = ask("  choice", default, ok)
    return got if got in keys else keys[int(got) - 1]      # a key ("480") first, else its number


def yes(q: str, default: bool = False) -> bool:
    got = ask(q + " (y/n)", "y" if default else "n",
              lambda x: None if x.lower() in ("y", "yes", "n", "no") else "y or n")
    return got.lower().startswith("y")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--direction", choices=["pull", "push"])
    ap.add_argument("--host")
    ap.add_argument("--port")
    ap.add_argument("--what", choices=[w[0] for w in WHAT])
    ap.add_argument("--quality", help="local: all, or a height")
    ap.add_argument("--remote-repo")
    ap.add_argument("--originals-to")
    ap.add_argument("--ssh", default="ssh")
    ap.add_argument("--movies")
    ap.add_argument("--remote-movies")
    ap.add_argument("--yes", action="store_true", help="clone for real after the look without asking")
    a = ap.parse_args()
    print("PyTV clone – copy one machine's channels to another, so both play in step.\n"
          "(Ctrl-C stops at any point; nothing changes until you say yes at the end.)\n")
    try:
        direction = a.direction or choose("Which way?", [
            ("pull", "this machine RECEIVES (run it on the new machine)"),
            ("push", "this machine SENDS (run it on the machine that has the channels)")], "pull")
        other = "sending" if direction == "pull" else "receiving"
        host = a.host or ask(f"The {other} machine, user@host",
                             check=lambda x: None if x and " " not in x and not x.startswith("-")
                             else "as ssh takes it, e.g. pi@kiosk.local")
        port = a.port or ask("Its ssh port", "22", lambda x: None if x.isdigit() and 0 < int(x) < 65536 else "a number")
        what = a.what or choose("What should it bring?", [(w[0], w[3]) for w in WHAT], "web")
        repo = a.remote_repo or ask(f"The PyTV repository on {host}", pytv_clone.default_remote_repo())
        _, preset, extra, _ = next(w for w in WHAT if w[0] == what)
        quality = a.quality
        if what == "local" and quality is None:
            quality = choose("All files, or only the ones a player set to a size plays (far less to send)?", [
                ("all", "every original and copy – the machine can play any size"),
                ("1080", "copies up to 1080p (originals where no bigger)"),
                ("720", "… up to 720p"),
                ("480", "… up to 480p – a Raspberry Pi"),
                ("360", "… up to 360p – a small, weak machine"),
                ("180", "… up to 180p")], "all")
        if what == "local" and quality and quality != "all":
            extra = extra + ["--quality", quality]
        originals = a.originals_to
        if originals is None and what in ("web", "local", "full"):
            originals = ask("Where the originals go on the receiving machine (empty: its movies/library)",
                            check=lambda x: None if not x or os.path.isabs(x) or x.startswith("~")
                            else "a full path, or empty")
    except (Quit, KeyboardInterrupt):
        print("\nstopped – nothing changed")
        return 2

    ssh = a.ssh + (f" -p {port}" if port and port != "22" else "")
    share = pytv_clone.Shared(ssh, host, True)
    args = [direction, host, "--preset", preset, *extra, "--remote-repo", repo,
            "--ssh", share.ssh, "--no-share"]       # the wizard's own one login
    args += ["--originals-to", originals] if originals else []
    args += ["--movies", a.movies] if a.movies else []
    args += ["--remote-movies", a.remote_movies] if a.remote_movies else []
    try:
        print(f"\nlogging in to {host} (once, for the look and the clone) …")
        share.open()
        print("\n── the look: nothing changes yet ──")
        print("$ pytv_clone.py " + " ".join(shlex.quote(x) for x in args) + "\n", flush=True)
        r = subprocess.run(TOOL + args)
        if r.returncode == 2:
            print("\nit stopped (above) – nothing changed")
            return 2
        if not (a.yes or yes("\nClone for real now?")):
            print("not cloned – nothing changed")
            return 0
        clean = a.yes or yes("Remove the staging folders (.pytv-clone) afterwards?", True)
        print("\n── cloning ──", flush=True)
        r = subprocess.run(TOOL + args + ["--apply"] + (["--clean"] if clean else []))
        return r.returncode
    except (Quit, KeyboardInterrupt):
        print("\nstopped")
        return 2
    except pytv_clone.Stop as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 2
    finally:
        share.close()


if __name__ == "__main__":
    sys.exit(main())
