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
import re
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
import pytv_clone  # noqa: E402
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
            f.write('#!/bin/bash\necho "$*" | tr "\\n" " " >> "${FAKE_LOG:-/dev/null}"; echo >> "${FAKE_LOG:-/dev/null}"\nwhile [[ "$1" == -* ]]; do [[ "$1" == -[lpioFO] ]] && shift; shift; done\n'
                    '[[ "$1" == typo* ]] && { echo "ssh: Could not resolve hostname $1: nodename nor servname provided, or not known" >&2; exit 255; }\n'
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
        # no systemd services seen here (this machine's own would be found): a stand-in systemctl
        stub = os.path.join(t, "stub")
        os.makedirs(stub)
        with open(os.path.join(stub, "systemctl"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(stub, "systemctl"), 0o755)
        PATH = stub + os.pathsep + os.environ["PATH"]

        def run(what, dst, preset, *extra, env="", repo=ROOT):
            os.makedirs(dst, exist_ok=True)
            here, there = (dst, src) if what == "pull" else (src, dst)
            r = subprocess.run(TOOL + [what, "user@box", "--preset", preset, "--ssh", fake,
                                       *(["--remote-repo", repo] if repo else []), "--movies", here,
                                       "--remote-movies", there, *extra], capture_output=True, text=True,
                               env=dict(os.environ, FAKE_ENV=env, FAKE_LOG=log, PATH=PATH))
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
              len(calls) > 3 and all("ControlPath=" in c for c in calls),
              " | ".join(c[:90] for c in calls if "ControlPath=" not in c))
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

        print("--originals: every original too")
        wo = os.path.join(t, "wo")
        code, out = run("pull", wo, "web", "--originals", "--apply")
        rungs, _ = brought(wo)
        got = sorted(n for _, _, fs in os.walk(os.path.join(wo, "library")) for n in fs)
        check("web --originals: the copies it sends, and every original", code == 0 and ids(wo) == want
              and rungs == {"180"} and got == ["a.mp4", "b.mp4", "c.mp4", "e.mp4"], f"{rungs} {got} {out[-200:]}")
        lo3 = os.path.join(t, "lo3")
        code, out = run("pull", lo3, "local", "--quality", "360", "--originals", "--apply")
        rungs, _ = brought(lo3)
        got = sorted(n for _, _, fs in os.walk(os.path.join(lo3, "library")) for n in fs)
        check("local 360 --originals: the 180p copies and every original", code == 0 and ids(lo3) == want
              and rungs == {"180"} and got == ["a.mp4", "b.mp4", "c.mp4", "e.mp4"], f"{rungs} {got} {out[-200:]}")
        check("… still plays the 180p copy at 360", local_file(os.path.join(lo3, "chan_01", "a.mp4"), "360", lo3)[1]
              == "180p copy")
        for bad in (["local"], ["full"], ["web", "--no-media"]):
            code, out = run("pull", os.path.join(t, "wx"), *bad, "--originals")
            check(f"--originals with {' '.join(bad)}: refused (every original already, or none)",
                  code == 2 and "--originals" in out, out[-200:])

        print("again: only what changed goes over (rsync --compare-dest: what is in place already)")
        sent = lambda out: [int(x.replace(",", "")) for x in re.findall(  # noqa: E731
            r"Number of regular files transferred: ([\d,]+)", out)]
        for way in ("pull", "push"):
            ag = os.path.join(t, "again-" + way)
            code1, out1 = run(way, ag, "local", "--apply", "--clean")
            code2, out2 = run(way, ag, "local", "--apply", "--clean")
            look = run(way, ag, "local")[1]
            check(f"{way}: a clone again (staging removed between): only the settings go over, the videos stay",
                  code1 == 0 and code2 == 0 and sent(out1) and sent(out1)[-1] >= 5 and sent(out2)
                  and sent(out2)[-1] <= 2 and ids(ag) == want and "ready: plays in step" in out2,
                  f"{sent(out1)} {sent(out2)} {out2[-500:]}")
            check(f"… {way}: the look says nothing more would come (all already there)",
                  sent(look) and sent(look)[-1] <= 2 and "already here" in look, look[-900:])
        # a file changed there: that one goes over again
        ag = os.path.join(t, "again-pull")
        victim = sorted(os.path.join(dp, n) for dp, _, fs in os.walk(os.path.join(ag, ".web"))
                        for n in fs if n.endswith(".mp4"))[0]
        with open(victim, "ab") as f:
            f.write(b"x")                       # not the same any more
        code3, out3 = run("pull", ag, "local", "--apply", "--clean")
        check("… a copy changed here: just that one comes again (and the settings)",
              code3 == 0 and sent(out3) and 1 <= sent(out3)[-1] <= 3, f"{sent(out3)} {out3[-400:]}")

        print("everything: all of it, building on what is there already")
        for way in ("pull", "push"):
            ev = os.path.join(t, "ev-" + way)
            orig_a, orig_b = os.path.join(t, f"ev-{way}-origA"), os.path.join(t, f"ev-{way}-origB")
            c1, o1 = run(way, ev, "web", "--apply", "--clean")
            c2, o2 = run(way, ev, "everything", "--apply", "--clean", "--originals-to", orig_a)
            n_orig = sum(len(fs) for _, _, fs in os.walk(orig_a))
            have_static = os.path.isfile(os.path.join(ev, "static_video.mp4"))
            check(f"{way}: everything after a web clone – the originals, the static video, every copy",
                  c1 == 0 and c2 == 0 and n_orig >= 3 and have_static and ids(ev) == want
                  and "ready: plays in step" in o2, f"{n_orig} originals, static {have_static}; {o2[-400:]}")
            st = json.load(open(os.path.join(ev, ".pytv-clone.json")))
            check(f"… {way}: where the originals went, remembered there (the newest first, each a real folder)",
                  (st.get("originals") or [None])[0] == orig_a and all(os.path.isdir(d) for d in st["originals"]), str(st))
            c3, o3 = run(way, ev, "everything", "--apply", "--clean")
            check(f"… {way}: again, no folder given: the same one, nothing more sent",
                  c3 == 0 and "where the last clone put them" in o3 and sent(o3) and sent(o3)[-1] <= 2
                  and ids(ev) == want, f"{sent(o3)} {o3[-400:]}")
            c4, o4 = run(way, ev, "everything", "--apply", "--clean", "--originals-to", orig_b)
            n_b = sum(len(fs) for _, _, fs in os.walk(orig_b)) if os.path.isdir(orig_b) else 0
            check(f"… {way}: another originals folder: those in the first aren't sent again (found there)",
                  c4 == 0 and sent(o4) and sent(o4)[-1] <= 2 and n_b == 0 and ids(ev) == want
                  and "ready: plays in step" in o4, f"{sent(o4)}, {n_b} in the new folder; {o4[-500:]}")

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
                               env=dict(os.environ, FAKE_LOG=log, HOME=home, PATH=PATH))
            return r.returncode, r.stdout + r.stderr, open(log).read().splitlines()

        wz = os.path.join(t, "wz")
        # which way, machine, port, what, originals, clone?
        # (no web player service here: said by the check, offered after the clone)
        code, out, calls = wizard(wz, "pull\nbox\n22\nweb\n\n\nnone\n\nno\n")      # (originals too? no; then: nothing)
        check("the machines in ~/.ssh/config offered (no wildcards), other… last",
              "1. box" in out and "2. kiosk" in out and "3. other…" in out and "*" not in out.split("machine")[1][:80],
              out[:900])
        check("both machines checked; the missing web player service offered",
              "checking both machines" in out and "no web player service (pytv-web)" in out, out[-600:])
        check("picked no: the look only, nothing changed", code == 0 and "the look" in out
              and "not cloned" in out and not os.path.exists(os.path.join(wz, "chan_01")), out[-300:])
        # by number, defaults: pull, box, 22, local, max quality all, movies/library, yes, yes
        code, out, calls = wizard(wz, "1\n\n\n2\n\n\nnone\n\n1\n\n")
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
        code, out, calls = wizard(wq, "pull\nbox\n22\nlocal\n480\n\n\nautostart\nno\n\nyes\nyes\n")
        check("local, max quality 480 (picked by name): the 480p copies only, ready", code == 0 and ids(wq) == want
              and brought(wq)[0] == {"480"} and 'LOCAL_QUALITY = "480"' in out and "Which quality to bring?" in out and "480p only – one file a video" in out
              and "(480p only – one file a video)" in out, out[-300:])
        lt = os.path.join(home, ".local", "bin", "pytv-autostart")
        check("… then autostart picked (asked before the login): set up on the receiving machine, at quality 480",
              "After the clone, set this machine up to run by itself?" in out
              and out.index("run by itself?") < out.index("logging in to")
              and os.path.isfile(os.path.join(home, ".config", "autostart", "pytv.desktop")) and os.path.isfile(lt)
              and "export PYTV_LOCAL_QUALITY=480" in open(lt).read() and f"# repo: {ROOT}" in open(lt).read(),
              out[-400:])
        code, out, calls = wizard(os.path.join(t, "wz3"), "pull\n3\nnot a host\nuser@box\n2\nx\n2222\n5\n\n\nno\n")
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
        # way ↓ (push), machine ↓ (kiosk), port, what j j k (local), max quality 4 (480),
        # the originals too (no), where they go
        # then (autostart, the default for local), the desktop's login (yes), the plan right (yes)
        for k in (b"\x1b[B", b"\r", b"\x1b[B", b"\r", b"\r", b"j", b"j", b"k", b"\r", b"4", b"\r", b"\r", b"\r",
                  b"\r", b"\r", b"\r"):
            rd(0.3)
            os.write(fd, k)
        rd(1.5)
        os.kill(pid, signal.SIGINT)
        rd(0.3)
        os.waitpid(pid, 0)
        txt = seen.decode(errors="replace")
        check("at a terminal: picked with the arrow keys, highlighted, nothing typed",
              "The receiving machine" in txt and "Which quality to bring?" in txt and "logging in to kiosk" in txt
              and "Bring the original files as well?" in txt and "\x1b[7m ❯" in txt, txt[-300:])
        check("… the login failing (ssh /bin/false): what now? – change the machine, the port, or try again",
              "can't log in to kiosk" in txt and "What now?" in txt and "try again as it is" in txt, txt[-500:])
        # the web server and its domain: asked with the rest, shown in the plan; not set up without a clone
        code, out, calls = wizard(os.path.join(t, "wd"), "pull\nbox\n22\nweb\n\n\nserver\n\ntv.example.com\n\nno\n")
        check("the web server's domain asked up front (the default: with a domain), in the plan",
              "How is the web server reached?" in out and "then: the web server at tv.example.com" in out
              and out.index("the plan") < out.index("logging in to"), out[:1500][-700:])
        check("… not cloned: nothing set up", code == 0 and "not cloned" in out and "setting this machine up" not in out,
              out[-300:])
        # correcting: the plan changed before the login (another machine; a domain fixed, Enter keeping the rest)
        code, out, calls = wizard(os.path.join(t, "wc"), "pull\nbox\n22\nweb\n\n\nserver\n\ntv.exmaple.com\n"
                                  "machine\n\nkiosk\n\nafter\n\n\ntv.example.com\n\nno\n")
        plans = out.split("── the plan ──")
        check("the plan, changed: the machine (kiosk), the domain retyped – shown again, then used",
              len(plans) == 4 and "from kiosk to this machine" in plans[-1] and "tv.example.com" in plans[-1]
              and "from box" in plans[1] and "tv.exmaple.com" in plans[1] and "Is this right?" in out
              and any("ControlMaster=yes" in c and " kiosk" in c for c in calls)
              and not any(" box" in c and "ControlMaster=yes" in c for c in calls) and "not cloned" in out,
              out[-900:])
        check("… the domain's question: the one typed before kept by Enter",
              "[tv.exmaple.com – Enter keeps it]" in out, out[-900:])
        code, out, calls = wizard(os.path.join(t, "ws"), "pull\nbox\n22\nsettings\nnone\nstop\n")
        check("stop at the plan: nothing changed, no login", code == 0 and "nothing changed" in out
              and not any("ControlMaster=yes" in c for c in calls), out[-300:])
        # a mistyped machine: the login fails – what now? (change the machine: the default for an unknown name)
        code, out, calls = wizard(os.path.join(t, "wt"), "pull\n3\ntypo.example\n22\nsettings\nnone\n\n"
                                  "\nbox\nno\n")
        check("a mistyped machine: ssh's error shown, then what now? – changed to box, logged in, the look",
              "Could not resolve hostname typo.example" in out and "can't log in to typo.example" in out
              and "What now?" in out and "typo.example (as typed)" in out
              and any("ControlMaster=yes" in c and " box" in c for c in calls) and "the look" in out
              and "not cloned" in out and code == 0, out[-900:])
        code, out, calls = wizard(os.path.join(t, "wt2"), "pull\n3\ntypo.example\n22\nsettings\nnone\n\nstop\n")
        check("… or stop there: nothing changed", code == 2 and "nothing changed" in out
              and not os.path.exists(os.path.join(t, "wt2", "chan_01")), out[-300:])
        code, out, calls = wizard(os.path.join(t, "wz4"), "pull\nbox\n9\n")
        check("a wrong pick is asked again; the end of input stops, nothing changed",
              "⚠ 1–2" in out and "stopped" in out and code == 2 and not os.path.exists(os.path.join(t, "wz4", "chan_01")),
              out[-300:])

        # GStreamer: checked in the repository's .venv, not in the python running the clone
        gr = os.path.join(t, "gstrepo")
        os.makedirs(os.path.join(gr, ".venv", "bin"))
        gp = os.path.join(gr, ".venv", "bin", "python")
        probe = ("import sys; sys.path.insert(0, %r); import pytv_clone as p; print(p.machine_info(%r)['gst'])"
                 % (os.path.join(ROOT, "utilities"), gr))
        open(gp, "w").write("#!/bin/bash\nexit 1\n"); os.chmod(gp, 0o755)       # a .venv without gi
        no = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True).stdout.strip()
        os.remove(gp); os.symlink(os.path.join(ROOT, ".venv", "bin", "python"), gp)  # one with it
        yes = subprocess.run(["python3", "-I", "-c", probe], capture_output=True, text=True,
                             env=dict(os.environ, PYTHONPATH="")).stdout.strip()
        check("GStreamer checked in the repository's .venv: none there – False (this python has it); "
              "there – True (whichever python asks)", no.endswith("False") and yes.endswith("True"), f"{no!r} {yes!r}")

        print("finding PyTV, setting the receiving machine up")
        h2 = os.path.join(t, "h2")
        os.makedirs(h2)
        os.symlink(ROOT, os.path.join(h2, "PyTV"))
        code, out = run("pull", os.path.join(t, "f1"), "web", env="HOME=" + h2, repo="~/elsewhere")
        check("the other machine's PyTV found (~/PyTV, not the folder given)", code == 0
              and f"PyTV on user@box: {h2}/PyTV (found)" in out, out[:400])
        check("… both machines shown: where PyTV and the movies are", "PyTV at" in out and f"movies {src}" in out
              and "movies " + os.path.join(t, "f1") in out, out[-900:])
        svc = os.path.join(t, "svc")
        os.makedirs(svc)
        with open(os.path.join(svc, "systemctl"), "w") as f:
            f.write("#!/bin/sh\ncase \"$1\" in\n  cat) printf 'WorkingDirectory=%s\\nExecStart=/x/python web_player.py "
                    "--movies /srv/films --build\\n' \"$PYTV_TEST_REPO\" ;;\n  is-active) echo active ;;\nesac\n")
        os.chmod(os.path.join(svc, "systemctl"), 0o755)
        probe = ("import sys, json; sys.path.insert(0, 'utilities'); import pytv_clone; "
                 "m = pytv_clone.machine_info(); print(json.dumps([m['movies'], m['movies_from'], m['web_service']]))")
        r = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, capture_output=True, text=True,
                           env=dict(os.environ, PATH=svc + os.pathsep + os.environ["PATH"], PYTV_TEST_REPO=ROOT))
        check("the movies folder its services play (their --movies), not config.py's",
              r.stdout.strip() and json.loads(r.stdout.strip().splitlines()[-1])
              == ["/srv/films", "the pytv-web service", "active"], r.stdout[-200:] + r.stderr[-300:])
        r = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, capture_output=True, text=True,
                           env=dict(os.environ, PATH=svc + os.pathsep + os.environ["PATH"],
                                    PYTV_TEST_REPO="/another/install"))
        check("… another install's services don't count",
              r.stdout.strip() and json.loads(r.stdout.strip().splitlines()[-1])[1] == "config.py", r.stdout[-200:])

        there = pytv_clone.default_remote_repo()[2:]     # (called as this folder is)
        h3 = os.path.join(t, "h3")
        os.makedirs(h3)
        fresh = os.path.join(h3, there)
        code, out = run("push", os.path.join(t, "f2"), "local", env="HOME=" + h3, repo=None)
        check("push to a machine without PyTV: exit 3, says --install", code == 3 and "PyTV isn't on user@box" in out
              and "--install" in out, out[-300:])
        code, out = run("push", os.path.join(t, "f2"), "local", "--check", env="HOME=" + h3, repo=None)
        check("… --check: 3", code == 3, out[-200:])
        code, out = run("push", src, "local", "--install", "--no-bootstrap", "--check", env="HOME=" + h3, repo=None)
        git = lambda d, *x: subprocess.run(["git", "-C", d, *x], capture_output=True, text=True).stdout.strip()  # noqa: E731
        check("--install: PyTV copied there, this commit, its origin as here",
              git(fresh, "rev-parse", "HEAD") == git(ROOT, "rev-parse", "HEAD")
              and git(fresh, "remote", "get-url", "origin") == git(ROOT, "remote", "get-url", "origin")
              and os.path.isfile(os.path.join(fresh, "utilities", "channels_sync.py")), out[-300:])
        check("… not set up yet (no .venv): --check 4, says bootstrap.sh", code == 4 and "bootstrap.sh" in out, out[-300:])
        check("… the bundle cleaned up", not os.path.exists(os.path.join(h3, ".pytv-install.bundle")))
        code, out = run("push", os.path.join(t, "f2"), "local", "--install", "--no-bootstrap", env="HOME=" + h3, repo=None)
        check("… a clone there now stops: not set up", code == 2 and "isn't set up" in out, out[-900:])
        # the wizard: not set up – bootstrap.sh run, and still not (a stand-in that does nothing):
        # not offered blindly again – says so, the default: stop
        bs = os.path.join(fresh, "bootstrap.sh")
        real_bs = open(bs).read()
        open(bs, "w").write("#!/bin/bash\necho 'stand-in bootstrap.sh'\n")
        code, out, calls = wizard(os.path.join(t, "wb"), "push\nbox\n22\nsettings\nnone\n\n\n\n",
                                  "--remote-repo", fresh)
        check("the wizard: bootstrap.sh ran and it still isn't set up – said, not offered blindly; stop",
              "Run its bootstrap.sh now?" in out and "stand-in bootstrap.sh" in out
              and "bootstrap.sh ran, but box still isn't set up" in out and out.count("Run its bootstrap.sh now?") == 1
              and code == 0 and "nothing changed" in out, out[-900:])
        open(bs, "w").write(real_bs)
        os.symlink(os.path.join(ROOT, ".venv"), os.path.join(fresh, ".venv"))      # as bootstrap.sh makes it
        code, out = run("push", src, "local", "--check", env="HOME=" + h3, repo=None)
        check("set up (its .venv): --check 0 for local", code == 0 and "✓ set up" in out, out[-300:])
        check("… the local player not started by itself: said", "isn't started by itself" in out
              and "--autostart" in out, out[-300:])
        if os.path.isfile(os.path.join(fresh, "setup_autostart.sh")):      # as an older PyTV there
            os.remove(os.path.join(fresh, "setup_autostart.sh"))
        code, out = run("push", src, "local", "--autostart", env="HOME=" + h3, repo=None)
        check("--autostart, an older PyTV there (no setup_autostart.sh): stops, says update it",
              code == 2 and "has no setup_autostart.sh" in out, out[-300:])
        shutil.copy(os.path.join(ROOT, "setup_autostart.sh"), fresh)          # as after an update
        code, out = run("push", src, "local", "--quality", "480", "--autostart", "--check", env="HOME=" + h3,
                        repo=None)
        lt3 = os.path.join(h3, ".local", "bin", "pytv-autostart")
        check("--autostart: set up there, in its PyTV, at the preset's quality", code == 0
              and os.path.isfile(os.path.join(h3, ".config", "autostart", "pytv.desktop"))
              and f"# repo: {fresh}" in open(lt3).read() and "PYTV_LOCAL_QUALITY=480" in open(lt3).read()
              and "isn't started by itself" not in out, out[-400:])
        for bad, why in ((["--login"], "--login with --autostart"), (["--domain", "x.example"], "--domain goes with")):
            code, out = run("push", src, "local", *bad, env="HOME=" + h3, repo=None)
            check(f"{bad[0]} alone: refused", code == 2 and why in out, out[-200:])
        code, out = run("push", src, "web", "--check", env="HOME=" + h3, repo=None)
        check("… web: 5, no web player service, says setup_server.sh", code == 5 and "setup_server.sh" in out, out[-300:])
        ss = os.path.join(fresh, "setup_server.sh")                          # a stand-in: records its arguments
        real_ss = open(ss).read() if os.path.isfile(ss) else None
        with open(ss, "w") as f:
            f.write('#!/bin/bash\nprintf "%s\\n" "$@" > "$(dirname "$0")/.server-args"\n')
        code, out = run("push", src, "web", "--server", "--domain", "tv.example.com", env="HOME=" + h3, repo=None)
        got = open(os.path.join(fresh, ".server-args")).read().split() if os.path.isfile(
            os.path.join(fresh, ".server-args")) else []
        check("--server --domain: setup_server.sh there, with the domain and its certificate (--certbot)",
              got[-3:] == ["--domain", "tv.example.com", "--certbot"], f"{got} {out[-300:]}")
        code, out = run("push", src, "web", "--server", env="HOME=" + h3, repo=None)
        got = open(os.path.join(fresh, ".server-args")).read().split()
        check("… --server alone: by its address (no --domain, no --certbot)",
              "--domain" not in got and "--certbot" not in got, f"{got}")
        if real_ss is not None:
            open(ss, "w").write(real_ss)
        os.remove(os.path.join(fresh, ".server-args"))
        # setup_server.sh: a name another nginx site has too
        sd = os.path.join(t, "sites"); os.makedirs(sd)
        open(os.path.join(sd, "vi"), "w").write("server {\n    listen 80;\n    server_name testing3.example.org "
                                                "www.testing3.example.org;\n}\n")
        has = lambda n: subprocess.run(["bash", os.path.join(ROOT, "setup_server.sh"), "--site-has-name",  # noqa: E731
                                        os.path.join(sd, "vi"), n]).returncode == 0
        check("setup_server.sh sees a name another site has (videoInterleaving's), and only that name",
              has("testing3.example.org") and has("WWW.testing3.example.org") and not has("example.org")
              and not has("tv.testing3.example.org"))
        r = subprocess.run(TOOL + ["push", "user@box", "--ssh", fake, "--movies", src, "--preset", "local", "--apply"],
                           capture_output=True, text=True, env=dict(os.environ, FAKE_ENV="HOME=" + h3, FAKE_LOG=log,
                                                                    PATH=PATH))
        check("a clone to it: into its own movies folder (found), same ids, ready", r.returncode == 0
              and ids(os.path.join(fresh, "movies")) == want and "ready: plays in step" in r.stdout,
              (r.stdout + r.stderr)[-400:])
        # the wizard, PyTV nowhere there (its home: only the ssh config): offered, picked no
        code, out, calls = wizard(os.path.join(t, "f3"), "push\nbox\n22\nweb\n\n\nnone\n\nno\n", "--remote-repo", "")
        check("the wizard: PyTV not there – offers to install it; no: nothing changed",
              code == 0 and "PyTV isn't on box. Install it there?" in out and "nothing changed" in out
              and not os.path.exists(os.path.join(home, there)), out[-400:])

        print("another disk: staged as links, moved into place; the space checked first")
        nl = os.path.join(t, "nolink")
        os.makedirs(nl)
        with open(os.path.join(nl, "sitecustomize.py"), "w") as f:     # every hard link fails, as across disks
            f.write("import errno, os\n"
                    "def _cross(*a, **k):\n    raise OSError(errno.EXDEV, 'Invalid cross-device link')\n"
                    "os.link = _cross\n")
        xd = os.path.join(t, "xd")
        os.makedirs(xd)
        shutil.rmtree(os.path.join(src, ".pytv-clone"), ignore_errors=True)    # (earlier runs' staging)
        r = subprocess.run(TOOL + ["pull", "user@box", "--preset", "web", "--ssh", fake, "--remote-repo", ROOT,
                                   "--movies", xd, "--remote-movies", src, "--apply"], capture_output=True, text=True,
                           env=dict(os.environ, PATH=PATH, PYTHONPATH=nl, FAKE_LOG=log))
        out = r.stdout + r.stderr
        check("no hard links: cloned, same ids", r.returncode == 0 and ids(xd) == want, out[-400:])
        staged = [os.path.join(dp, n) for dp, _, fs in os.walk(os.path.join(src, ".pytv-clone", "export", "pytv-copies"))
                  for n in fs]
        check("… the sending side staged them as symlinks (no copies, no space)",
              staged and all(os.path.islink(x) for x in staged), str(staged[:2]))
        web = [os.path.join(dp, n) for dp, _, fs in os.walk(os.path.join(xd, ".web")) for n in fs if n.endswith(".mp4")]
        check("… real files arrived in movies/.web", web and not any(os.path.islink(x) for x in web), str(web[:2]))
        left = [n for dp, _, fs in os.walk(os.path.join(xd, ".pytv-clone")) for n in fs if n.endswith(".mp4")]
        check("… moved out of the receiving stage, not copied (never two copies at once)", not left, str(left[:3]))
        full = os.path.join(t, "fulldisk")
        os.makedirs(full)
        with open(os.path.join(full, "df"), "w") as f:
            f.write("#!/bin/sh\nprintf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n"
                    "/dev/tiny 1000 990 10 99%% /\\n'\n")
        os.chmod(os.path.join(full, "df"), 0o755)
        r = subprocess.run(TOOL + ["pull", "user@box", "--preset", "local", "--ssh", fake, "--remote-repo", ROOT,
                                   "--movies", os.path.join(t, "fd2"), "--remote-movies", src, "--apply"],
                           capture_output=True, text=True,
                           env=dict(os.environ, PATH=full + os.pathsep + PATH, FAKE_LOG=log))
        out = r.stdout + r.stderr
        check("a full disk: stops before sending, says how much is needed", r.returncode == 2
              and "not enough space here" in out and "free some" in out, out[-300:])
        check("… nothing came", not [n for dp, _, fs in os.walk(os.path.join(t, "fd2")) for n in fs
                                     if n.endswith(".mp4")])
        r = subprocess.run(TOOL + ["push", "user@box", "--preset", "local", "--ssh", fake, "--remote-repo", ROOT,
                                   "--movies", src, "--remote-movies", os.path.join(t, "fd3")],
                           capture_output=True, text=True,
                           env=dict(os.environ, PATH=full + os.pathsep + PATH, FAKE_LOG=log))
        check("… the look says so too (push: the other machine's disk)", r.returncode == 0
              and "not enough space on user@box" in r.stdout, (r.stdout + r.stderr)[-300:])
        code, out = run("pull", os.path.join(t, "fd4"), "local")
        check("… with room, the look shows the space and it is enough", code == 0
              and re.search(r"space here: [\d.]+ GB to come, .*GB free  ✓", out) is not None, out[-400:])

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
        os.makedirs(os.path.join(t, "nobody"))
        r = subprocess.run(TOOL + ["pull", "user@box", "--ssh", fake, "--remote-repo", os.path.join(t, "nope"),
                                   "--movies", e], capture_output=True, text=True, cwd=t,
                           env=dict(os.environ, FAKE_ENV="HOME=" + os.path.join(t, "nobody"), PATH=PATH))
        check("no PyTV on the sending machine → exit 2, says so", r.returncode == 2 and "no PyTV on user@box" in r.stderr,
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
