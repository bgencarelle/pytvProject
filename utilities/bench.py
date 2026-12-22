#!/usr/bin/env python3
"""
bench.py – headless PyTV benchmark (works on servers / VPS, no display or
sound card needed).

Runs the real TVEmulator off-screen for a fixed time, changes channel at a
fixed interval, and reports:

  cpu      process CPU (all threads) as % of ONE core, and per allowed core
  fps      screen updates per second
  draw     main-thread time per render_frame() call (p50 / p95 / max ms)
  switch   time the main loop is blocked in player.open() (p50 / max ms)
  drift    playback position vs. where the scheduler says it should be
           (median / p95 |drift| ms) – the sync the whole project rests on
  frame    the frame actually flipped to the screen vs. the frame the
           schedule says is due at that instant (median / p95 |err| ms;
           needs the newer player with poll(), else omitted)
  rss      peak memory

It only touches TVEmulator, EventManager and config, so it can also measure
older revisions:  --repo /path/to/other/checkout

    python3 utilities/bench.py                                # defaults
    python3 utilities/bench.py --cores 1 --size 1920x1080 --seconds 60
    python3 utilities/bench.py --overlay --json out.json --label new
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import statistics
import sys
import threading
import time


def pct(xs, q):
    if not xs:
        return float("nan")
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q / 100 * len(xs)))]


def main() -> None:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=here, help="PyTV checkout to benchmark")
    ap.add_argument("--movies", default=os.path.join(here, "test_movies"),
                    help="movies folder (make one with utilities/make_test_media.py)")
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--size", default="1920x1080", help="render size WxH")
    ap.add_argument("--switch-every", type=float, default=6.0,
                    help="seconds between channel changes (0 = never)")
    ap.add_argument("--channel", type=int, default=1, help="start channel")
    ap.add_argument("--gl", action="store_true",
                    help="also draw with off-screen OpenGL (EGL).  On a machine "
                         "without a GPU that is software rendering, so CPU "
                         "numbers then include work a real GPU would do")
    ap.add_argument("--overlay", action="store_true", help="keep info overlay on")
    ap.add_argument("--cores", type=int, default=0,
                    help="restrict to the first N CPU cores (simulate weak HW)")
    ap.add_argument("--audio-sink", default="fakesink",
                    help="GStreamer audio sink, e.g. pulsesink (newer revisions)")
    ap.add_argument("--fps", type=float, help="main-loop rate (config.FPS) for this run")
    ap.add_argument("--label", default="")
    ap.add_argument("--json", help="append result as one JSON line to this file")
    a = ap.parse_args()

    # Must happen before GStreamer/SDL start their threads (they inherit it).
    if a.cores:
        os.sched_setaffinity(0, set(sorted(os.sched_getaffinity(0))[: a.cores]))
    ncores = len(os.sched_getaffinity(0))

    os.environ["PYTV_HEADLESS"] = "1"
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")   # older revs open the mixer
    movies = os.path.abspath(a.movies)
    os.environ["PYTV_MOVIES_PATH"] = movies
    if not os.path.isdir(movies):
        sys.exit(f"No movies folder at {movies} – run utilities/make_test_media.py")

    json_out = os.path.abspath(a.json) if a.json else None
    repo = os.path.abspath(a.repo)
    os.chdir(repo)
    sys.path.insert(0, repo)

    import config
    w, h = (int(v) for v in a.size.lower().split("x"))
    config.MOVIES_PATH   = movies
    config.HEADLESS      = True
    config.AUDIO_SINK    = a.audio_sink
    config.FULLSCREEN    = False
    config.WINDOWED_SIZE = (w, h)
    config.START_CHANNEL = a.channel
    if a.overlay:
        config.SHOW_OVERLAYS = True
    config.HEADLESS_GL   = a.gl
    if a.fps:
        config.FPS = a.fps

    import app as app_mod
    from events import EventManager

    tv = app_mod.TVEmulator()
    if a.overlay:
        tv.force_overlay = True

    # ── instrumentation (monkey-patches; no app changes needed) ──────────
    flips, draw_ms, open_ms, drift_ms, frame_ms = [0], [], [], [], []
    pending_pts = [None]

    if hasattr(tv.player, "poll"):
        from gi.repository import Gst
        orig_poll = tv.player.poll
        def poll():
            new = orig_poll()
            if new and tv.player.frame is not None:
                smp = tv.player.frame
                st = smp.get_segment().to_stream_time(
                    Gst.Format.TIME, smp.get_buffer().pts)
                pending_pts[0] = (st / Gst.SECOND, tv.player.path)
            return new
        tv.player.poll = poll
    last_open, last_sample = [time.monotonic()], [0.0]

    orig_render = app_mod.render_frame
    def render_frame(*args, **kw):
        t = time.perf_counter()
        orig_render(*args, **kw)
        draw_ms.append((time.perf_counter() - t) * 1000)
    app_mod.render_frame = render_frame

    orig_open = tv.player.open
    def player_open(*args, **kw):
        t = time.perf_counter()
        r = orig_open(*args, **kw)
        open_ms.append((time.perf_counter() - t) * 1000)
        last_open[0] = time.monotonic()
        return r
    tv.player.open = player_open

    # the frame is shown by display.present() (GL) or pygame.display.flip()
    # (older versions) – count either
    if hasattr(tv, "display"):
        flip_owner, flip_name = tv.display, "present"
    else:
        import pygame
        flip_owner, flip_name = pygame.display, "flip"
    orig_flip = getattr(flip_owner, flip_name)
    def flip():
        flips[0] += 1
        orig_flip()
        if pending_pts[0] and tv.phase == "normal" \
                and time.monotonic() - last_open[0] > 1.0:
            pos, path = pending_pts[0]
            want_path, want = tv._path_off(tv.curr_ch, time.time())
            if path == want_path:
                frame_ms.append((pos - want) * 1000)
        pending_pts[0] = None
        now = time.monotonic()
        # sample sync drift twice a second, once playback has settled
        if (now - last_sample[0] > 0.5 and now - last_open[0] > 2.0
                and tv.phase == "normal" and tv.player.path
                and tv.player.path == tv.curr_path):
            last_sample[0] = now
            _, want = tv._path_off(tv.curr_ch, time.time())
            have = tv.player.get_position_sec()
            if have > 0:
                drift_ms.append((have - want) * 1000)
    setattr(flip_owner, flip_name, flip)

    # video frames copied to the GPU (the GL display; none on older ones)
    uploads = [0]
    for name in ("_upload_i420", "_upload_rgba"):
        orig_up = getattr(getattr(tv, "display", None), name, None)
        if orig_up:
            def up(*args, _orig=orig_up, **kw):
                uploads[0] += 1
                return _orig(*args, **kw)
            setattr(tv.display, name, up)

    def driver():
        t0 = time.monotonic()
        nxt = a.switch_every
        while (el := time.monotonic() - t0) < a.seconds:
            if a.switch_every and el >= nxt:
                EventManager.post({"type": "switch_channel", "to": "next"})
                nxt += a.switch_every
            time.sleep(0.05)
        EventManager.post({"type": "quit"})
    threading.Thread(target=driver, daemon=True).start()

    open_ms.clear()                     # ignore the initial open in __init__
    r0, t0 = resource.getrusage(resource.RUSAGE_SELF), time.monotonic()
    m0 = time.thread_time()
    tv.run()
    main_cpu = time.thread_time() - m0          # the main loop alone, not the decoders
    wall = time.monotonic() - t0
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    cpu = (r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime)

    absd = [abs(d) for d in drift_ms]
    res = {
        "label": a.label, "repo": repo, "size": a.size, "cores": ncores,
        "overlay": a.overlay, "seconds": round(wall, 1),
        "cpu_pct_one_core": round(100 * cpu / wall, 1),
        "cpu_pct_of_allowed": round(100 * cpu / wall / ncores, 1),
        "main_cpu_pct": round(100 * main_cpu / wall, 1),
        "fps": round(flips[0] / wall, 1),
        "uploads_per_s": round(uploads[0] / wall, 1),
        "draw_ms_p50": round(pct(draw_ms, 50), 2),
        "draw_ms_p95": round(pct(draw_ms, 95), 2),
        "draw_ms_max": round(max(draw_ms, default=float("nan")), 2),
        "switch_ms_p50": round(pct(open_ms, 50), 1),
        "switch_ms_max": round(max(open_ms, default=float("nan")), 1),
        "drift_ms_median": round(statistics.median(drift_ms), 1) if drift_ms else None,
        "drift_ms_p95_abs": round(pct(absd, 95), 1) if absd else None,
        "drift_samples": len(drift_ms),
        "frame_err_ms_median": round(statistics.median(frame_ms), 1) if frame_ms else None,
        "frame_err_ms_p95_abs": round(pct([abs(x) for x in frame_ms], 95), 1) if frame_ms else None,
        "frame_samples": len(frame_ms),
        "rss_mb": r1.ru_maxrss // 1024,
    }
    print("\n" + "\n".join(f"  {k:20s} {v}" for k, v in res.items()))
    if json_out:
        with open(json_out, "a") as f:
            f.write(json.dumps(res) + "\n")


if __name__ == "__main__":
    main()
