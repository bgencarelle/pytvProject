#!/usr/bin/env python3
"""
test_machine_check.py – machine_check.py / machine_check.sh: a damaged
picture is found, the size and the sound's tolerance are chosen as they
should, the settings reach the player, the script changes nothing before
a yes.  No screen, sound or graphics chip needed (their tries are stand-ins).

    python3 utilities/test_machine_check.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
fails = 0


def check(what, ok, more=""):
    global fails
    fails += not ok
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"   {more}"))


def main() -> int:
    tmp = tempfile.mkdtemp()
    mfile = os.path.join(tmp, "cfg", "machine.json")
    os.environ["PYTV_MACHINE_FILE"] = mfile
    for k in ("PYTV_LOCAL_QUALITY", "PYTV_AUDIO_SLAVE", "PYTV_VIDEO_DECODER"):
        os.environ.pop(k, None)
    import machine_check as mc
    import numpy as np
    try:
        # the pictures: the same, and with every other line of one field moved (an old chip's damage)
        c = mc.Check(tmp)
        clip = c.clip(480, 3, True)
        a, b, bad = (os.path.join(tmp, x) for x in ("a.npz", "b.npz", "bad.npz"))
        r = c.part("decode", clip, False, 1.0, 1.0, a)
        c.part("decode", clip, True, 1.0, 1.0, b)
        check("decoded, from the exact place", r.get("frames", 0) >= 25 and int(np.load(a)["pts"][0]) == 1000, str(r))
        check("the same pictures are the same", mc.compare(a, b)["same"])
        d = dict(np.load(a))
        g = d["grid"].copy()
        g[10:, : g.shape[1] // 3] = np.roll(g[10:, : g.shape[1] // 3], 5, axis=1)
        np.savez(bad, pts=d["pts"], grid=g)
        x = mc.compare(bad, b)
        check("damaged ones aren't", not x["same"] and x["bad"] > 5, str(x))
        np.savez(bad, pts=d["pts"][::2], grid=d["grid"][::2])
        check("half of them missing: not right either", not mc.compare(bad, b)["same"])
        check("a part that fails says so", "error" in c.part("decode", "/nowhere.mp4", False, 0, 1, a))

        cs = mc.choose_size
        fast = {480: 20, 720: 9, 1080: 4}
        check("everything goes: the largest", cs(fast, 1440, 500, 0)[0] == [1080, 720, 480])
        check("too slow for 1080p", cs({**fast, 1080: 2}, 1440, 500, 0)[0][0] == 720)
        check("a small screen", cs(fast, 768, 500, 0)[0][0] == 720)
        check("a small disk", cs(fast, 1440, 30, 0) [0][0] == 720 and "GB" in cs(fast, 1440, 30, 0)[1])
        check("the videos here count as room", cs(fast, 1440, 3, 12)[0][0] == 720)
        check("nothing goes", cs({480: 1}, None, 500, 0)[0] == [])

        def sound(worst):                       # a sound output whose timing is off by *worst* ms
            return lambda tol, sl, secs: {"secs": secs, "gaps": 0, "jumps": 0 if sl == "none" or tol >= worst else 60}
        check("good sound: 2 ms", mc.sound_settings(sound(1))[0] == {"audio_tolerance_ms": 2, "audio_slave": "skew"})
        check("poor timing: loosened, not off", mc.sound_settings(sound(8))[0] == {"audio_tolerance_ms": 10, "audio_slave": "skew"})
        check("hopeless timing: off", mc.sound_settings(sound(99))[0]["audio_slave"] == "none")
        check("gaps whatever is set: left alone", mc.sound_settings(lambda t, s, n: {"secs": n, "gaps": 9, "jumps": 0})[0] == {})
        check("no sound: left alone, tried once", len(mc.sound_settings(lambda *_: {"error": "x"})[1]) == 1)

        # the settings reach the player; a variable wins; nonsense doesn't
        def cfg(**env):
            return subprocess.run([sys.executable, "-c", "import config as c; print(c.LOCAL_QUALITY, c.VIDEO_DECODER, "
                                   "c.AUDIO_SYNC_TOLERANCE_MS, c.AUDIO_SLAVE_METHOD)"], cwd=ROOT, text=True,
                                  capture_output=True, env={**os.environ, **env}).stdout.strip()
        check("no file: as always", cfg() == "source auto 2.0 skew", cfg())
        check("saved", mc.save(["quality=720", "decoder=cpu", "audio_tolerance_ms=10", "audio_slave=skew"]) == 0)
        check("the player has them", cfg() == "720 cpu 10.0 skew", cfg())
        check("a variable wins", cfg(PYTV_LOCAL_QUALITY="480") == "480 cpu 10.0 skew")
        check("nonsense isn't saved", mc.save(["quality=huge"]) == 1 and cfg() == "720 cpu 10.0 skew")
        with open(mfile, "w") as f:
            f.write("{broken")
        check("a broken file: as always", cfg() == "source auto 2.0 skew", cfg())
        os.unlink(mfile)

        # the script, with a stand-in for the check
        repo, home, envf = (os.path.join(tmp, x) for x in ("repo", "home", "environment"))
        os.makedirs(os.path.join(repo, ".venv/bin"))
        os.makedirs(os.path.join(repo, "utilities"))
        os.makedirs(home)
        shutil.copy(os.path.join(ROOT, "machine_check.sh"), repo)
        shutil.copy(os.path.join(ROOT, "utilities/menu.sh"), os.path.join(repo, "utilities"))
        fake = os.path.join(repo, ".venv/bin/python")
        with open(fake, "w") as f:
            f.write(f"""#!/bin/bash
case "$*" in
  *--out*) for o; do :; done; echo '{{"recommended": {{"quality": "720", "decoder": "auto", "audio_tolerance_ms": 10, "audio_slave": "skew"}}, "measured": {{"play": {{}}}}}}' > "$o" ;;
  *--save*) echo "$*" >> {tmp}/saved ;;
  *) exec {sys.executable} "$@" ;;
esac
""")
        os.chmod(fake, 0o755)
        bindir = os.path.join(tmp, "bin")
        os.makedirs(bindir)
        for n, body in (("sudo", 'exec "$@"'), ("parec", ":"), ("pgrep", "exit 1")):
            with open(os.path.join(bindir, n), "w") as f:
                f.write(f"#!/bin/bash\n{body}\n")
            os.chmod(os.path.join(bindir, n), 0o755)

        def script(answers):
            with open(envf, "w") as f:
                f.write("LANG=C\nGST_PLUGIN_FEATURE_RANK=vah264dec:NONE\nPYTV_AUDIO_SLAVE=none\n")
            if os.path.exists(f"{tmp}/saved"):
                os.unlink(f"{tmp}/saved")
            r = subprocess.run(["bash", os.path.join(repo, "machine_check.sh")], input=answers, text=True, capture_output=True,
                               env={**os.environ, "HOME": home, "PYTV_ENV_FILE": envf, "DISPLAY": ":9",
                                    "PATH": bindir + ":" + os.environ["PATH"]})
            return r.stdout + r.stderr, open(f"{tmp}/saved").read() if os.path.exists(f"{tmp}/saved") else "", open(envf).read()
        out, saved, env = script("yes\nyes\nyes\n")
        check("yes: saved as found", "quality=720 decoder=auto audio_tolerance_ms=10 audio_slave=skew" in saved, out + saved)
        check("… and the older settings taken out, nothing else", env == "LANG=C\n", env)
        out, saved, env = script("yes\nno\n")
        check("no: nothing changed", saved == "" and "PYTV_AUDIO_SLAVE" in env, out)
        out, saved, env = script("no\nyes\nno\n")
        check("the picture tore: the processor decodes", "decoder=cpu" in saved and "PYTV_AUDIO_SLAVE" in env, out)
        out, saved, env = script("yes\nchange\n480\ncpu\nyes\n")
        check("changed by hand", "quality=480 decoder=cpu" in saved, out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
