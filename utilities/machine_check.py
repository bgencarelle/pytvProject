#!/usr/bin/env python3
"""
machine_check.py – what suits this machine best?  Tried out, not looked up:
some old graphics chips say they can decode video and damage it.
machine_check.sh runs it and asks before anything is saved.

  decoder  the same videos decoded as the player would and by the processor
           alone, the pictures compared (H.264 decoding is exact: they must
           be the same)
  size     test videos of every size decoded as fast as it goes; the largest
           with power to spare is then really played, on the screen
  sound    a quiet low tone through the player; the skips in what comes out
           (the output's own monitor, no microphone).  Skips: the tolerance
           (AUDIO_SYNC_TOLERANCE_MS) is loosened until there are none
  clock    chrony in step?
  disk     room for the videos of that size?

    .venv/bin/python utilities/machine_check.py [--out FILE.json] [--no-screen] [--no-sound]
    .venv/bin/python utilities/machine_check.py --save quality=720 decoder=cpu …

Every try runs in a process of its own (a driver may crash or hang), without
this machine's settings, so it finds the same whatever is set already.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))

# height: (width, kbit/s of the test video, about how many GB all videos are)
SIZES = {480: (640, 1200, 7), 720: (960, 2000, 12), 1080: (1440, 8700, 70)}
SPARE = 3.0                     # times as fast as it plays: a change-over decodes two at once
TOLERANCES = (2, 5, 10, 20, 40)
SETTINGS = ("GST_PLUGIN_FEATURE_RANK", "PYTV_AUDIO_SLAVE", "PYTV_AUDIO_TOLERANCE_MS", "PYTV_LOCAL_QUALITY",
            "PYTV_VIDEO_DECODER", "PULSE_LATENCY_MSEC", "PYTV_HEADLESS")


# ── the tries, each in its own process ────────────────────────────────────
def try_decode(clip: str, cpu: bool, start: float, secs: float, out: str) -> dict:
    """Decode *clip* from *start* as the player does (playbin, an exact
    seek, I420), as fast as it goes.  → who decoded, how fast; a grid of
    points of every frame goes to *out*."""
    import gi
    gi.require_version("Gst", "1.0")
    gi.require_version("GstVideo", "1.0")
    from gi.repository import Gst, GstVideo
    import numpy as np
    import video_player as vpm
    Gst.init(None)
    if cpu:
        vpm.no_hardware_decoders()
    play, names = Gst.ElementFactory.make("playbin", None), []

    def added(_bin, _sub, el):
        f = el.get_factory()
        k = (f.get_metadata("klass") or "") if f else ""
        if "Decoder" in k and "Video" in k and not isinstance(el, Gst.Bin):
            names.append((f.get_name(), "Hardware" in k or f.get_name().startswith("vaapi")))
    play.connect("deep-element-added", added)
    play.set_property("flags", vpm._FLAG_VIDEO | vpm._FLAG_NATIVE_VIDEO)
    vbin = Gst.parse_bin_from_description(
        "videoconvert n-threads=%d name=c ! video/x-raw,format=I420 ! appsink name=s sync=false max-buffers=8"
        % (os.cpu_count() or 1), True)
    play.set_property("video-sink", vbin)
    sink = vbin.get_by_name("s")
    play.set_property("uri", Gst.filename_to_uri(os.path.abspath(clip)))

    def ready():
        m = play.get_bus().timed_pop_filtered(20 * Gst.SECOND, Gst.MessageType.ASYNC_DONE | Gst.MessageType.ERROR)
        if m is None or m.type == Gst.MessageType.ERROR:
            raise RuntimeError(m.parse_error()[0].message if m else "nothing came within 20 s")
    play.set_state(Gst.State.PAUSED)
    ready()
    play.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE, int(start * Gst.SECOND))
    ready()
    play.set_state(Gst.State.PLAYING)
    pts, grids, t0, c0 = [], [], None, 0.0
    while True:
        smp = sink.emit("try-pull-sample", 10 * Gst.SECOND)
        if smp is None:
            if not sink.get_property("eos"):
                raise RuntimeError("the pictures stopped coming")
            break
        buf, info = smp.get_buffer(), GstVideo.VideoInfo.new_from_caps(smp.get_caps())
        t = smp.get_segment().to_stream_time(Gst.Format.TIME, buf.pts) / Gst.SECOND
        if t > start + secs:
            break
        ok, mi = buf.map(Gst.MapFlags.READ)
        if not ok:
            raise RuntimeError("a picture can't be read")
        a = np.frombuffer(mi.data, np.uint8)
        g = []
        for i in range(3):
            w = info.width if i == 0 else (info.width + 1) // 2
            h = info.height if i == 0 else (info.height + 1) // 2
            pl = a[info.offset[i]: info.offset[i] + info.stride[i] * h].reshape(h, info.stride[i])
            g.append(pl[::7, :w:8].ravel())          # an odd step: both fields of an interlaced picture
        grids.append(np.concatenate(g))
        buf.unmap(mi)
        pts.append(round(t * 1000))
        if t0 is None:                               # the first ones were waiting already
            t0, c0 = time.monotonic(), time.process_time()
    took, cpu_s = time.monotonic() - (t0 or 0), time.process_time() - c0
    play.set_state(Gst.State.NULL)
    if len(pts) < 10:
        raise RuntimeError("hardly any pictures came")
    np.savez(out, pts=np.array(pts), grid=np.array(grids))
    media = (pts[-1] - pts[0]) / 1000
    return {"decoder": names[-1][0] if names else "?", "hardware": any(h for _, h in names), "frames": len(pts),
            "speed": round(media / max(took, 1e-3), 2), "cpu": round(cpu_s / media / (os.cpu_count() or 1), 3)}


def compare(a: str, b: str) -> dict:
    """Two try_decode outputs: how many of *b*'s pictures *a* lacks or has wrong."""
    import numpy as np
    A, B = np.load(a), np.load(b)
    have = {int(p): g for p, g in zip(A["pts"], A["grid"])}
    bad = lack = 0
    worst = 0.0
    for p, g in zip(B["pts"], B["grid"]):
        h = next((have[int(p) + d] for d in (0, -1, 1) if int(p) + d in have), None)
        if h is None:
            lack += 1
        elif h.shape != g.shape:
            bad, worst = bad + 1, 255.0
        else:
            d = np.abs(h.astype(int) - g.astype(int))
            worst = max(worst, float(d.mean()))
            bad += bool(d.mean() > 2 or (d > 16).mean() > 0.01)
    n = len(B["pts"])
    return {"frames": n, "bad": bad, "missing": lack, "worst": round(worst, 1), "same": bad == 0 and lack <= n * 0.05}


def try_screen() -> dict:
    import config
    from display import Display
    d = Display(True, config.WINDOWED_SIZE)
    r = {"w": d.full[0], "h": d.full[1], "gpu": str(d.ctx.info.get("GL_RENDERER", "?")).split(" (")[0]}
    d.close()
    return r


def try_play(clip: str, cpu: bool, secs: float) -> dict:
    """Play *clip* on the screen with the player's own parts."""
    import config
    config.VIDEO_DECODER = "cpu" if cpu else "auto"
    from display import Display, FrameClock
    from video_player import VideoPlayer
    d, vp, clock = Display(True, config.WINDOWED_SIZE), VideoPlayer(), FrameClock()
    if not vp.open(clip, 0.0):
        raise RuntimeError("the test video doesn't open")
    t0 = c0 = None
    shown, late, stopped = 0, [], False
    end = time.time() + secs + 5
    while time.time() < end:
        if any(k in ("escape", "q", "quit") for k in d.keys()):
            stopped = True
            break
        new = vp.poll()
        d.begin()
        d.draw_video(vp.frame)
        d.present()
        now = time.monotonic()
        if t0 is None and vp.get_position_sec() > 1.0:
            t0, c0, end = now, time.process_time(), time.time() + secs
        elif t0 is not None:
            shown += new
            late.append(now)
        clock.tick(config.FPS)
    span = (late[-1] - t0) if late else 0
    cpu_s = time.process_time() - (c0 or 0)
    vp.close()
    d.close()
    gaps = sorted(b - a for a, b in zip(late, late[1:]))
    return {"stopped": stopped, "shown": round(shown / max(1.0, span * config.VIDEO_FPS), 3),
            "gap_ms": round(gaps[int(len(gaps) * 0.99)] * 1000, 1) if gaps else None,
            "cpu": round(cpu_s / max(span, 1e-3) / (os.cpu_count() or 1), 3)}


def try_sound(clip: str, tol: float, slave: str, secs: float) -> dict:
    """The tone through the player: the skips and gaps in what comes out."""
    import config
    config.AUDIO_SYNC_TOLERANCE_MS, config.AUDIO_SLAVE_METHOD = tol, slave
    from audio_drift_sim import RATE, analyse
    from video_player import VideoPlayer
    raw = tempfile.NamedTemporaryFile(suffix=".raw")
    vp = VideoPlayer()
    vp.set_volume(0.4)
    rec = subprocess.Popen(["parec", "--device=@DEFAULT_MONITOR@", "--format=s16le", "--channels=1", f"--rate={RATE}",
                            "--raw", "--latency-msec=20"], stdout=raw, stderr=subprocess.PIPE)
    try:
        time.sleep(0.5)
        if not vp.open(clip, 0.0):
            raise RuntimeError("the tone doesn't open")
        end = time.time() + config.AUDIO_SETTLE_S + secs + 2.5
        while time.time() < end:
            vp.poll()
            time.sleep(0.02)
        sinks = [s.get_factory().get_name() for s in vp._asinks]
        vp.close()
    finally:
        rec.terminate()
        err = rec.communicate()[1].decode(errors="replace").strip()
    data = open(raw.name, "rb").read()
    import numpy as np
    x = np.frombuffer(data[: len(data) // 2 * 2], np.int16)
    if len(x) < RATE or np.abs(x).max() < 30:
        raise RuntimeError(err or "no sound came out")
    r = analyse(data, skip_s=config.AUDIO_SETTLE_S + 0.5, tail_s=1.0)
    if "error" in r:
        raise RuntimeError(r["error"])
    return {"secs": r["secs"], "jumps": len(r["jumps"]), "gaps": len(r["dropouts"]),
            "worst_ms": max((abs(j[1]) for j in r["jumps"]), default=0), "sink": sinks[-1] if sinks else "?"}


# ── the check ─────────────────────────────────────────────────────────────
class Check:
    def __init__(self, tmp: str):
        self.tmp = tmp
        self.env = {k: v for k, v in os.environ.items() if k not in SETTINGS}
        # a list of GStreamer's parts of its own: the usual one may remember
        # decoders switched off by GST_PLUGIN_FEATURE_RANK
        self.env.update(PYTV_MACHINE_FILE=os.devnull, GST_REGISTRY=os.path.join(tmp, "registry.bin"))

    def part(self, name: str, *args, timeout: float = 90) -> dict:
        try:
            r = subprocess.run([sys.executable, os.path.abspath(__file__), "--part", name, json.dumps(args)],
                               env=self.env, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"error": "it hung"}
        for line in reversed(r.stdout.splitlines()):
            if line.startswith("RESULT "):
                return json.loads(line[7:])
        return {"error": f"it crashed ({r.returncode})", "log": (r.stderr or "")[-600:]}

    def clip(self, h: int, secs: float, noisy: bool) -> str:
        """A moving test picture; *noisy*: as hard to decode as a real video."""
        fp = os.path.join(self.tmp, f"{h}-{'noisy' if noisy else 'plain'}.mp4")
        if os.path.exists(fp):
            return fp
        w, kbps, _ = SIZES[h]
        bar = f"color=white:s={max(8, w // 40)}x{h}:r=25[b];testsrc2=s={w}x{h}:r=25[p];[p][b]overlay=x='mod(t*{w // 4},{w})'"
        bar += ",noise=alls=10:allf=t" if noisy else ""
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_complex", bar + ",format=yuv420p", "-t", str(secs),
                        "-c:v", "libx264", "-preset", "veryfast", "-bf", "2", "-crf", "20", "-maxrate", f"{kbps}k",
                        "-bufsize", f"{2 * kbps}k", "-g", "25", "-sc_threshold", "0", "-color_primaries", "bt709",
                        "-color_trc", "bt709", "-colorspace", "bt709", "-movflags", "+faststart", fp], check=True)
        return fp


def own_videos(movies: str, n: int = 2) -> list[str]:
    """A few of this machine's own videos (its copies first)."""
    found = []
    for top in (os.path.join(movies, ".web"), movies):
        for d, dirs, files in os.walk(top, followlinks=top == movies):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            found += [os.path.join(d, f) for f in sorted(files) if f.lower().endswith((".mp4", ".mov"))
                      and not f.startswith(".") and os.path.getsize(os.path.join(d, f)) > 1_000_000]
            if len(found) > 200:
                break
        if found:
            break
    return [found[i * (len(found) - 1) // max(1, n - 1)] for i in range(min(n, len(found)))]


def fits(h: int, free_gb: float, here_gb: float) -> bool:
    return free_gb + here_gb > SIZES[h][2] + 1


def choose_size(speeds: dict, screen_h: int | None, free_gb: float, here_gb: float) -> tuple[list[int], str]:
    """The sizes worth playing, the best first, and why not a larger one."""
    good, why = [], ""
    for h in sorted(SIZES):
        if screen_h and h > screen_h and h != min(SIZES):
            why = f"the screen has {screen_h} lines"
        elif speeds.get(h, 0) < SPARE:
            why = f"{h}p: too little power to spare"
        elif not fits(h, free_gb, here_gb):
            why = f"{h}p: about {SIZES[h][2]} GB, too much for the disk"
        else:
            good.append(h)
            continue
        break
    return good[::-1], why


def steady(r: dict) -> bool:
    """No gaps, and no more skips than an ordinary drift of the sound chip makes."""
    return "error" not in r and r["gaps"] == 0 and r["jumps"] <= math.ceil(r["secs"] / 10)


def sound_settings(sound) -> tuple[dict, list]:
    """The tightest tolerance without skips; *sound(tol, slave, secs)* tries one."""
    tries = []

    def go(tol, slave, secs):
        r = dict(sound(tol, slave, secs), tol=tol, slave=slave)
        tries.append(r)
        return r
    for tol in TOLERANCES:
        r = go(tol, "skew", 10)
        if "error" in r:
            return {}, tries
        if steady(r) and steady(go(tol, "skew", 25)):
            return {"audio_tolerance_ms": tol, "audio_slave": "skew"}, tries
    if steady(go(TOLERANCES[-1], "none", 25)):
        return {"audio_tolerance_ms": 2, "audio_slave": "none"}, tries
    return {}, tries


def check(a) -> dict:
    import config
    movies = os.path.realpath(a.movies or os.path.join(ROOT, config.MOVIES_PATH))
    say = lambda s: print(s, flush=True)                            # noqa: E731
    rec, res, lines = {}, {}, []
    tmp = tempfile.mkdtemp(prefix="pytv-check-")
    try:
        c = Check(tmp)
        scr = {"error": "left out"} if a.no_screen else c.part("screen", timeout=40)
        res["screen"] = scr
        cores = os.cpu_count() or 1
        lines.append(("Machine", (f"{scr['w']}×{scr['h']} screen, " if "w" in scr else "") + f"{cores} cores"
                      + (f", {scr['gpu']}" if "gpu" in scr else "")))
        top = [h for h in SIZES if "h" not in scr or h <= scr["h"]] or [min(SIZES)]

        say("· the test videos are made")
        clips = {h: c.clip(h, 6, True) for h in top}

        say("· the graphics chip's pictures against the processor's")
        tests = [(clips[720 if 720 in clips else min(clips)], 1.0)] + [(v, 5.0) for v in own_videos(movies)]
        cpu, dec = False, []
        for i, (v, start) in enumerate(tests):
            fa, fb = os.path.join(tmp, f"a{i}.npz"), os.path.join(tmp, f"b{i}.npz")
            r = c.part("decode", v, False, start, 4.0, fa)
            if "error" not in r and not r["hardware"]:
                dec.append(r)
                break                                                # the processor decodes anyway
            s = c.part("decode", v, True, start, 4.0, fb)
            if "error" in s:
                dec.append({"processor": s})                         # not a video to judge by
                continue
            r["compare"] = {"same": False} if "error" in r else compare(fa, fb)
            dec.append(r)
            if not r["compare"]["same"]:
                cpu = True
                break
        res["decode"] = dec
        chip = next((d.get("decoder") for d in dec if d.get("hardware")), None)
        rec["decoder"] = "cpu" if cpu else "auto"
        lines.append(("Video", "by the processor (the graphics chip's pictures are damaged)" if cpu else
                      f"by the graphics chip ({chip}): its pictures are right" if chip else "by the processor"))

        say("· how fast each size goes")
        speeds = {}
        for h in top:
            r = c.part("decode", clips[h], cpu, 0.0, 6.0, os.path.join(tmp, "s.npz"))
            res.setdefault("speed", {})[h] = r
            speeds[h] = r.get("speed", 0)
        here = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(movies) for f in fs
                   if os.path.isfile(os.path.join(d, f)) and not os.path.islink(os.path.join(d, f))) / 1e9
        free = shutil.disk_usage(movies if os.path.isdir(movies) else ROOT).free / 1e9
        good, why = choose_size(speeds, scr.get("h"), free, here)
        lines.append(("Speed", ", ".join(f"{h}p {speeds[h]:.1f}×" for h in top) + f" (needs {SPARE:g}×)"))
        if "w" in scr and good:
            say("· a moving test picture, 8 seconds, on the screen: does it tear or break up?")
            time.sleep(2)
            for h in list(good):
                r = c.part("play", c.clip(h, 14, False), cpu, 8.0)
                res.setdefault("play", {})[h] = r
                if "error" in r or (not r["stopped"] and r["shown"] < 0.96):
                    good.remove(h)
                    why = f"{h}p: " + (r.get("error") or f"only {r['shown'] * 100:.0f} % of the pictures were shown")
                    continue
                lines.append(("Playing", f"{h}p: " + ("stopped by hand" if r["stopped"] else
                              f"{min(1, r['shown']) * 100:.0f} % of the pictures shown, processor {r['cpu'] * 100:.0f} %")))
                break
        q = good[0] if good else min(SIZES)
        rec["quality"] = str(q)
        lines.append(("Best size", f"{q}p" + (f"  (not larger – {why})" if good and why else "") +
                      ("" if good else f"  ⚠ but: {why}")))

        if not a.no_sound:
            if not shutil.which("parec"):
                lines.append(("Sound", "⚠ not tried: sudo apt install pulseaudio-utils"))
            else:
                say("· the sound: a low tone, up to two minutes")
                from audio_drift_sim import tone_clip
                tone = os.path.join(tmp, "tone.mp4")
                tone_clip(tone, 40)
                got, tries = sound_settings(lambda tol, sl, secs: c.part("sound", tone, tol, sl, secs))
                res["sound"], first = tries, tries[0]
                rec.update(got)
                if "error" in tries[-1]:
                    t = f"⚠ not tried: {tries[-1]['error']}"
                elif not got:
                    t = "⚠ it stutters whatever the timing – something else is wrong; left as it was"
                elif got["audio_slave"] == "none":
                    t = "timing corrections off (it skipped at every tolerance)"
                elif got["audio_tolerance_ms"] == TOLERANCES[0]:
                    t = f"clean, in step within {TOLERANCES[0]} ms"
                else:
                    t = f"in step within {got['audio_tolerance_ms']} ms ({first['jumps']} skips in {first['secs']:.0f} s at {first['tol']} ms)"
                lines.append(("Sound", t))
        import chrony_status
        ch = res["clock"] = chrony_status.tracking()
        lines.append(("Clock", "in step" if ch.get("synced") and abs(ch.get("offset_ms", 0)) < 20 else
                      "⚠ not in step with internet time (chronyc tracking)" if ch.get("available") else "⚠ chrony isn't running"))
        lines.append(("Disk", f"{free:.0f} GB free; the {q}p videos are about {SIZES[q][2]} GB"
                      + (f", {here:.0f} GB of videos are here" if here >= 1 else "")
                      + ("" if fits(q, free, here) else "  ⚠ too little")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    for k, v in lines:
        print(f"  {k + ':':<11}{v}")
    print()
    return {"recommended": rec, "measured": res, "summary": lines, "made": int(time.time())}


def save(pairs: list[str]) -> int:
    """Into this machine's file (config.MACHINE_FILE), what is there kept."""
    import config
    new = dict(p.split("=", 1) for p in pairs)
    if "audio_tolerance_ms" in new:
        new["audio_tolerance_ms"] = float(new["audio_tolerance_ms"])
    d = dict(config._machine_settings(config.MACHINE_FILE), **new)
    os.makedirs(os.path.dirname(config.MACHINE_FILE), exist_ok=True)
    tmp = config.MACHINE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    if config._machine_settings(tmp) != d:
        os.unlink(tmp)
        print("⚠ not settings the player knows – nothing saved")
        return 1
    os.replace(tmp, config.MACHINE_FILE)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="What suits this machine best?")
    ap.add_argument("--movies", help="the movies folder (default: this copy's)")
    ap.add_argument("--out", help="all that was measured, as JSON")
    ap.add_argument("--no-screen", action="store_true")
    ap.add_argument("--no-sound", action="store_true")
    ap.add_argument("--save", nargs="+", metavar="KEY=VALUE")
    ap.add_argument("--part", nargs=2, help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.save:
        return save(a.save)
    if a.part:
        parts = {"decode": try_decode, "screen": try_screen, "play": try_play, "sound": try_sound}
        try:
            r = parts[a.part[0]](*json.loads(a.part[1]))
        except Exception as e:                       # noqa: BLE001
            r = {"error": str(e) or type(e).__name__}
        print("\nRESULT " + json.dumps(r), flush=True)
        os._exit(0)                                  # a driver may hang on the way out
    r = check(a)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(r, f, indent=1, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
