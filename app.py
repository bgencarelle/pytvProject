#!/usr/bin/env python3
"""
app.py – single-playbin static-burst edition (with EventManager)

Plays movies and static bursts using a single VideoPlayer.  All audio goes
through the same GStreamer sink.  Input is dispatched by events.py.
"""
from __future__ import annotations

import bisect, json, os, random, sys, time
from typing import Optional

import gi  # silence version warning
gi.require_version("Gst", "1.0")
from gi.repository import Gst

import config
from channel_manager import (ChannelManager, PAUSE_SENTINEL, CHANGED_STAMP, LOADED_STAMP,
                             code_changed, code_files)
from ordering         import playable
from display          import Display, FrameClock, get_font, text_image
from overlays         import badge_always, draw_badge, draw_overlay, draw_title, title_showing
import captions
from renderer         import render_frame
from video_player     import VideoPlayer
from events           import EventManager    # ← new import


CODE_AT_START = code_files()      # to notice updated code (a Save then restarts)


# ── helpers ────────────────────────────────────────────────────────────────
def _probe_len(fp: str) -> float:
    """Best-effort clip length in seconds (0.0 on failure)."""
    try:
        import av
        with av.open(fp) as c:
            v  = next((s for s in c.streams if s.type == "video"), None)
            tb = v.time_base if v else c.streams[0].time_base
            return float((v.duration or c.duration or 0) * tb)
    except Exception:
        return 0.0


def _pause_card_key(ch_mgr: ChannelManager, ch: int, ref_time: float):
    """Identifies the pause card currently due (changes only between clips)."""
    chan = ch_mgr.channels.get(ch)
    if not chan or not chan.total_us:
        return (ch, -1)
    rel_us = int((time.time() - ref_time) * 1_000_000) % chan.total_us
    return (ch, bisect.bisect_right(chan.start_us, rel_us) - 1)


def _card_image(fp: str, w: int, h: int):
    """The card image scaled to fit the screen (aspect kept), as RGBA."""
    from PIL import Image
    try:
        img = Image.open(fp)
        img.load()
    except Exception:                              # unreadable: no card
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    img = img.convert("RGBA")
    s = min(w / img.width, h / img.height)
    return img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))),
                      Image.LANCZOS)


def _draw_pause_card(display: Display,
                     ch_mgr: ChannelManager,
                     ch: int,
                     ref_time: float) -> None:
    """Full-screen black (or the channel's card image) with centred green
    programme titles (unless the channel turned them off)."""
    w, h = display.size
    display.begin()

    chan = ch_mgr.channels.get(ch)
    if not chan or not chan.total_us:
        return

    if chan.card:
        try:
            mtime = os.path.getmtime(chan.card)
        except OSError:
            mtime = None
        if mtime is not None:
            ckey = ("card", chan.card, mtime, w, h)
            cw, chh = display.measure(ckey, lambda: _card_image(chan.card, w, h))
            display.draw_image(ckey, lambda: _card_image(chan.card, w, h),
                               (w - cw) // 2, (h - chh) // 2)
    if not chan.up_next:
        return

    rel_us = int((time.time() - ref_time) * 1_000_000) % chan.total_us
    idx    = bisect.bisect_right(chan.start_us, rel_us) - 1
    files  = chan.files
    n      = len(files)

    # previous real clip
    prev = (idx - 1) % n
    while files[prev] == PAUSE_SENTINEL:
        prev = (prev - 1) % n
    prev_fn = os.path.basename(os.path.realpath(files[prev]))   # link → own name

    # next real clip
    nxt = (idx + 1) % n
    while files[nxt] == PAUSE_SENTINEL:
        nxt = (nxt + 1) % n
    next_fn = os.path.basename(os.path.realpath(files[nxt]))

    size  = h // 24
    lines = ["Just played:", prev_fn, "", "Coming up next:", next_fn]
    bg    = (0, 0, 0, 170) if chan.card else (0, 0, 0, 0)   # legible on a card
    key   = ("pause", tuple(lines), size, bg)
    make  = lambda: text_image(lines, get_font(size), (0, 255, 0),
                               bg, pad=(size // 2, size // 3), center=True)
    tw, th = display.measure(key, make)
    display.draw_image(key, make, (w - tw) // 2, (h - th) // 2)


# ── main application ───────────────────────────────────────────────────────
class TVEmulator:
    def __init__(self):
        Gst.init(None)

        # window ----------------------------------------------------------
        # GLFW + ModernGL, as in videoInterleaving.  Headless: off-screen GL
        # at WINDOWED_SIZE.
        headless = getattr(config, "HEADLESS", False)
        if headless:
            config.FULLSCREEN = False
        self.display = Display(config.FULLSCREEN, config.WINDOWED_SIZE,
                               headless=headless)
        self.player = VideoPlayer()
        self.clock = FrameClock()
        self._dirty = True

        # core state ------------------------------------------------------
        self.ch_mgr    = ChannelManager(config.MOVIES_PATH)
        self.ref_time  = config.REFERENCE_START_TIME
        self.time_offset = 0.0  # <— your new, mutable offset
        self.curr_ch   = config.START_CHANNEL or self.ch_mgr.min_ch
        self.curr_path = ""

        # static resources ------------------------------------------------
        self.static_fp  = os.path.join(config.MOVIES_PATH, "static_video.mp4")
        self.static_len = _probe_len(self.static_fp)
        self.min_static = getattr(config, "STATIC_BURST_SEC", 1.0)

        # transition / overlay -------------------------------------------
        self.phase          = "normal"     # normal | static
        self.static_start   = 0.0
        self.next_ch: Optional[int] = None
        self.tid            = 0
        self.overlay_expire = time.time() + config.OVERLAY_DURATION
        self.force_overlay  = False
        self.show_captions  = self.ch_mgr.captions_default   # "c" switches
        self._cc_toast      = 0.0                             # "Captions on/off" until
        self.title_at       = time.time()                     # tuned in: the title shows
        self._overlay_shown = False
        self._pause_key     = None
        if not hasattr(config, "SHOW_OVERLAYS"):
            config.SHOW_OVERLAYS = False

        # the setup page's Save (configure.py touches movies/.pytv-changed)
        self._stamp      = os.path.join(self.ch_mgr.root_dir, CHANGED_STAMP)
        self._stamp_seen = self._stamp_mtime()
        self._stamp_next = time.monotonic() + 2
        self._loaded(os.environ.pop("PYTV_RESTARTED", "") == "1")

        self._open_channel(self.curr_ch)

    # ── a Save in the setup page: new channels and settings, no restart ────
    def _stamp_mtime(self) -> float:
        try:
            return os.stat(self._stamp).st_mtime
        except OSError:
            return 0.0

    def _loaded(self, restarted: bool = False) -> None:
        """Tell configure.py this player has that Save (it says so)."""
        fp = os.path.join(self.ch_mgr.root_dir, LOADED_STAMP)
        try:
            with open(fp + ".tmp", "w", encoding="utf-8") as f:
                json.dump({"stamp": self._stamp_seen, "restarted": restarted,
                           "pid": os.getpid(), "local": True}, f)
            os.replace(fp + ".tmp", fp)
        except OSError:
            pass

    @staticmethod
    def _shape(chan):
        return (chan.files, chan.durations_us) if chan else None

    def _check_saved(self) -> bool:
        """Every 2 s: after a Save, carry on with the new channels and
        settings (the picture only reloads if this channel's videos
        changed).  Returns True to restart: the code was updated."""
        now = time.monotonic()
        if now < self._stamp_next:
            return False
        self._stamp_next = now + 2
        m = self._stamp_mtime()
        if m == self._stamp_seen:
            return False
        self._stamp_seen = m
        if code_changed(CODE_AT_START):
            return True
        try:
            new = ChannelManager(self.ch_mgr.root_dir)
        except Exception as e:                  # keep playing the old ones
            print(f"Channel reload failed: {e}", flush=True)
            return False
        old, self.ch_mgr = self.ch_mgr, new
        print(f"Channels reloaded ({len(new.channels)} channels)", flush=True)
        if new.captions_default != old.captions_default:
            self.show_captions = new.captions_default
        if self.phase == "static" and self.next_ch not in new.channels:
            self.next_ch = new.min_ch           # where it was going is gone
        if self.phase == "normal":
            if self.curr_ch not in new.channels:
                self.curr_ch = new.min_ch
                self._open_channel(self.curr_ch)
            elif self._shape(new.channels.get(self.curr_ch)) != \
                    self._shape(old.channels.get(self.curr_ch)):
                self.curr_path = ""             # its videos changed: open the new one
                self._open_channel(self.curr_ch, overlay=False)
        self._pause_key = None
        self._dirty = True
        self._loaded()
        try:                            # browsers on its web remote (:8080) too
            import web_player
            web_player.BROADCAST.post(web_player.versions(new))
        except Exception:               # noqa: BLE001
            pass
        return False

    # ── path/offset --------------------------------------------------------
    def _path_off(self, ch: int, when: float):
        """
        Return (path, offset-in-seconds) for channel *ch* at wall-clock
        time *when*, honouring the runtime-adjustable self.time_offset.
        """
        effective_ref = self.ref_time + self.time_offset      # ← updated each call

        chan = self.ch_mgr.channels.get(ch)
        if not chan or not chan.files:                        # static loop
            off = ((when - effective_ref) % self.static_len) if self.static_len else 0.0
            return self.static_fp, off

        # NORMAL CHANNEL: use the shifted reference here too
        off = self.ch_mgr.offset(ch, when, effective_ref)
        # an original deleted after web_copies.py copied it plays its copy
        return playable(chan.path) if chan.path != PAUSE_SENTINEL else chan.path, off

    def _open_channel(self, ch: int, overlay: bool = True):
        # The player is told *when* this offset is due and locks to the wall
        # clock from there, so open/seek latency doesn't become drift.
        now = time.time()
        path, off = self._path_off(ch, now)
        if path not in (PAUSE_SENTINEL, self.static_fp):
            self.player.open(path, off, at=now)
        else:
            self.player.close()
        self.curr_path = path
        self._dirty = True
        if overlay:
            self.overlay_expire = time.time() + config.OVERLAY_DURATION

    # ── static-masked transition -----------------------------------------
    def _begin_static(self, dest: int):
        # cut to static on the same pipeline; position is random, so a fast
        # keyframe seek is fine here
        off = random.uniform(0.0, max(0.0, self.static_len - self.min_static))
        self.player.open(self.static_fp, off, accurate=False)
        self.player.set_volume(1.0)

        self.phase        = "static"
        self.static_start = time.time()
        self.next_ch      = dest
        self.tid         += 1
        self.overlay_expire = time.time() + config.OVERLAY_DURATION

    def _maybe_finish_static(self):
        if self.phase != "static":
            return
        if time.time() - self.static_start < self.min_static:
            return

        # swap into the destination channel, at the position that is
        # correct *now* (the static open may have taken a while)
        self.curr_ch = self.next_ch
        self.phase   = "normal"
        self.title_at = time.time()
        self._open_channel(self.curr_ch, overlay=False)

    # ── main loop ---------------------------------------------------------
    def _draw_captions(self) -> None:
        """The current .srt line over the video, timed by the schedule (the
        video is locked to it), so it matches the browser player."""
        chan = self.ch_mgr.channels.get(self.curr_ch)
        path = self.curr_path
        w, h = self.display.size
        if time.time() < self._cc_toast:            # brief "Captions on/off"
            msg = f"Captions {'on' if self.show_captions else 'off'}"
            size = h // 24
            key = ("cctoast", msg, size)
            make = lambda: text_image(msg, get_font(size), (0, 255, 0),
                                      pad=(size // 2, size // 4))
            tw, _ = self.display.measure(key, make)
            self.display.draw_image(key, make, (w - tw) // 2, 10)
        if not self.show_captions or not chan or not chan.captions \
                or path in (None, PAUSE_SENTINEL, self.static_fp):
            return
        cues = captions.cues_for(path)
        if not cues:
            return
        _, off = self._path_off(self.curr_ch, time.time())
        text = captions.cue_at(cues, off)
        if not text:
            return
        style = self.ch_mgr.caption_style           # colour and outline, all channels
        key = ("cap", text, chan.caption_font, chan.caption_size, w, h,
               tuple(sorted(style.items())))
        make = lambda: captions.caption_image(text, chan.caption_font,
                                              chan.caption_size, w, h, style)
        cw, chh = self.display.measure(key, make)
        self.display.draw_image(key, make, (w - cw) // 2, h - chh - int(h * 0.06))

    def run(self):
        running = True
        restart = False
        while running:
            if self._check_saved():
                restart, running = True, False
                break
            for key in self.display.keys():
                EventManager.handle(key, self.phase, self.curr_ch, self.ch_mgr)

            # NEW: drain external queue (non-blocking)
            while (act := EventManager.poll()):
                t = act["type"]
                if t == "quit":
                    running = False
                elif t == "toggle_overlay":
                    self.force_overlay ^= True
                elif t == "toggle_captions":
                    self.show_captions = not self.show_captions
                    self._cc_toast = time.time() + 1.5
                    self._dirty = True
                elif t == "switch_channel":
                    dest = act["to"]
                    if dest == "next":
                        dest = self.ch_mgr.next(self.curr_ch)
                    elif dest == "prev":
                        dest = self.ch_mgr.prev(self.curr_ch)
                    if dest in self.ch_mgr.channels:      # not the browser's guide
                        self._begin_static(dest)
                elif t == "toggle_fullscreen":
                    if getattr(config, "HEADLESS", False):
                        continue                # no real display to toggle
                    self.display.toggle_fullscreen()
                    config.FULLSCREEN = self.display.fullscreen
                    self._dirty = True
                elif t == "adjust_offset":
                    # 1) bump the global skew
                    self.time_offset += act.get("delta", 0.0)

                    # 2) recompute where the play-head should sit *now*
                    now = time.time()
                    path, off = self._path_off(self.curr_ch, now)

                    # 3) if we crossed into another file, open it; otherwise just seek
                    if path != self.curr_path:
                        self.curr_path = path
                        if path not in (PAUSE_SENTINEL, self.static_fp):
                            self.player.open(path, off, at=now)
                        else:
                            self.player.close()  # static or pause sentinel
                    else:
                        self.player.seek_to(off, at=now)  # same file → re-lock
                    self._dirty = True

            if self.phase == "normal":
                p_now, _ = self._path_off(self.curr_ch, time.time())
                if p_now != self.curr_path:
                    self._open_channel(self.curr_ch)
            else:
                self._maybe_finish_static()

            # Only redraw when something changed: a new video frame, the
            # overlay (which needs the frame underneath redrawn), or a new
            # pause card.  Between video frames the loop just sleeps.
            new_frame = self.player.poll()
            show = self.force_overlay or (time.time() < self.overlay_expire)
            # the channel's title, for a few seconds after tuning in (it fades:
            # redrawn every frame meanwhile)
            # (and the line under it: the video's own, as long into it as this)
            clip = (None, None)
            if self.phase == "normal" and self.curr_ch in self.ch_mgr.channels:
                off = self._path_off(self.curr_ch, time.time())[1]   # sets .path
                clip = (self.ch_mgr.channels[self.curr_ch].path, off)
            titling = self.phase == "normal" and title_showing(
                self.ch_mgr, self.curr_ch, time.time() - self.title_at, *clip)

            # (during a static burst the static video plays, even if the
            # channel we left was on a pause card)
            if self.phase == "normal" and self.curr_path == PAUSE_SENTINEL:
                key = _pause_card_key(self.ch_mgr, self.curr_ch,
                                      self.ref_time + self.time_offset)
                if key != self._pause_key or self._dirty or show or titling or self._overlay_shown:
                    self._pause_key = key
                    _draw_pause_card(self.display, self.ch_mgr, self.curr_ch,
                                     self.ref_time + self.time_offset)
                    redraw = True
                else:
                    redraw = False
            else:
                self._pause_key = None
                redraw = new_frame or self._dirty or show or titling or self._overlay_shown
                if redraw:
                    render_frame(self.display, self.player.frame)
                    if self.phase == "normal":
                        self._draw_captions()

            badge_ch = self.curr_ch if self.phase == "normal" else self.next_ch
            if titling and redraw:
                draw_title(self.display, self.curr_ch, self.ch_mgr, time.time() - self.title_at, *clip)
            if show and redraw:
                draw_overlay(
                    self.display,
                    self.curr_ch if self.phase == "normal" else self.next_ch,
                    self.ch_mgr,
                    self.ref_time,
                    time.time() - self.static_start if self.phase == "static" else 0.0,
                    self.phase == "static",
                    self.time_offset,
                    self.clock.ms(),
                )
            elif redraw and badge_always(self.ch_mgr, badge_ch):
                draw_badge(self.display, badge_ch, self.ch_mgr)
            self._overlay_shown = show or titling
            self._dirty = False

            if redraw:
                self.display.present()
            self.clock.tick(config.FPS)

        self.player.close()
        self.display.close()
        if restart:                    # same process, the updated code
            print("Restarting: the player's code was updated", flush=True)
            os.environ["PYTV_RESTARTED"] = "1"
            os.execv(sys.executable, [sys.executable] + sys.argv)


if __name__ == "__main__":
    TVEmulator().run()
