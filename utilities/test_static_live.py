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
import math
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
    window = mode == "old-gl"             # (test_old_gl.py: in a window, on old graphics)
    os.environ["PYTV_HEADLESS"] = "" if window else "1"
    os.environ["PYTV_MOVIES_PATH"] = os.environ.get("PYTV_TEST_MOVIES") or os.path.join(ROOT, "test_movies")
    if mode == "off":
        os.environ["PYTV_GPU_STATIC"] = "0"
    import config
    config.MOVIES_PATH = os.environ["PYTV_MOVIES_PATH"]
    config.HEADLESS = not window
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
    from channel_manager import normalize_transition
    if mode == "own-look":
        # channel 2 with its own look: PAL, coloured – what the burst should use
        tv.ch_mgr.channels[2].transition = normalize_transition({"standard": "pal", "chroma": 0.8, "sec": 1.4})
    if mode == "fade":
        tv.ch_mgr.channels[2].transition = normalize_transition({"type": "fade", "sec": 0.5, "fade_in": 0.8})
    if mode in ("default", "default2"):
        # the site's look as it is set up here: 1.2 s, fades 0.5 s
        tv.ch_mgr.channels[2].transition = normalize_transition({"sec": 1.2, "audio_fade": 0.5})
    out = {"gpu": tv.gstatic is not None, "opens": [], "frames": [], "sound": [], "loads": [],
           "pos_err": [], "tune": [], "model": None}
    VP = app_mod.VideoPlayer
    orig_open, orig_load, orig_poll = VP.open, VP.load, VP.poll

    def player_open(self, fp, *a, **k):
        out["opens"].append([round(time.time() - t0, 2), os.path.basename(fp)])
        return orig_open(self, fp, *a, **k)

    def player_load(self, fp, start, at, *a, **k):
        out["loads"].append([round(time.time() - t0, 2), os.path.basename(fp), round(at - t0, 2),
                             self is not tv.player])
        return orig_load(self, fp, start, at, *a, **k)

    def poll(self):
        new = orig_poll(self)
        # after the change: the picture's place against the schedule's
        if self is tv.player and tv.phase == "normal" and tv.curr_ch == 2 and self.path \
                and not self.loading and self.frame is not None and time.time() - t0 > 1.6:
            p_, off = tv._path_off(2, time.time())
            if os.path.basename(p_) == os.path.basename(self.path):
                out["pos_err"].append(round((self.get_position_sec() - off) * 1000, 1))
        return new
    VP.open, VP.load, VP.poll = player_open, player_load, poll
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
                                  int(g[::37, ::41].sum()), round(float(g.mean()), 1)])
        t_ = tv._tune
        if t_ is not None:
            m_, s_ = t_["model"], t_["s"]
            if out["model"] is None:
                out["model"] = {"fade_out": m_.fade_out, "fade_in": m_.fade_in, "loud": m_.loud,
                                "t0": round(t_["t0"] - t0, 3)}
            vol = lambda p_: round(p_.player.get_property("volume"), 4) if p_ is not None and p_.path else 0.0
            out["tune"].append([round(time.time() - t0, 3), round(s_["old_vol"], 4), round(s_["hiss"], 4),
                                round(s_["new_vol"], 4), round(s_["snow"], 4), s_["new_picture"],
                                round(s_["chroma"], 3), vol(t_["old"]), vol(t_["new"]),
                                sum(1 for p_ in (tv.player, tv._spare) if p_ is not None and p_.path),
                                round(s_["picture"], 4)])
        orig_present()
    tv.display.present = present

    def driver():
        time.sleep(1.5)
        # a moment when channel 2 will be on a video, not a (still) pause card,
        # when the change-over ends
        sec = tv._look_for(2)["sec"]
        for _ in range(1500):
            now = time.time()
            if all(tv._path_off(2, now + sec + d)[0] not in (app_mod.PAUSE_SENTINEL, None)
                   for d in (-1.0, -0.7, -0.3, 0.0, 0.5, 1.0, 1.5, 2.0, 2.5)) and \
                    all(tv._path_off(1, now + d)[0] not in (app_mod.PAUSE_SENTINEL, None)
                        for d in (-0.5, -0.2, 0.0, 0.3, 0.7)):   # and the one left on a video too
                break
            time.sleep(0.02)
        out["switch_at"] = round(time.time() - t0, 2)
        out["at_key"] = [tv.curr_path and os.path.basename(str(tv.curr_path)), bool(tv.player.path),
                         tv.player.frame is not None, tv.phase]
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
    print("tuned in, as a receiver (the site's look: 1.2 s, fades 0.5 s)")
    d = run("default")
    check("the GPU static is on", d.get("gpu") is True)
    sw = d.get("switch_at", 0)
    fr = d.get("frames", [])
    st = [f for f in fr if f[1] == "static"]
    tl = d.get("tune", [])
    check("it is tuned in (the model ran)", len(tl) >= 20, f"{len(tl)} frames")
    first = st[0][0] - sw if st else 99
    check("the change starts at once", first < 0.1, f"{first * 1000:.0f} ms after the key")
    pic = lambda f: f[3] > 0.9                                   # a picture's neighbours correlate
    snowy = lambda f: f[2] > 25 and f[3] < 0.85
    at_key = [f for f in st if f[0] < sw + 0.1]
    mid = [f for f in st if any(abs(f[0] - t[0]) < 0.001 and t[4] > 0.97 for t in tl)]
    check("at the key the old picture is still there", at_key and all(pic(f) for f in at_key),
          f"{len(at_key)} frames, corr {[f[3] for f in at_key]}")
    check("between the stations: snow", mid and sum(map(snowy, mid)) >= 0.8 * len(mid),
          f"{sum(map(snowy, mid))}/{len(mid)}")
    ov = [(t[0] - sw, t[7]) for t in tl]
    gone = next((t for t, v in ov if v < 0.03 * max(1e-6, ov[0][1])), None) if ov else None
    check("the old station's sound fades out over about the fade (0.5 s)", gone is not None and 0.4 < gone < 0.7,
          f"under 3 % at {gone if gone is None else round(gone, 3)} s; at the key {ov[0][1] if ov else '-'}")
    mono = all(b[1] <= a[1] + 1e-3 for a, b in zip(ov, ov[1:]) if a[1] > 0)
    check("smoothly (never louder again)", mono)
    hp = max((t[2] for t in tl), default=0)
    check("the hiss comes up between the stations", hp > 0.85, f"peak {hp:.2f} of the look's level")
    loud = (d.get("model") or {}).get("loud", 1.0)
    heard = next((t[0] for t in tl if t[3] > 0.5 * loud), None)
    seen = next((t[0] for t in tl if t[5] and t[10] > 0.5), None)
    check("the new station is heard before it is seen (by a little)", heard and seen and 0.05 < seen - heard < 0.3,
          f"lead {(seen - heard) * 1000:.0f} ms" if heard and seen else f"{heard} {seen}")
    nv = [t[8] for t in tl if t[5]]
    check("its sound is the model's, on the new player",
          nv and abs(max(nv) - max(t[3] for t in tl)) < 0.02, f"{max(nv) if nv else '-'}")
    col = next((t[0] for t in tl if t[5] and t[6] > 0.5), None)
    check("colour comes last", col and seen and col > seen,
          f"colour {col and round(col - sw, 3)} s, picture {seen and round(seen - sw, 3)} s")
    two = [t for t in tl if t[9] == 2]
    end_one = [t[9] for t in tl[-5:]]
    check("both players play only while the old one fades", two and max(t[0] for t in two) - sw < 0.9
          and all(n == 1 for n in end_one), f"two until {max(t[0] for t in two) - sw:.2f} s" if two else "never two")
    span = st[-1][0] - st[0][0] if len(st) > 1 else 0
    check("the change-over takes about the look's time", 1.0 < span < 1.7, f"{span:.2f} s (look 1.2 s)")
    ld = d.get("loads", [])
    check("the next channel loads in the second player, aimed at its station's arrival",
          len(ld) == 1 and ld[0][3] and sw + 0.2 < ld[0][2] < sw + 1.2, str(ld))
    pe = sorted(d.get("pos_err", []))
    check("and plays from the right moment", pe and abs(pe[len(pe) // 2]) < 15,
          f"position vs schedule: median {pe[len(pe) // 2] if pe else '-'} ms, {len(pe)} samples")
    near = [f[0] for f in fr if sw - 0.2 < f[0] < sw + 2.0]
    gap = max((b - a for a, b in zip(near, near[1:])), default=9)
    check("no freeze across the change (longest gap between frames)", gap < 0.1, f"{gap * 1000:.0f} ms")
    check("static_video.mp4 never opened", not any(n == "static_video.mp4" for _, n in d.get("opens", [])),
          str(d.get("opens")))
    ons = [t for t, n in d.get("sound", []) if n == "on"]
    check("the hiss's sound starts with it", ons and abs(ons[0] - sw) < 0.1, str(d.get("sound")))
    check("then silent and paused", d.get("sound_playing_end") is False)
    after = [f for f in fr if f[0] > (st[-1][0] if st else 0) + 0.3]
    check("the channel plays after it (no snow)", after and all(f[1] == "normal" for f in after)
          and sum(1 for f in after if f[3] > 0.85 or f[2] < 25) >= 0.9 * len(after),
          f"{len(after)} frames")
    d2 = run("default2")
    m1, m2 = d.get("model") or {}, d2.get("model") or {}
    keys = ("fade_out", "fade_in", "loud")
    check("every change its own (two changes differ, a little)",
          m1 and m2 and all(m1[k] != m2[k] for k in keys)
          and all(0.45 <= m[k] <= 0.55 for m in (m1, m2) for k in ("fade_out", "fade_in"))
          and all(-1.21 <= 20 * math.log10(m["loud"]) <= 0.0 for m in (m1, m2)),
          f"{ {k: round(m1.get(k, 0), 3) for k in keys} } vs { {k: round(m2.get(k, 0), 3) for k in keys} }")

    print("a channel's own look (PAL, colour)")
    d = run("own-look")
    st = [f for f in d.get("frames", []) if f[1] == "static"]
    check("its sound gets the look", d.get("sound_look") == {"standard": "pal", "chroma": 0.8}, str(d.get("sound_look")))
    sn = [f for f in st if any(abs(f[0] - t[0]) < 0.001 and t[4] > 0.97 for t in d.get("tune", []))]
    check("the snow is coloured", sn and np_mean([f[4] for f in sn]) > 15,
          f"|R-G| {np_mean([f[4] for f in sn]):.1f} ({len(sn)} frames of snow)" if sn else "no snow frames")
    check("its own time (1.4 s)", d.get("min_static") == 1.4)

    print("a \"fade\" look (0.5 s black, 0.8 s fade in)")
    d = run("fade")
    fr = d.get("frames", [])
    blk = [f for f in fr if f[1] == "static"]
    check("black during the change-over", blk and max(f[6] for f in blk) < 1.0,
          f"brightest {max(f[6] for f in blk) if blk else '-'}")
    end = blk[-1][0] if blk else 0
    up = [f for f in fr if f[1] == "normal" and end < f[0] < end + 2.0]
    full = np._median([f[6] for f in up if f[0] > end + 1.2]) if up else 0
    early = [f[6] for f in up if f[0] < end + 0.25]
    mid = [f[6] for f in up if end + 0.3 < f[0] < end + 0.55]
    check("the picture fades in (dim, half, full)", early and mid and full and max(early) < 0.45 * full
          and 0.25 * full < np_mean(mid) < 0.85 * full,
          f"{np_mean(early):.0f} → {np_mean(mid):.0f} → {full:.0f}" if early and mid else str(len(up)))
    check("no snow, no hiss", not d.get("sound") or all(n == "off" for _, n in d["sound"]), str(d.get("sound")))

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


class np:                                      # (no numpy in the parent)
    @staticmethod
    def _median(xs):
        xs = sorted(xs)
        return xs[len(xs) // 2] if xs else 0.0


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--child":
        child(sys.argv[2])
    else:
        sys.exit(main())
