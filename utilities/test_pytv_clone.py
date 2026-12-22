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
            # (and logs each call: the shared login is checked from it)
            f.write('#!/bin/bash\necho "$*" >> "${FAKE_LOG:-/dev/null}"\nwhile [[ "$1" == -* ]]; do [[ "$1" == -[lpioFO] ]] && shift; shift; done\n'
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
        log = os.path.join(t, "ssh.log")

        def run(what, dst, preset, *extra, env=""):
            os.makedirs(dst, exist_ok=True)
            here, there = (dst, src) if what == "pull" else (src, dst)
            r = subprocess.run(TOOL + [what, "user@box", "--preset", preset, "--ssh", fake,
                                       "--remote-repo", ROOT, "--movies", here, "--remote-movies", there,
                                       *extra], capture_output=True, text=True,
                               env=dict(os.environ, FAKE_ENV=env, FAKE_LOG=log))
            return r.returncode, r.stdout + r.stderr

        print("pull, a look")
        b = os.path.join(t, "b")
        code, out = run("pull", b, "local", "--quality", "480")
        check("exit 0", code == 0, out[-300:])
        check("nothing here but the staging folder", {e.split(os.sep)[0] for e in entries(b)} == {".pytv-clone"},
              str(sorted(entries(b))[:6]))
        check("only the small files came over",
              {os.path.basename(e) for e in entries(os.path.join(b, ".pytv-clone")) if "." in os.path.basename(e)}
              <= {"channels.zip", "copies.json"})
        check("says what would come over, and the plan",
              "would come over" in out and "Total transferred file size" in out and "found" in out
              and "a look" in out)

        print("pull local --quality 480 --apply (a Pi)")
        code, out = run("pull", b, "local", "--quality", "480", "--apply")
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

        print("push local --quality 480")
        d = os.path.join(t, "d")
        code, out = run("push", d, "local", "--quality", "480")
        check("a look: exit 0, no channel there yet", code == 0 and not os.path.exists(os.path.join(d, "chan_01")),
              out[-300:])
        code, out = run("push", d, "local", "--quality", "480", "--apply")
        check("--apply: exit 0, ids as here", code == 0 and ids(d) == want, out[-400:])

        print("one ssh login for the run")
        open(log, "w").close()
        socks = set(x for x in os.listdir("/tmp") if x.startswith("pytv-ssh-"))
        code, out = run("pull", os.path.join(t, "s"), "local", "--quality", "480", "--apply")
        calls = open(log).read().splitlines()
        check("logged in once, first (ControlMaster, in the background)",
              calls and "ControlMaster=yes" in calls[0] and " -N -f " in calls[0]
              and sum("ControlMaster=yes" in c for c in calls) == 1, calls[0] if calls else "")
        check("every ssh and rsync after it: over that connection",
              len(calls) > 3 and all("ControlPath=" in c for c in calls), str(len(calls)))
        check("closed at the end, its socket folder removed",
              calls[-1].split(" -O ")[-1].startswith("exit")
              and set(x for x in os.listdir("/tmp") if x.startswith("pytv-ssh-")) == socks)
        open(log, "w").close()
        run("pull", os.path.join(t, "s2"), "local", "--quality", "480", "--no-share")
        check("--no-share: no connection sharing", "ControlPath" not in open(log).read())

        # the source as a web server: copies 480 and 180, best picture 360, one video
        # without copies, a static video
        subprocess.run([sys.executable, os.path.join(ROOT, "utilities", "web_copies.py"), "--movies", src,
                        "--rungs", "180", "--min-free", "0"], check=True, capture_output=True)
        clip(os.path.join(lib, "e.mp4"), 9)
        os.symlink(os.path.join(lib, "e.mp4"), os.path.join(src, "hidden", "EMC", "e.mp4"))
        with open(os.path.join(src, "pytv.json"), "w") as f:
            json.dump({"remote_key": "secret-of-src", "pause_cards": True, "max_quality": "360"}, f)
        for n in ("static_video.mp4", "static_video.json"):
            with open(os.path.join(src, n), "w") as f:
                f.write("static " + n)
        with contextlib.redirect_stdout(io.StringIO()):
            build_all_playlists(src)
        want = ids(src)

        def brought(movies):
            """The copies (by rung) and originals that came: from movies/.web/index.json."""
            idx = json.load(open(os.path.join(movies, ".web", "index.json")))
            rungs = {r for e in idx.values() for r in (e.get("rungs") or {})}
            return rungs, os.path.isdir(os.path.join(movies, "library"))

        print("pull web: what the web player sends")
        code, out = run("pull", os.path.join(t, "wl"), "web")
        check("a look: by kind, the total", "180p copies" in out and "in all" in out and "originals" in out,
              out[:600])
        check("… not the 480p copies (better than the best picture)", "480p copies" not in out)
        code, out = run("pull", os.path.join(t, "wl"), "web", "--list")
        check("--list: every file", "pytv-copies/" in out and "originals/" in out and " MB " in out)
        wb = os.path.join(t, "wb")
        code, out = run("pull", wb, "web", "--apply")
        check("--apply: exit 0, ids as on the source", code == 0 and ids(wb) == want, out[-400:])
        check("… ready", "ready: plays in step" in out or "isn't synced" in out, out[-200:])
        rungs, origs = brought(wb)
        check("the 180p copies only", rungs == {"180"}, str(rungs))
        orig = [os.path.relpath(os.path.join(dp, n), os.path.join(wb, "library"))
                for dp, _, fs in os.walk(os.path.join(wb, "library")) for n in fs]
        check("an original only for the video without copies", origs and [os.path.basename(x) for x in orig]
              == ["e.mp4"], str(orig))
        check("no static video (the web player draws its own)", not os.path.exists(os.path.join(wb, "static_video.mp4")))
        import web_player
        mp = web_player.web_copies(wb)["map"]
        check("the web player there finds the copies", len(mp) == 3 and all("180" in v for v in mp.values()),
              str({os.path.basename(k): sorted(v) for k, v in mp.items()}))

        print("push local: everything, to --originals-to")
        lo, keep = os.path.join(t, "lo"), os.path.join(t, "big-disk")
        code, out = run("push", lo, "local", "--apply", "--originals-to", keep)
        check("exit 0, ids as here", code == 0 and ids(lo) == want, out[-400:])
        rungs, _ = brought(lo)
        check("every copy", rungs == {"480", "180"}, str(rungs))
        got = sorted(n for _, _, fs in os.walk(keep) for n in fs)
        check("every original, in --originals-to (not movies/library)",
              got == ["a.mp4", "b.mp4", "c.mp4", "e.mp4"] and not os.path.exists(os.path.join(lo, "library")), str(got))
        check("the static video and its sidecar", all(
            open(os.path.join(lo, n)).read() == "static " + n for n in ("static_video.mp4", "static_video.json")))

        print("local --quality: only the files a player set to it plays")
        def local_q(q):
            dst = os.path.join(t, "lq" + q)
            code, out = run("pull", dst, "local", "--quality", q, "--apply")
            rungs, _ = brought(dst)
            origs = sorted(n for _, _, fs in os.walk(os.path.join(dst, "library")) for n in fs)
            return code, out, dst, rungs, origs
        code, out, lq, rungs, origs = local_q("360")
        check("360: exit 0, ids as on the source", code == 0 and ids(lq) == want, out[-300:])
        check("… the 180p copies only (the 480p ones are bigger)", rungs == {"180"}, str(rungs))
        check("… an original only for the video without copies", origs == ["e.mp4"], str(origs))
        check("… the static video too", os.path.isfile(os.path.join(lq, "static_video.mp4")))
        check("… plays them: a 180p copy, the original for e", local_file(os.path.join(lq, "chan_01", "a.mp4"), "360", lq)[1]
              == "180p copy" and local_file(os.path.join(lq, "hidden", "EMC", "e.mp4"), "360", lq)[1] == "original")
        check("… hint: LOCAL_QUALITY = \"360\"", 'LOCAL_QUALITY = "360"' in out)
        code, out, lq, rungs, origs = local_q("480")
        check("480: the 480p copies only", code == 0 and rungs == {"480"} and origs == ["e.mp4"], f"{rungs} {origs}")
        code, out = run("pull", os.path.join(t, "lqx"), "local", "--quality", "999x")
        check("a bad --quality: refused", code == 2 and "--quality" in out, out[-200:])
        code, out = run("pull", os.path.join(t, "lqx"), "web", "--quality", "480")
        check("--quality without local: refused", code == 2 and "goes with --preset local" in out, out[-200:])

        print("--no-media")
        nm = os.path.join(t, "nm")
        code, out = run("pull", nm, "local", "--apply", "--no-media", "--library", lib)
        check("the channels alone: exit 0, same ids, no videos came", code == 0 and ids(nm) == want
              and not [f for _, _, fs in os.walk(os.path.join(nm, ".web")) for f in fs if f.endswith((".mp4", ".json"))]
              and not os.path.exists(os.path.join(nm, "library"))
              and not os.path.exists(os.path.join(nm, "static_video.mp4")), out[-300:])

        print("a video the source can't bring")
        os.rename(os.path.join(lib, "e.mp4"), os.path.join(t, "e.away"))
        try:
            code, out = run("pull", os.path.join(t, "ms"), "web")
            check("named: no original, no copy", "missing here (no original, no copy)" in out
                  and "e.mp4" in out, out[-500:])
            code, out = run("pull", os.path.join(t, "ms"), "web", "--apply")
            check("--apply: exit 1, not ready", code == 1 and "not ready" in out, out[-300:])
        finally:
            os.rename(os.path.join(t, "e.away"), os.path.join(lib, "e.mp4"))

        print("the wizard (clone_wizard.sh), its menus answered on stdin")
        home = os.path.join(t, "home")
        os.makedirs(os.path.join(home, ".ssh"))
        with open(os.path.join(home, ".ssh", "config"), "w") as f:
            f.write("Host *\n  ServerAliveInterval 30\nHost box kiosk\n  User pi\n")
        wiz = ["bash", os.path.join(ROOT, "utilities", "clone_wizard.sh"), "--ssh", fake,
               "--remote-repo", ROOT, "--remote-movies", src]

        def wizard(dst, answers, *extra):
            os.makedirs(dst, exist_ok=True)
            open(log, "w").close()
            r = subprocess.run(wiz + ["--movies", dst, *extra], input=answers, capture_output=True, text=True,
                               env=dict(os.environ, FAKE_LOG=log, HOME=home))
            return r.returncode, r.stdout + r.stderr, open(log).read().splitlines()

        wz = os.path.join(t, "wz")
        # which way, machine, port, what, originals, clone?
        code, out, calls = wizard(wz, "pull\nbox\n22\nweb\n\nno\n")
        check("the machines in ~/.ssh/config offered (no wildcards), other… last",
              "1. box" in out and "2. kiosk" in out and "3. other…" in out and "*" not in out.split("machine")[1][:80],
              out[:900])
        check("picked no: the look only, nothing changed", code == 0 and "the look" in out
              and "not cloned" in out and not os.path.exists(os.path.join(wz, "chan_01")), out[-300:])
        # by number, defaults: pull, box, 22, local, max quality all, movies/library, yes, yes
        code, out, calls = wizard(wz, "1\n\n\n2\n\n\n1\n\n")
        check("by number with the defaults (local, all): cloned, ids as on the source, ready",
              code == 0 and ids(wz) == want and "ready: plays in step" in out
              and os.path.isfile(os.path.join(wz, "static_video.mp4")) and brought(wz)[0] == {"480", "180"}, out[-400:])
        check("one login for the look and the clone, closed at the end",
              sum("ControlMaster=yes" in c for c in calls) == 1 and calls[-1].split(" -O ")[-1].startswith("exit")
              and all("ControlPath=" in c for c in calls), str(len(calls)))
        check("staging removed (picked: yes)", not os.path.exists(os.path.join(wz, ".pytv-clone")))
        check("its socket folder removed", not [x for x in os.listdir("/tmp") if x.startswith("pytv-ssh-")
                                                 and x not in socks])
        wq = os.path.join(t, "wq")
        code, out, calls = wizard(wq, "pull\nbox\n22\nlocal\n480\n\nyes\nyes\n")
        check("local, max quality 480 (picked by name): the 480p copies only, ready", code == 0 and ids(wq) == want
              and brought(wq)[0] == {"480"} and 'LOCAL_QUALITY = "480"' in out and "Max quality" in out, out[-300:])
        code, out, calls = wizard(os.path.join(t, "wz3"), "pull\n3\nnot a host\nuser@box\n2\nx\n2222\n4\nno\n")
        check("other… : typed (asked again when wrong); another port goes to ssh",
              out.count("⚠") >= 2 and any("-p 2222 " in c for c in calls) and "not cloned" in out, out[-400:])
        # at a terminal: ↑/↓ (j/k, a number) and Enter, nothing typed
        import pty
        import select
        import signal
        import time
        pid, fd = pty.fork()
        if pid == 0:
            os.environ["HOME"] = home
            os.execvp("bash", ["bash", os.path.join(ROOT, "utilities", "clone_wizard.sh"), "--ssh", "/bin/false",
                               "--remote-repo", ROOT])
        seen = b""

        def rd(sec):
            nonlocal seen
            end = time.time() + sec
            while time.time() < end:
                if select.select([fd], [], [], 0.05)[0]:
                    try:
                        seen += os.read(fd, 4096)
                    except OSError:
                        return
        # way ↓ (push), machine ↓ (kiosk), port, what j j k (local), max quality 4 (480), originals
        for k in (b"\x1b[B", b"\r", b"\x1b[B", b"\r", b"\r", b"j", b"j", b"k", b"\r", b"4", b"\r", b"\r"):
            rd(0.3)
            os.write(fd, k)
        rd(1.5)
        os.kill(pid, signal.SIGINT)
        rd(0.3)
        os.waitpid(pid, 0)
        txt = seen.decode(errors="replace")
        check("at a terminal: picked with the arrow keys, highlighted, nothing typed",
              "The receiving machine" in txt and "Max quality" in txt and "logging in to kiosk" in txt
              and "\x1b[7m ❯" in txt, txt[-300:])
        code, out, calls = wizard(os.path.join(t, "wz4"), "pull\nbox\n9\n")
        check("a wrong pick is asked again; the end of input stops, nothing changed",
              "⚠ 1–2" in out and "stopped" in out and code == 2 and not os.path.exists(os.path.join(t, "wz4", "chan_01")),
              out[-300:])

        print("the reference differs")
        e = os.path.join(t, "e")
        code, out = run("pull", e, "local", "--quality", "480", "--apply", env="PYTV_REFERENCE_TZ=UTC")
        check("stops: exit 2, says why", code == 2 and "reference differs" in out, out[-300:])
        check("… and nothing was done", not entries(e))
        code, out = run("push", e, "local", "--quality", "480", "--apply", env="PYTV_REFERENCE_TZ=UTC")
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
