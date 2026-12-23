#!/usr/bin/env python3
"""
test_static_live.py – the local player's change-over drawn live (static_gl
+ static_sound) in the real TVEmulator, headless with GL: a channel change
shows snow at once (new noise each frame, at the standard's rate), its
hiss plays and stops, static_video.mp4 is never opened, and the channel
plays after it; a channel's own look is used; and the fallbacks –
PYTV_GPU_STATIC=0, or shaders that don't compile – play static_video.mp4
as before.

    python3 utilities/test_static_live.py

Each case runs in its own process (config is read at start).  Needs an
OpenGL context (EGL) and test_movies/ (utilities/make_test_media.py).
Exit code 0 = all pass.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    fails += 0 if ok else 1
    print(f"  {'ok  ' if ok else 'FAIL'} {what}" + (f"  ({detail})" if detail else ""))


def child(mode: str) -> None:
    """One run: tune, change channel at 1.5 s, quit at 4.5 s; print what happened as JSON."""
    import numpy as np
    sys.path.insert(0, ROOT)
    os.environ["PYTV_HEADLESS"] = "1"
    os.environ["PYTV_MOVIES_PATH"] = os.path.join(ROOT, "test_movies")
    if mode == "off":
        os.environ["PYTV_GPU_STATIC"] = "0"
    import config
    config.MOVIES_PATH = os.environ["PYTV_MOVIES_PATH"]
    config.HEADLESS = True
    config.HEADLESS_GL = True
    config.AUDIO_SINK = "fakesink"
    config.FULLSCREEN = False
    config.WINDOWED_SIZE = (640, 480)
    config.START_CHANNEL = 1
    if mode == "broken":
        import static_gl

        def boom(self, *a, **k):
            raise RuntimeError("0:12(3): error: (a driver that can't)")
        static_gl.GpuStatic.__init__ = boom
    import app as app_mod
    from events import EventManager
    tv = app_mod.TVEmulator()
    if mode == "own-look":
        # channel 2 with its own look: PAL, coloured – what the burst should use
        from channel_manager import normalize_transition
        tv.ch_mgr.channels[2].transition = normalize_transition({"standard": "pal", "chroma": 0.8, "sec": 1.0})
    out = {"gpu": tv.gstatic is not None, "opens": [], "frames": [], "sound": []}
    orig_open = tv.player.open

    def player_open(fp, *a, **k):
        out["opens"].append([round(time.time() - t0, 2), os.path.basename(fp)])
        return orig_open(fp, *a, **k)
    tv.player.open = player_open
    if tv.ssound is not None:
        for name in ("on", "off"):
            f = getattr(tv.ssound, name)

            def wrap(*a, _f=f, _n=name, **k):
                out["sound"].append([round(time.time() - t0, 2), _n])
                return _f(*a, **k)
            setattr(tv.ssound, name, wrap)
        if mode == "own-look":
            orig_on = tv.ssound.on

            def on_look(look, *a, **k):
                out["sound_look"] = {"standard": look["standard"], "chroma": look["chroma"]}
                return orig_on(look, *a, **k)
            tv.ssound.on = on_look
    orig_present = tv.display.present

    def present():
        px = tv.display.read_pixels()
        if px is not None:
            buf, (w, h) = px
            a = np.frombuffer(buf, np.uint8).reshape(h, w, 4)[:, :, :3].astype(np.float32)
            g = a.mean(2)
            c = np.corrcoef(g[:, :-1].ravel(), g[:, 1:].ravel())[0, 1] if g.std() > 0 else 1.0
            out["frames"].append([round(time.time() - t0, 3), tv.phase, round(float(g.std()), 1),
                                  round(float(c), 3), round(float(np.abs(a[..., 0] - a[..., 1]).mean()), 1),
                                  int(g[::37, ::41].sum())])
        orig_present()
    tv.display.present = present

    def driver():
        time.sleep(1.5)
        out["switch_at"] = round(time.time() - t0, 2)
        EventManager.post({"type": "switch_channel", "to": 2})
        time.sleep(3.0)
        out["sound_playing_end"] = bool(tv.ssound and tv.ssound.playing)
        EventManager.post({"type": "quit"})
    t0 = time.time()
    threading.Thread(target=driver, daemon=True).start()
    tv.run()
    out["min_static"] = tv.min_static
    print("JSON" + json.dumps(out))


def run(mode: str) -> dict:
    r = subprocess.run([sys.executable, "-W", "ignore", __file__, "--child", mode], capture_output=True,
                       text=True, timeout=120, cwd=ROOT)
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("JSON")), None)
    if line is None:
        print(r.stdout[-1500:], r.stderr[-1500:])
        return {}
    return json.loads(line[4:])


def main() -> int:
    print("drawn live (default)")
    d = run("default")
    check("the GPU static is on", d.get("gpu") is True)
    st = [f for f in d.get("frames", []) if f[1] == "static"]
    check("frames are drawn during the change-over", len(st) >= 10, f"{len(st)} frames")
    # (the SD raster is scaled up smoothly, as in the browser: neighbours on
    # the screen correlate ~0.75 – a video frame ~0.95+)
    snow = [f for f in st if f[2] > 25 and f[3] < 0.85]
    check("they are snow (spread, fine grain)", st and len(snow) >= 0.9 * len(st),
          f"{len(snow)}/{len(st)}; spread {st[0][2] if st else '-'}, corr {st[0][3] if st else '-'}")
    first = st[0][0] - d.get("switch_at", 0) if st else 99
    check("the first snow frame comes at once", first < 0.1, f"{first * 1000:.0f} ms after the key")
    span = st[-1][0] - st[0][0] if len(st) > 1 else 0
    fresh = len({f[5] for f in st})
    rate = (fresh - 1) / span if span else 0
    check("new noise at the standard's rate (30 a second, no standard)", 24 <= rate <= 33,
          f"{fresh} different frames in {span:.2f} s = {rate:.1f}/s")
    check("the change-over lasts the look's time", 0.6 < span + 0.05 < 1.6, f"{span:.2f} s (sec {d.get('min_static')})")
    check("static_video.mp4 never opened", not any(n == "static_video.mp4" for _, n in d.get("opens", [])),
          str(d.get("opens")))
    ons = [t for t, n in d.get("sound", []) if n == "on"]
    offs = [t for t, n in d.get("sound", []) if n == "off"]
    check("its sound starts with it", ons and abs(ons[0] - d.get("switch_at", 0)) < 0.1, str(d.get("sound")))
    check("and stops when the channel comes", offs and st and abs(offs[0] - st[-1][0]) < 0.15)
    check("then silent and paused", d.get("sound_playing_end") is False)
    after = [f for f in d.get("frames", []) if f[0] > (st[-1][0] if st else 0) + 0.3]
    check("the channel plays after it (no snow)", after and all(f[1] == "normal" for f in after)
          and sum(1 for f in after if f[3] > 0.85 or f[2] < 25) >= 0.9 * len(after),
          f"{len(after)} frames, corr {min(f[3] for f in after) if after else '-'}–{max(f[3] for f in after) if after else '-'}")

    print("a channel's own look (PAL, colour)")
    d = run("own-look")
    st = [f for f in d.get("frames", []) if f[1] == "static"]
    check("its sound gets the look", d.get("sound_look") == {"standard": "pal", "chroma": 0.8}, str(d.get("sound_look")))
    check("the snow is coloured", st and np_mean([f[4] for f in st]) > 15,
          f"|R-G| {np_mean([f[4] for f in st]):.1f}" if st else "")
    span = st[-1][0] - st[0][0] if len(st) > 1 else 0
    fresh = len({f[5] for f in st})
    check("PAL: 25 new frames a second", span and 21 <= (fresh - 1) / span <= 28,
          f"{(fresh - 1) / span:.1f}/s" if span else "")
    check("its own time (1 s)", d.get("min_static") == 1.0)

    for mode, what in (("off", "PYTV_GPU_STATIC=0"), ("broken", "shaders that don't compile")):
        print(f"fallback: {what}")
        d = run(mode)
        check("no GPU static", d.get("gpu") is False)
        check("static_video.mp4 is played", any(n == "static_video.mp4" for _, n in d.get("opens", [])),
              str(d.get("opens")))
        check("no generated sound", not d.get("sound"))
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


def np_mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--child":
        child(sys.argv[2])
    else:
        sys.exit(main())
