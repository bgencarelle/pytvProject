#!/usr/bin/env python3
"""
test_static_sound.py – the change-over's generated sound (static_sound.py)
recorded from a PulseAudio null sink and set against the browser's
(web/static.js: uniform noise × hiss through the Web Audio lowpass, Q 1 dB;
hum and two harmonics, hum / 1.8) computed here: the hiss's spectrum band by
band, the hum's three peaks, the fades in and out, the viewer's volume,
NTSC's 60 Hz, silence and no work between bursts.

    python3 utilities/test_static_sound.py

Needs pulseaudio (pactl, parec).  Exit code 0 = all pass.
"""
from __future__ import annotations

import os
import resource
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
RATE = 48000
fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    fails += 0 if ok else 1
    print(f"  {'ok  ' if ok else 'FAIL'} {what}" + (f"  ({detail})" if detail else ""))


def biquad(x: np.ndarray, b, a) -> np.ndarray:
    y = np.zeros_like(x)
    x1 = x2 = y1 = y2 = 0.0
    b0, b1, b2 = b
    _, a1, a2 = a
    for i, v in enumerate(x):
        o = b0 * v + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, v, y1, o
        y[i] = o
    return y


def bands(x: np.ndarray) -> dict:
    """Power (dB) in octave-ish bands, from 1 s pieces averaged."""
    n = RATE
    segs = [x[i:i + n] for i in range(0, len(x) - n + 1, n // 2)]
    win = np.hanning(n)
    ps = np.mean([np.abs(np.fft.rfft(s * win)) ** 2 for s in segs], axis=0)
    f = np.fft.rfftfreq(n, 1 / RATE)
    out = {}
    for lo, hi in ((250, 500), (500, 1000), (1000, 2000), (2000, 3000), (3000, 6000), (6000, 12000)):
        out[f"{lo}-{hi} Hz"] = 10 * np.log10(ps[(f >= lo) & (f < hi)].sum() + 1e-30)
    for hz in (50, 60, 100, 120, 150, 180):
        out[hz] = 10 * np.log10(ps[(f >= hz - 2) & (f <= hz + 2)].sum() + 1e-30)
    return out


class Recorder:
    """The null sink's monitor, recorded in-process (GStreamer pulsesrc →
    appsink): every buffer kept, with the wall time it arrived (parec held
    back its last ~2 s when stopped).  Silence is played into the sink all
    along, so it never suspends between bursts."""

    def __init__(self):
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        self.Gst = Gst
        Gst.init(None)
        self.sink = f"pytv_static_{os.getpid()}"
        self.mod = subprocess.run(["pactl", "load-module", "module-null-sink", f"sink_name={self.sink}",
                                   f"rate={RATE}", "channels=1"], capture_output=True, text=True,
                                  check=True).stdout.strip()
        self.keep = Gst.parse_launch(f"audiotestsrc wave=silence is-live=true ! pulsesink device={self.sink}")
        self.keep.set_state(Gst.State.PLAYING)
        self.p = Gst.parse_launch(
            f"pulsesrc device={self.sink}.monitor buffer-time=20000 latency-time=10000 ! "
            f"audio/x-raw,format=S16LE,rate={RATE},channels=1 ! appsink name=a emit-signals=true sync=false")
        self.p.get_by_name("a").connect("new-sample", self._sample)
        self.bufs: list = []
        self.on = False
        self.p.set_state(Gst.State.PLAYING)
        time.sleep(0.5)

    def _sample(self, sink):
        smp = sink.emit("pull-sample")
        if self.on:
            b = smp.get_buffer()
            ok, mi = b.map(self.Gst.MapFlags.READ)
            if ok:
                self.bufs.append((time.time(), bytes(mi.data)))
                b.unmap(mi)
        return self.Gst.FlowReturn.OK

    def start(self):
        self.bufs = []
        self.on = True
        time.sleep(0.3)

    def stop(self):
        """The recording, and the wall time of its first sample."""
        time.sleep(0.05)
        self.on = False
        bufs = self.bufs
        x = np.frombuffer(b"".join(d for _, d in bufs), "<i2").astype(np.float64) / 32768.0
        t0 = bufs[0][0] - len(bufs[0][1]) / 2 / RATE if bufs else 0.0
        return x, t0

    def close(self):
        self.p.set_state(self.Gst.State.NULL)
        self.keep.set_state(self.Gst.State.NULL)
        subprocess.run(["pactl", "unload-module", self.mod], check=False)


def run(snd, look, secs, level=1.0, tick=0.02):
    """on → *secs* → off → 0.6 s; returns the recording and when on/off were (s into it)."""
    rec.start()
    t_on = time.time()
    snd.on(look, level, t_on)
    while time.time() - t_on < secs:
        snd.tick(time.time())
        time.sleep(tick)
    t_off = time.time()
    snd.off(t_off)
    while time.time() - t_off < 0.6:
        snd.tick(time.time())
        time.sleep(tick)
    x, t0 = rec.stop()
    return x, t_on - t0, t_off - t0


def steady_rms(x):
    """RMS of a burst's steady part: from 0.3 s after it is loud to 0.15 s
    before it fades."""
    e = envelope(x)
    loud = np.nonzero(e > 0.5 * e.max())[0]
    a, b = (loud[0] + 30) * 480, (loud[-1] - 15) * 480
    return float(x[a:b].std())


def envelope(x, block=480):
    n = len(x) // block
    return np.sqrt((x[:n * block].reshape(n, block) ** 2).mean(1))


def main() -> int:
    global rec
    import static_sound
    from channel_manager import normalize_transition
    # its cost first, alone (the recorder below runs in this process too)
    print("cost (fakesink, this process alone)")
    snd = static_sound.StaticSound("fakesink")
    time.sleep(static_sound.WARM_S + 0.1)
    snd.tick(time.time())
    check("paused after its warm-up", not snd.playing)
    for what, burst in (("playing", True), ("paused", False)):
        if burst:
            snd.on(normalize_transition({"hiss": 0.35, "hum": 0.5}), 1.0, time.time())
        else:
            snd.off(time.time())
            for _ in range(20):
                snd.tick(time.time())
                time.sleep(0.02)
        r0, c0 = resource.getrusage(resource.RUSAGE_SELF), time.time()
        while time.time() - c0 < 4:
            snd.tick(time.time())
            time.sleep(0.02)
        r1 = resource.getrusage(resource.RUSAGE_SELF)
        cpu = 100 * ((r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime)) / (time.time() - c0)
        check(f"CPU {what}", cpu < (6.0 if burst else 0.5), f"{cpu:.2f} % of one core (fade ticks included)")
    snd.close()

    rec = Recorder()
    try:
        # the video at half volume first: the sound server remembers that for
        # this program, and the static must not be turned down by it again
        v = rec.Gst.parse_launch(f"audiotestsrc wave=silence is-live=true ! pulsesink name=v device={rec.sink}")
        v.set_state(rec.Gst.State.PLAYING)
        time.sleep(0.5)
        v.get_by_name("v").set_property("volume", 0.5)
        time.sleep(0.5)
        v.set_state(rec.Gst.State.NULL)
        snd = static_sound.StaticSound("pulsesink")
        time.sleep(static_sound.WARM_S + 0.1)       # as in the player: warmed up before the first burst
        snd.tick(time.time())
        time.sleep(1.5)
        snd._pipe.get_by_name("out").set_property("device", rec.sink)
        check("the sound pipeline is built", snd.ok)
        if not snd.ok:
            return 1
        look = normalize_transition({"standard": "pal", "hiss": 0.35, "tone": 2000, "hum": 0.5,
                                     "audio_fade": 0.1})

        print("PAL look: hiss 0.35 @ 2 kHz, hum 0.5 (50 Hz), fade 0.1 s")
        x, t_on, t_off = run(snd, look, 4.0)
        env = envelope(x)
        loud = np.median(env[int(t_on * 100) + 30:int(t_off * 100) - 10])
        on_i = int(np.argmax(env > 0.1 * loud))
        up = int(np.argmax(env[on_i:] > 0.9 * loud))
        # (the ramp runs on the clock from on(); the sound reaches the device a
        # few tens of ms later, so less of the ramp may be heard)
        check("fades in over the look's audio_fade", 3 <= up <= 12, f"10→90 % in {up * 10} ms")
        lat = on_i * 0.01 - t_on
        check("starts at once", lat < 0.15, f"heard {lat * 1000:.0f} ms after on() (the monitor's own delay included)")
        steady = x[(on_i + 30) * 480:int((t_off - 0.1) * RATE)]
        # the reference: as web/static.js
        rng = np.random.default_rng(1)
        n = len(steady)
        b, a = static_sound.lowpass(2000.0)
        ref = 0.35 * biquad(rng.uniform(-1, 1, n), b, a)
        t = np.arange(n) / RATE
        ref += 0.5 / 1.8 * (np.sin(2 * np.pi * 50 * t) + 0.5 * np.sin(2 * np.pi * 100 * t)
                            + 0.3 * np.sin(2 * np.pi * 150 * t))
        A, B = bands(steady), bands(ref)
        for k in ("250-500 Hz", "500-1000 Hz", "1000-2000 Hz", "2000-3000 Hz", "3000-6000 Hz", "6000-12000 Hz"):
            check(f"hiss {k}", abs(A[k] - B[k]) < 1.0, f"{A[k] - B[k]:+.2f} dB")
        for hz in (50, 100, 150):
            check(f"hum {hz} Hz", abs(A[hz] - B[hz]) < 1.0, f"{A[hz] - B[hz]:+.2f} dB")
        check("RMS level", abs(20 * np.log10(steady.std() / ref.std())) < 0.5,
              f"{steady.std():.4f} vs {ref.std():.4f}")
        off_i = int(t_off * 100)
        tail = env[off_i:]
        down = int(np.argmax(tail < 0.1 * loud)) if (tail < 0.1 * loud).any() else 99
        check("fades out after off()", down <= 30, f"under 10 % {down * 10} ms after off()")
        check("then silent", env[-20:].max() < 1e-4, f"max {env[-20:].max():.2e}")
        check("then paused (no work between bursts)", not snd.playing)

        print("bursts one after another (each starts once: no blip of the last one's hiss)")
        rises, dips = [], []
        for _ in range(4):
            xb, onb, offb = run(snd, look, 1.0)
            eb = envelope(xb, 240)                       # 5 ms
            lb = np.median(eb[int(onb * 200) + 60:int(offb * 200) - 20])
            first = int(np.argmax(eb > 0.1 * lb))
            full = first + int(np.argmax(eb[first:] > 0.9 * lb))
            # the fault: a blip of the last burst's hiss, silence, then the fade-in
            dip = float(eb[first:full + 1].min() / lb)
            rises.append((full - first) * 5)
            dips.append(round(dip, 2))
            time.sleep(0.5)
        check("every burst starts once (no sound, silence, sound)", min(dips) > 0.05,
              f"lowest point between its first sound and full: {dips} of full")
        check("and fades in over its audio_fade", all(r <= 150 for r in rises), f"10→90 % in {rises} ms")

        print("level 0.5 (the viewer's volume)")
        x2, on2, off2 = run(snd, look, 3.0, level=0.5)
        e2 = envelope(x2)
        l2, l1 = steady_rms(x2), steady_rms(x)
        check("half the level: -6 dB", abs(20 * np.log10(l2 / l1) + 6.02) < 0.5,
              f"{20 * np.log10(l2 / l1):+.2f} dB")

        print("NTSC look: hum 60 Hz")
        x3, _, _ = run(snd, normalize_transition({"standard": "ntsc", "hum": 0.8, "hiss": 0.0}), 2.0)
        C = bands(x3[int(0.5 * RATE):int(1.8 * RATE)])
        check("hum at 60 / 120 / 180 Hz, not 50", C[60] - C[50] > 20 and C[120] > C[100] + 20,
              f"60 Hz {C[60]:.0f} dB, 50 Hz {C[50]:.0f} dB")

        print("a fade or cut look: no sound")
        x4, _, _ = run(snd, normalize_transition({"type": "cut"}), 1.0)
        check("silent", np.abs(x4).max() < 1e-4, f"max {np.abs(x4).max():.2e}")

        snd.close()
    finally:
        rec.close()
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
