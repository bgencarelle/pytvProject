#!/usr/bin/env python3
"""
audio_drift_sim.py – the local player's sound with a drifting audio
device, simulated: does the audio sink's drift correction make itself
heard (skips, clicks, dropouts)?

A real sound chip / HDMI / USB device runs on its own crystal, tens of
ppm off the system clock the player locks to; GStreamer's audio sink keeps
the two together.  This server's only output is a PulseAudio null sink,
paced by the system clock (it can't drift), so the drift is made the other
way round: the player's pipeline clock runs --ppm off.  For the sink the
difference is the same.

A pure low tone (100 Hz) plays through the real VideoPlayer (its sink
tuning included) into a null sink made for the run; what comes out is
recorded and each 20 ms block's phase is measured.  A jump in the phase is
a skip/insert in the sound; a quiet block a dropout.

    python3 utilities/audio_drift_sim.py                      # 50 ppm, 120 s, as configured
    python3 utilities/audio_drift_sim.py --slave resample --ppm 50
    python3 utilities/audio_drift_sim.py --ppm 0 --load 2     # no drift, CPU busy: underruns?

Needs pulseaudio (pactl, parec) and ffmpeg.  The null sink is removed
afterwards.
"""
from __future__ import annotations

import argparse
import cmath
import math
import os
import struct
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
RATE, F, BLOCK = 48000, 100.0, 960          # 20 ms blocks = 2 cycles


def tone_clip(path: str, secs: float) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "color=black:s=160x120:r=25",
                    "-f", "lavfi", "-i", f"sine=f={F:g}:r={RATE}",
                    "-t", f"{secs:g}", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", "-b:a", "192k", "-pix_fmt", "yuv420p", path], check=True)


def analyse(raw: bytes, skip_s: float, tail_s: float) -> dict:
    n = len(raw) // 2
    x = struct.unpack(f"<{n}h", raw[: n * 2])
    w = 2 * math.pi * F / RATE
    blocks = []
    for b in range(0, n - BLOCK, BLOCK):
        z = sum(x[b + k] * cmath.exp(-1j * w * (b + k)) for k in range(0, BLOCK, 2))
        rms = math.sqrt(sum(v * v for v in x[b:b + BLOCK:4]) / (BLOCK / 4))
        blocks.append((b / RATE, cmath.phase(z), rms))
    loud = sorted(r for _, _, r in blocks)[len(blocks) // 2] if blocks else 0
    start = next((i for i, (_, _, r) in enumerate(blocks) if r > 0.5 * loud), 0)
    blocks = [bl for bl in blocks[start:] if bl[0] >= blocks[start][0] + skip_s]
    blocks = blocks[: max(0, len(blocks) - int(tail_s * RATE / BLOCK))]
    jumps, drops, steps = [], [], []
    for (t0, p0, _), (t1, p1, r1) in zip(blocks, blocks[1:]):
        d = (p1 - p0 + math.pi) % (2 * math.pi) - math.pi
        steps.append(d)
        if r1 < 0.5 * loud:
            drops.append(round(t1 - blocks[0][0], 2))
    if not steps:
        return {"error": "nothing recorded"}
    base = sorted(steps)[len(steps) // 2]          # the steady drift per block
    for i, d in enumerate(steps):
        ms = (d - base) / (2 * math.pi * F) * 1000
        if abs(ms) > 0.25:
            jumps.append((round(blocks[i + 1][0] - blocks[0][0], 2), round(ms, 2)))
    dur = blocks[-1][0] - blocks[0][0]
    return {"secs": round(dur, 1), "jumps": jumps, "dropouts": drops,
            "rate_ppm": round(base / (2 * math.pi * F) / (BLOCK / RATE) * 1e6, 1)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ppm", type=float, default=50, help="pipeline clock vs device, parts per million")
    ap.add_argument("--secs", type=float, default=120)
    ap.add_argument("--slave", choices=["skew", "resample", "none"], help="audio sink slave-method (default: config.AUDIO_SLAVE_METHOD)")
    ap.add_argument("--settle", type=float, help="AUDIO_SETTLE_S for this run (0: follow from the start)")
    ap.add_argument("--old", action="store_true", help="as before the settle: the sink follows from the start")
    ap.add_argument("--tol-ms", type=float, help="AUDIO_SYNC_TOLERANCE_MS for this run")
    ap.add_argument("--buffer-ms", type=float, help="the sink's buffer-time for this run")
    ap.add_argument("--skip", type=float, default=0.3, help="s after the tone starts left out")
    ap.add_argument("--latency-ms", type=float, help="the sink's latency-time (segment) for this run")
    ap.add_argument("--load", type=int, default=0, help="busy processes alongside (CPU starved)")
    a = ap.parse_args()

    import config
    config.AUDIO_SINK = "pulsesink"
    if a.tol_ms is not None:
        config.AUDIO_SYNC_TOLERANCE_MS = a.tol_ms
    import video_player

    tmp = tempfile.mkdtemp()
    clip = os.path.join(tmp, "tone.mp4")
    tone_clip(clip, a.secs + 15)
    sink = f"pytv_drift_{os.getpid()}"
    mod = subprocess.run(["pactl", "load-module", "module-null-sink", f"sink_name={sink}",
                          f"rate={RATE}", "channels=1"], capture_output=True, text=True, check=True).stdout.strip()
    rec = load = None
    try:
        vp = video_player.VideoPlayer()
        asink = vp.player.get_property("audio-sink")
        asink.set_property("device", sink)
        if a.slave:
            config.AUDIO_SLAVE_METHOD = a.slave     # after the settle (video_player)
        if a.settle is not None:
            config.AUDIO_SETTLE_S = a.settle
        if a.buffer_ms:
            asink.set_property("buffer-time", int(a.buffer_ms * 1000))
        if a.old:                                    # "none" (the settle) → skew
            video_player._SLAVE = dict(video_player._SLAVE, none=video_player._SLAVE["skew"])
        if a.latency_ms:
            asink.set_property("latency-time", int(a.latency_ms * 1000))
        clk = vp._clock
        now = clk.get_internal_time()
        clk.set_calibration(now, now, int(1e6 + a.ppm), int(1e6))   # runs a.ppm fast
        rec = subprocess.Popen(["parec", f"--device={sink}.monitor", "--format=s16le", "--channels=1",
                                f"--rate={RATE}", "--raw", "--latency-msec=20"], stdout=subprocess.PIPE)
        if a.load:
            load = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(a.load)]
        time.sleep(0.3)
        vp.open(clip, 0.0)
        sm = asink.get_property("slave-method")
        print(f"sink pulsesink: slave-method {config.AUDIO_SLAVE_METHOD} after {config.AUDIO_SETTLE_S:g} s, "
              f"buffer {asink.get_property('buffer-time') / 1000:g} ms, latency {asink.get_property('latency-time') / 1000:g} ms, "
              f"drift-tolerance {asink.get_property('drift-tolerance') / 1000:g} ms, "
              f"alignment-threshold {asink.get_property('alignment-threshold') / 1e6:g} ms; "
              f"clock {a.ppm:+g} ppm, load {a.load}, {a.secs:g} s")
        t_end = time.time() + a.secs + 2
        while time.time() < t_end:
            vp.poll()
            time.sleep(0.02)
        vp.close()
    finally:
        for p in load or []:
            p.kill()
        raw = b""
        if rec:
            rec.terminate()
            raw = rec.communicate()[0]
        subprocess.run(["pactl", "unload-module", mod], check=False)
    r = analyse(raw, skip_s=a.skip, tail_s=1.0)
    if "error" in r:
        print(r["error"])
        return 1
    big = [j for j in r["jumps"] if abs(j[1]) >= 1]
    print(f"{r['secs']} s measured: {len(r['jumps'])} jumps ≥0.25 ms ({len(big)} ≥1 ms), "
          f"{len(r['dropouts'])} quiet blocks; sound rate vs device {r['rate_ppm']:+g} ppm")
    # a timeline: per second, the jumps (count, ms in all) and the quiet blocks
    sec = int(r["secs"]) + 1
    nj, sj, nq = [0] * sec, [0.0] * sec, [0] * sec
    for t, ms in r["jumps"]:
        nj[int(t)] += 1
        sj[int(t)] += ms
    for t in r["dropouts"]:
        nq[int(t)] += 1
    print("   second: jumps (ms in all) quiet-blocks – only seconds with any")
    for i in range(sec):
        if nj[i] or nq[i]:
            print(f"   {i:4d}: {nj[i]:3d} ({sj[i]:+7.1f} ms) {nq[i]:3d}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
