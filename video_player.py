# =========  video_player.py  =========
"""
GStreamer VideoPlayer, tuned for low-end hardware.

GStreamer does the heavy lifting in C on its own threads: decode, colour
conversion, scaling *and* letter-/pillar-boxing straight to the size and
pixel layout of the pygame display surface.  The Python main loop then only
has to copy one finished frame into the screen – no numpy, no
pygame.transform.scale, no per-frame Python callbacks.

Wall-clock lock
The pipeline runs on the system REALTIME clock (the same clock as
time.time()) and we set its base time ourselves, so "clip position P is due
at wall time T" is enforced by GStreamer's own sinks, frame by frame, for
the whole clip – no free-running drift.  This is the same rule the browser
player (web/player.js) applies, which is what keeps the two in sync.

API
• set_target(w, h, fmt)      output size + GStreamer raw format (e.g. "BGRx")
• open(path, offset, accurate=True, at=None)   offset is due at wall time *at*
• poll()                     → True if a new frame arrived since last call
• frame                      → latest frame as a Gst.Sample (or None)
• get_position_sec()
• seek_to(sec, accurate=True)
• set_volume(0.0-1.0)
• close()
• .path                      current file path
"""
from __future__ import annotations

import os
import time

import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst

import config

# playbin flags (GstPlayFlags)
_FLAG_VIDEO        = 0x001
_FLAG_AUDIO        = 0x002
_FLAG_SOFT_VOLUME  = 0x010
_FLAG_NATIVE_VIDEO = 0x040   # don't let playsink insert its own converters
_FLAG_DEINTERLACE  = 0x200


def _set_if_exists(elem, prop: str, value) -> None:
    if elem is not None and elem.find_property(prop) is not None:
        elem.set_property(prop, value)


class VideoPlayer:
    def __init__(self, width: int = 640, height: int = 480, fmt: str = "BGRx"):
        Gst.init(None)
        self.player = Gst.ElementFactory.make("playbin", "player")

        flags = _FLAG_VIDEO | _FLAG_AUDIO | _FLAG_SOFT_VOLUME | _FLAG_NATIVE_VIDEO
        if getattr(config, "GST_DEINTERLACE", False):
            flags |= _FLAG_DEINTERLACE
        self.player.set_property("flags", flags)

        self.player.set_property("video-sink", self._build_video_bin())
        asink = Gst.ElementFactory.make(
            getattr(config, "AUDIO_SINK", "autoaudiosink") or "autoaudiosink", "aud")
        _set_if_exists(asink, "sync", True)     # fakesink: keep real-time pace
        self.player.set_property("audio-sink", asink)
        # Audio sinks (alsasink/pulsesink…, also inside autoaudiosink) only
        # correct timing errors above 40 ms by default, so each instance's
        # sound could settle anywhere within ±40 ms of the schedule – an
        # audible echo between two TVs.  Tighten that on every audio sink.
        self.player.connect("element-setup", self._tune_audio_sink)

        # Wall-clock lock: realtime clock, base time managed by us.
        self._clock = Gst.SystemClock(clock_type=Gst.ClockType.REALTIME)
        self.player.use_clock(self._clock)
        self.player.set_start_time(Gst.CLOCK_TIME_NONE)
        # Seconds between deciding a position and the pipeline being ready
        # to show it (seek + preroll); learned, so we aim slightly ahead.
        self._lead = 0.25

        self._bus     = self.player.get_bus()
        self.path     = ""
        self.frame: Gst.Sample | None = None
        self.width = self.height = 0
        self.fmt = fmt
        self.set_target(width, height, fmt)

    # ── pipeline construction ─────────────────────────────────────────
    def _build_video_bin(self) -> Gst.Bin:
        """
        [videoconvertscale] ! capsfilter ! appsink
        (falls back to videoscale ! videoconvert on GStreamer < 1.22)
        """
        threads  = int(getattr(config, "GST_THREADS", 0) or os.cpu_count() or 1)
        method   = getattr(config, "VIDEO_SCALE_METHOD", 1)   # 0 nearest, 1 bilinear

        vbin  = Gst.Bin.new("vbin")
        chain = []
        cs = Gst.ElementFactory.make("videoconvertscale", "cs")
        if cs is not None:
            chain.append(cs)
        else:
            chain += [Gst.ElementFactory.make("videoscale", "vscale"),
                      Gst.ElementFactory.make("videoconvert", "vconv")]
        for el in chain:
            _set_if_exists(el, "n-threads", threads)
            _set_if_exists(el, "method", method)
            _set_if_exists(el, "add-borders", True)   # letterbox, keep DAR
            _set_if_exists(el, "dither", 0)           # cheaper conversion

        self._capsf = Gst.ElementFactory.make("capsfilter", "vcaps")
        sink = Gst.ElementFactory.make("appsink", "vsink")
        # Keep only the newest frame; the main loop pulls it (no signals, so
        # no Python runs on GStreamer's streaming threads).
        sink.set_property("emit-signals", False)
        sink.set_property("max-buffers", 1)
        sink.set_property("drop", True)
        sink.set_property("sync", True)
        # Frames that are already late are dropped (and the decoder told to
        # skip), so a slow machine stays on schedule instead of lagging.
        sink.set_property("qos", True)
        sink.set_property("max-lateness", int(0.040 * Gst.SECOND))
        _set_if_exists(sink, "enable-last-sample", False)
        self._sink = sink

        chain += [self._capsf, sink]
        for el in chain:
            vbin.add(el)
        for a, b in zip(chain, chain[1:]):
            a.link(b)
        vbin.add_pad(Gst.GhostPad.new("sink", chain[0].get_static_pad("sink")))
        return vbin

    @staticmethod
    def _tune_audio_sink(_playbin, el) -> None:
        tol_ms = float(getattr(config, "AUDIO_SYNC_TOLERANCE_MS", 2.0))
        if el.find_property("alignment-threshold") is None:
            return
        el.set_property("alignment-threshold", int(tol_ms * Gst.MSECOND))
        _set_if_exists(el, "drift-tolerance", int(tol_ms * 1000))       # µs
        _set_if_exists(el, "discont-wait", 0)                           # act now

    def set_target(self, width: int, height: int, fmt: str | None = None) -> None:
        """Ask GStreamer for frames of exactly this size / raw format."""
        self.width, self.height = int(width), int(height)
        if fmt:
            self.fmt = fmt
        self._capsf.set_property("caps", Gst.Caps.from_string(
            f"video/x-raw,format={self.fmt},width={self.width},"
            f"height={self.height},pixel-aspect-ratio=1/1"))
        self.frame = None

    # ── public ────────────────────────────────────────────────────────
    def open(self, fp: str, start: float = 0.0, accurate: bool = True,
             at: float | None = None) -> bool:
        """
        Play *fp* so that position *start* is on screen at wall time *at*
        (epoch seconds, default: now) and stays locked to the wall clock.

        Pass *at* = the time the schedule was evaluated for *start*.  We
        actually seek a little further ahead (by the learned preroll time)
        so the first frame is ready on time rather than late.  Does not
        wait for the first frame.  Returns False on failure.
        """
        if at is None:
            at = time.time()
        t0 = time.time()
        lead = self._lead
        # position that will be due when we expect to be ready
        target_at = max(at, t0 + lead)
        target    = start + (target_at - at)

        if fp != self.path or self._state() not in (Gst.State.PLAYING,
                                                     Gst.State.PAUSED):
            self.close()
            self.path = fp
            self.player.set_property(
                "uri", Gst.filename_to_uri(os.path.abspath(fp)))
            if not self._set_paused_and_wait(fp):
                return False
        else:
            self.player.set_state(Gst.State.PAUSED)

        # accurate, flushing seek while paused, then wait for the new preroll
        self._seek(target, accurate)
        if not self._wait_async(fp):
            return False

        # learn how long seek+preroll takes on this machine (EMA, +margin)
        took = time.time() - t0
        self._lead = min(2.0, 0.7 * self._lead + 0.3 * (took * 1.25 + 0.03))

        # position `target` is due at `target_at`  →  base = that instant
        self.player.set_base_time(int(target_at * Gst.SECOND))
        self.player.set_state(Gst.State.PLAYING)
        return True

    def _set_paused_and_wait(self, fp: str) -> bool:
        self.player.set_state(Gst.State.PAUSED)
        return self._wait_async(fp)

    def _wait_async(self, fp: str) -> bool:
        msg = self._bus.timed_pop_filtered(
            5 * Gst.SECOND, Gst.MessageType.ASYNC_DONE | Gst.MessageType.ERROR)
        if msg is None or msg.type == Gst.MessageType.ERROR:
            err = msg.parse_error()[0].message if msg else "preroll timed out"
            print(f"VideoPlayer: cannot open {fp}: {err}")
            self.close()
            return False
        return True

    def poll(self) -> bool:
        """
        Non-blocking.  Grab the newest decoded frame (if any) and service
        the bus.  Returns True when ``self.frame`` changed.
        """
        self._drain_bus()
        if not self.path:
            return False
        samp = self._sink.emit("try-pull-sample", 0)
        if samp is None:
            return False
        s = samp.get_caps().get_structure(0)
        # Drop frames from before a size change (renegotiation in flight).
        if s.get_int("width")[1] != self.width or s.get_int("height")[1] != self.height:
            return False
        self.frame = samp
        return True

    def get_position_sec(self) -> float:
        ok, pos = self.player.query_position(Gst.Format.TIME)
        return pos / Gst.SECOND if ok else 0.0

    def seek_to(self, sec: float, accurate: bool = True,
                at: float | None = None) -> None:
        """Re-lock the current file so *sec* is due at wall time *at*."""
        if self.path:
            self.open(self.path, sec, accurate, at)

    def _seek(self, sec: float, accurate: bool) -> None:
        flags = Gst.SeekFlags.FLUSH | (
            Gst.SeekFlags.ACCURATE if accurate else Gst.SeekFlags.KEY_UNIT)
        self.player.seek_simple(Gst.Format.TIME, flags,
                                int(max(0.0, sec) * Gst.SECOND))

    def set_volume(self, vol: float) -> None:
        self.player.set_property("volume", max(0.0, min(1.0, vol)))

    def close(self) -> None:
        self.player.set_state(Gst.State.NULL)
        self._bus.set_flushing(True)     # discard stale messages
        self._bus.set_flushing(False)
        self.path = ""

    stop = close  # alias

    # ── internals ─────────────────────────────────────────────────────
    def _state(self):
        return self.player.get_state(0)[1]

    def _drain_bus(self) -> None:
        while True:
            msg = self._bus.pop_filtered(
                Gst.MessageType.ERROR | Gst.MessageType.EOS)
            if msg is None:
                return
            if msg.type == Gst.MessageType.ERROR:
                print("GStreamer error:", *msg.parse_error())
                self.close()
                return
            # EOS: nothing to do – the scheduler opens the next clip.
