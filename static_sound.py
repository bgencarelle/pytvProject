# =========  static_sound.py  =========
"""
The change-over's sound made live, as web/static.js makes it in the
browser (and utilities/make_static.py bakes it into static_video.mp4):
white noise through a low-pass filter (the look's "tone", the same biquad as
the Web Audio API's lowpass: Q 1 dB), at the look's "hiss" volume, plus
mains hum (the standard's 50 / 60 Hz and two harmonics, 1 : 0.5 : 0.3, peak
1.8 → hum / 1.8) – faded in and out over "audio_fade".

Its own small pipeline, on its own (the sound device's) clock: nothing to
sync, nothing to load – it starts with the burst and is paused between
bursts (live sources: no work while paused).

API
• on(look, level, now)   start a burst's sound (level: the viewer's volume, 0 when muted)
• off(now)               fade it out (then paused)
• tick(now)              the fades (call each main-loop pass)
• close()
"""
from __future__ import annotations

import math
import time

import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

import config  # noqa: E402

RATE = 48000
WARM_S = 0.6
DRAIN_S = 0.25      # s after the fade-out before pausing: the sink's buffer (60 ms) and the queue
HUM_HZ = {"": 60.0, "pal": 50.0, "ntsc": 60.0}
HARMONICS = (1.0, 0.5, 0.3)


def lowpass(f0: float, q_db: float = 1.0, fs: float = RATE) -> tuple[list, list]:
    """Biquad low-pass (b, a), a[0] = 1 – the Web Audio API's (its Q in dB)."""
    f0 = min(max(10.0, f0), fs / 2 * 0.99)
    w0 = 2 * math.pi * f0 / fs
    alpha = math.sin(w0) / (2 * 10 ** (q_db / 20))
    c = math.cos(w0)
    a0 = 1 + alpha
    b = [(1 - c) / 2 / a0, (1 - c) / a0, (1 - c) / 2 / a0]
    a = [1.0, -2 * c / a0, (1 - alpha) / a0]
    return b, a


class StaticSound:
    def __init__(self, sink_name: str | None = None):
        Gst.init(None)
        self.ok = False
        self._level = 0.0                  # 0..1 now (the fade)
        self._from = self._to = 0.0
        self._t0 = self._t1 = 0.0
        self._look: dict | None = None
        self._master = 1.0
        self._playing = False
        self._warm_until = 0.0
        self._dev = None                   # the device's sink, if it has a volume of its own
        try:
            self._build(sink_name or getattr(config, "AUDIO_SINK", "autoaudiosink") or "autoaudiosink")
            self.ok = True
        except Exception as e:             # no audio elements: a silent change-over
            print(f"Static: no generated sound ({e})")

    def _build(self, sink_name: str) -> None:
        p = Gst.Pipeline.new("static-sound")
        caps = Gst.Caps.from_string(f"audio/x-raw,format=F32LE,rate={RATE},channels=1")
        mix = Gst.ElementFactory.make("audiomixer", "mix")
        conv = Gst.ElementFactory.make("audioconvert")
        res = Gst.ElementFactory.make("audioresample")
        sink = Gst.ElementFactory.make(sink_name, "out")
        if sink is not None and sink.find_property("sync") is not None:
            sink.set_property("sync", True)
        def short(el):
            # a short device buffer: the hiss starts soon after a press
            # (plain generated noise: nothing to protect with a long one)
            if el.find_property("buffer-time") is not None:
                el.set_property("buffer-time", 60_000)      # µs
                el.set_property("latency-time", 20_000)
            if el.find_property("volume") is not None:
                self._dev = el
                el.set_property("volume", 1.0)          # see _resume()
        if sink is not None:
            short(sink)
            if isinstance(sink, Gst.Bin):               # autoaudiosink (macOS): the device's own sink inside it
                sink.connect("deep-element-added", lambda _b, _p, el: short(el))
        self._sink = sink
        for el in (mix, conv, res, sink):
            if el is None:
                raise RuntimeError("missing GStreamer audio elements")
            p.add(el)
        mix.link(conv)
        conv.link(res)
        res.link(sink)

        def source(wave: str, freq: float = 0.0):
            src = Gst.ElementFactory.make("audiotestsrc")
            src.set_property("wave", wave)
            src.set_property("is-live", True)
            src.set_property("volume", 1.0)
            src.set_property("samplesperbuffer", RATE // 50)       # 20 ms
            if freq:
                src.set_property("freq", freq)
            cf = Gst.ElementFactory.make("capsfilter")
            cf.set_property("caps", caps)
            p.add(src)
            p.add(cf)
            src.link(cf)
            return src, cf

        # hiss: white noise → the low-pass
        _, cf = source("white-noise")
        self._lp = Gst.ElementFactory.make("audioiirfilter")
        if self._lp is None:
            raise RuntimeError("audioiirfilter missing")
        p.add(self._lp)
        cf.link(self._lp)
        self._hiss_pad = mix.request_pad_simple("sink_%u")
        self._lp.get_static_pad("src").link(self._hiss_pad)
        # hum: three sines
        self._hum_src, self._hum_pads = [], []
        for k, _amp in enumerate(HARMONICS):
            src, cf = source("sine", 60.0 * (k + 1))
            pad = mix.request_pad_simple("sink_%u")
            cf.get_static_pad("src").link(pad)
            self._hum_src.append(src)
            self._hum_pads.append(pad)
        self._pipe = p
        self._set_volumes()
        # warmed up: played silent for a moment at start, so the sound
        # device's stream exists before the first burst (its first start took
        # ~1 s here; later ones ~0.05 s) – paused by tick() after WARM_S
        p.set_state(Gst.State.PLAYING)
        self._playing = True
        self._warm_until = time.time() + WARM_S

    # ── control ───────────────────────────────────────────────────────
    def _set_volumes(self) -> None:
        L = self._look or {}
        g = self._level * self._master
        self._hiss_pad.set_property("volume", float(L.get("hiss", 0.0)) * g)
        hum = float(L.get("hum", 0.0) or 0.0) / 1.8 * g
        for pad, amp in zip(self._hum_pads, HARMONICS):
            pad.set_property("volume", hum * amp)

    def _ramp(self, to: float, sec: float, now: float) -> None:
        self._from, self._to = self._level, to
        self._t0, self._t1 = now, now + max(0.005, sec)

    def on(self, look: dict, level: float, now: float) -> None:
        if not self.ok:
            return
        if look.get("type") != "static":
            self.off(now)
            return
        self._look = look
        self._master = max(0.0, float(level))
        b, a = lowpass(float(look.get("tone", 2000.0)))
        self._lp.set_property("b", b)
        self._lp.set_property("a", a)
        hz = HUM_HZ.get(look.get("standard", ""), 60.0)
        for k, src in enumerate(self._hum_src):
            src.set_property("freq", hz * (k + 1))
        self._ramp(1.0, float(look.get("audio_fade", 0.1)), now)
        self._set_volumes()
        if not self._playing:
            self._resume()

    def _resume(self) -> None:
        """Playing again after a burst's end (READY: the device's buffer
        let go of, nothing of the last burst left in it to play first).
        At full volume, said each time: PulseAudio / PipeWire opens a stream
        at the last volume this program had – the video's, so a viewer's 50 %
        turned the hiss down twice."""
        if self._dev is not None:
            self._dev.set_property("volume", 1.0)
        self._pipe.set_state(Gst.State.PLAYING)
        self._playing = True

    def follow(self, x: float, now: float) -> None:
        """The hiss at *x* of the look's level, now (no ramp) – a tune-in
        (tuning_model.py) moves it every frame.  on() first, for the look."""
        if not self.ok or self._look is None:
            return
        x = max(0.0, float(x))
        self._from = self._to = x
        self._t0 = self._t1 = now
        self._level = x
        self._set_volumes()
        if x > 0.0 and not self._playing:
            self._resume()

    def set_level(self, level: float) -> None:
        """The viewer's volume changed (or mute) during a burst."""
        self._master = max(0.0, float(level))
        if self.ok:
            self._set_volumes()

    def off(self, now: float) -> None:
        if self.ok and self._playing:
            self._ramp(0.0, float((self._look or {}).get("audio_fade", 0.1)), now)

    def tick(self, now: float) -> None:
        if not (self.ok and self._playing):
            return
        if now >= self._t1:
            self._level = self._to
        else:
            self._level = self._from + (self._to - self._from) * (now - self._t0) / (self._t1 - self._t0)
        self._set_volumes()
        # paused only once the silence has gone through to the device: paused
        # sooner, the device's buffer still holds the last of the hiss, and
        # the next burst would start with it (a blip, then the fade-in)
        if self._level <= 0.0 and self._to <= 0.0 and now >= max(self._warm_until, self._t1 + DRAIN_S):
            # READY, not PAUSED: a paused sink keeps what is in the device's
            # buffer and plays it first at the next burst – the last of this
            # one's hiss, the burst heard starting twice, wherever the device
            # holds more than DRAIN_S (macOS).  Live sources: no work either way.
            self._pipe.set_state(Gst.State.READY)
            self._playing = False

    @property
    def playing(self) -> bool:
        return self._playing

    def close(self) -> None:
        if self.ok:
            self._pipe.set_state(Gst.State.NULL)
            self.ok = False
