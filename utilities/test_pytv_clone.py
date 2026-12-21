#!/usr/bin/env python3
"""
test_pytv_clone.py – utilities/pytv_clone.py pull / push, between two
throw-away movies folders on this machine.  "ssh" is a stand-in that runs
the command here (as ssh would on the other machine), so everything but
the network itself is exercised: the remote commands, rsync, export and
import, the presets, the dry run, the reference check, the remote key.
(On one machine the originals are always reachable at their old path, so
"copy only" – no original on the receiving machine – isn't shown here.)

    python3 utilities/test_pytv_clone.py

Needs ffmpeg and rsync.  Exit code 0 = all pass.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TOOL = [sys.executable, os.path.join(ROOT, "utilities", "pytv_clone.py")]
fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def clip(fp: str, seed: int) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=1280x720:rate=25:duration=2", "-f", "lavfi", "-i",
                    f"anoisesrc=seed={seed}:duration=2", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", fp], check=True)


def ids(movies: str) -> dict:
    import channel_bundle as cb
    with contextlib.redirect_stdout(io.StringIO()):
        return cb.timeline_ids(movies)


def entries(top: str) -> set[str]:
    return {os.path.relpath(os.path.join(dp, n), top) for dp, ds, fs in os.walk(top) for n in ds + fs}


def main() -> int:
    for tool in ("ffmpeg", "rsync"):
        if not shutil.which(tool):
            print(f"{tool} not found")
            return 2
    t = tempfile.mkdtemp()
    cfg = hashlib.sha1(open(os.path.join(ROOT, "config.py"), "rb").read()).hexdigest()
    try:
        fake = os.path.join(t, "fakessh")
        with open(fake, "w") as f:
            # as ssh: options (rsync passes "-l user"), the host, then the command
            f.write('#!/bin/bash\nwhile [[ "$1" == -* ]]; do [[ "$1" == -[lpioF] ]] && shift; shift; done\n'
                    'shift\nexec env $FAKE_ENV bash -c "$*"\n')
        os.chmod(fake, 0o755)
        src, lib = os.path.join(t, "src"), os.path.join(t, "lib")
        os.makedirs(lib)
        for d in ("chan_01", "hidden/EMC"):
            os.makedirs(os.path.join(src, d))
        for i, n in enumerate(("a.mp4", "b.mp4", "c.mp4")):
            clip(os.path.join(lib, n), i + 1)
        for n in ("a.mp4", "b.mp4"):
            os.symlink(os.path.join(lib, n), os.path.join(src, "chan_01", n))
        os.symlink(os.path.join(lib, "c.mp4"), os.path.join(src, "hidden", "EMC", "c.mp4"))
        with open(os.path.join(src, "pytv.json"), "w") as f:
            json.dump({"remote_key": "secret-of-src", "pause_cards": True}, f)
        from playlist_builder import build_all_playlists
        with contextlib.redirect_stdout(io.StringIO()):
            build_all_playlists(src)
        subprocess.run([sys.executable, os.path.join(ROOT, "utilities", "web_copies.py"), "--movies", src,
                        "--rungs", "480", "--min-free", "0"], check=True, capture_output=True)
        want = ids(src)

        def run(what, dst, preset, *extra, env=""):
            os.makedirs(dst, exist_ok=True)
            here, there = (dst, src) if what == "pull" else (src, dst)
            r = subprocess.run(TOOL + [what, "user@box", "--preset", preset, "--ssh", fake,
                                       "--remote-repo", ROOT, "--movies", here, "--remote-movies", there,
                                       *extra], capture_output=True, text=True,
                               env=dict(os.environ, FAKE_ENV=env))
            return r.returncode, r.stdout + r.stderr

        print("pull, a look")
        b = os.path.join(t, "b")
        code, out = run("pull", b, "pi-480")
        check("exit 0", code == 0, out[-300:])
        check("nothing here but the staging folder", {e.split(os.sep)[0] for e in entries(b)} == {".pytv-clone"},
              str(sorted(entries(b))[:6]))
        check("only the small files came over",
              {os.path.basename(e) for e in entries(os.path.join(b, ".pytv-clone")) if "." in os.path.basename(e)}
              <= {"channels.zip", "copies.json"})
        check("says what would come over, and the plan",
              "would come over" in out and "Total transferred file size" in out and "found" in out
              and "a look" in out)

        print("pull pi-480 --apply")
        code, out = run("pull", b, "pi-480", "--apply")
        check("exit 0: every channel the same timeline", code == 0, out[-400:])
        check("timeline ids as on the source", ids(b) == want, f"{ids(b)} vs {want}")
        from ordering import local_file
        got = local_file(os.path.join(b, "chan_01", "a.mp4"), "480", b)
        check("copy only: plays its 480p copy", got[1] == "480p copy", str(got))
        check("hint: set LOCAL_QUALITY (config.py not changed)", 'LOCAL_QUALITY = "480"' in out)
        st = json.load(open(os.path.join(b, "pytv.json")))
        check("site settings came, the remote key did not", st.get("pause_cards") is True and "remote_key" not in st)

        print("pull full --apply")
        c = os.path.join(t, "c")
        code, out = run("pull", c, "full", "--apply", "--clean")
        check("exit 0, ids as on the source", code == 0 and ids(c) == want, out[-300:])
        check("originals in movies/library, played as originals",
              local_file(os.path.join(c, "chan_01", "a.mp4"), "source", c)[1] == "original"
              and os.path.isdir(os.path.join(c, "library")))
        check("--clean: no staging left either side",
              not os.path.exists(os.path.join(c, ".pytv-clone")) and not os.path.exists(os.path.join(src, ".pytv-clone")))

        print("pull web: no videos")
        w = os.path.join(t, "w")
        code, out = run("pull", w, "web", "--apply", "--library", lib)
        check("found in --library here → exit 0, same ids", code == 0 and ids(w) == want, out[-300:])
        w2 = os.path.join(t, "w2")
        code, out = run("pull", w2, "web", "--apply")
        check("no --library: found where they were (one machine here) → exit 0", code == 0 and ids(w2) == want,
              out[-300:])

        print("push pi-480")
        d = os.path.join(t, "d")
        code, out = run("push", d, "pi-480")
        check("a look: exit 0, no channel there yet", code == 0 and not os.path.exists(os.path.join(d, "chan_01")),
              out[-300:])
        code, out = run("push", d, "pi-480", "--apply")
        check("--apply: exit 0, ids as here", code == 0 and ids(d) == want, out[-400:])

        print("the reference differs")
        e = os.path.join(t, "e")
        code, out = run("pull", e, "pi-480", "--apply", env="PYTV_REFERENCE_TZ=UTC")
        check("stops: exit 2, says why", code == 2 and "reference differs" in out, out[-300:])
        check("… and nothing was done", not entries(e))
        code, out = run("push", e, "pi-480", "--apply", env="PYTV_REFERENCE_TZ=UTC")
        check("push too", code == 2 and not entries(e))

        print("bad input")
        home_stage = os.path.join(ROOT, "movies", ".pytv-clone")
        had = os.path.exists(home_stage)
        r = subprocess.run(TOOL + ["pull", "user@box", "--ssh", fake, "--remote-repo", os.path.join(t, "nope"),
                                   "--movies", e], capture_output=True, text=True, cwd=t)
        check("no PyTV there → exit 2, says so", r.returncode == 2 and "no PyTV repository" in r.stderr,
              (r.stdout + r.stderr)[-300:])
        check("… and nothing run anywhere else", not entries(e) and os.path.exists(home_stage) == had)
        check("config.py never edited",
              hashlib.sha1(open(os.path.join(ROOT, "config.py"), "rb").read()).hexdigest() == cfg)
    finally:
        shutil.rmtree(t)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
