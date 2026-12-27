#!/usr/bin/env python3
"""
app.py – single-playbin static-burst edition (with EventManager)

Plays movies and static bursts using a single VideoPlayer.  All audio goes
through the same GStreamer sink.  Input is dispatched by events.py.
"""
from __future__ import annotations

import json, math, os, random, sys, time
from typing import Optional

import gi  # silence version warning
gi.require_version("Gst", "1.0")
from gi.repository import Gst

from static_gl import GpuStatic
from tuning_model import TuneIn

STATIC_MAX = 8.0     # s: a change-over waits this long past its time for the channel (as the browser)
from static_sound import StaticSound

import config
from channel_manager import (ChannelManager, PAUSE_SENTINEL, CHANGED_STAMP, LOADED_STAMP,
                             TITLE_POS, code_changed, code_files, static_video_problem)
from ordering         import local_file
from display          import Display, FrameClock, get_font, text_image
from overlays         import badge_always, draw_badge, draw_notice, draw_overlay, draw_title, title_showing
import captions
import cards
import notice
from renderer         import render_frame
from video_player     import VideoPlayer
from events           import EventManager    # ← new import
from local_guide      import LocalGuide, guide_rows


GUIDE_PATH = "<guide>"            # what "plays" on a guide channel: nothing, it is drawn


CODE_AT_START = code_files()      # to notice updated code (a Save then restarts)


# ── helpers ────────────────────────────────────────────────────────────────
def _probe_len(fp: str) -> float:
    """Best-effort clip length in seconds (0.0 on failure) – the playlist
    builder's own measure (a container's length is in AV_TIME_BASE, not
    the stream's time base: a card's sound was cut at the wrong place)."""
    from playlist_builder import _probe_duration_us
    return _probe_duration_us(fp) / 1_000_000


def _card_now(ch_mgr: ChannelManager, ch: int, ref_time: float, when: float | None = None):
    """The card due on channel *ch*: (channel, index, seconds into it, its
    template), or None (no card now)."""
    chan = ch_mgr.channels.get(ch)
    if not chan or not chan.total_us:
        return None
    idx, off_us = ch_mgr.locate(ch, time.time() if when is None else when, ref_time)   # the one rule
    if chan.files[idx] != PAUSE_SENTINEL:
        if not ch_mgr.missing(chan.files[idx]):
            return None
        tpl, words = ch_mgr.holder(chan, idx)          # a video that isn't here: its time is held
        if len(chan.card_texts) == len(chan.files):
            chan.card_texts[idx] = words
        return chan, idx, off_us / 1_000_000, {**tpl, "sec": chan.durations_us[idx] / 1_000_000}
    tpl = ch_mgr.card_templates.get(chan.cards[idx] if idx < len(chan.cards) else "") \
        or ch_mgr.card_templates[cards.DEFAULT_TEMPLATE]
    return chan, idx, off_us / 1_000_000, tpl


def _card_live(card) -> tuple:
    """What changes while a card shows: its fade, the clock, the countdown."""
    chan, idx, t, tpl = card
    left = chan.durations_us[idx] / 1_000_000 - t
    return (round(cards.alpha(t, tpl), 2), time.strftime("%H:%M"), math.ceil(left - 1e-6))


def _pause_card_key(ch_mgr: ChannelManager, ch: int, ref_time: float):
    """Identifies the card on screen now: it is drawn again when this changes."""
    card = _card_now(ch_mgr, ch, ref_time)
    if card is None:
        return (ch, -1)
    return (ch, card[1]) + _card_live(card)


def _card_image(fp: str, w: int, h: int, fit: str = "contain"):
    """The card image scaled to fit the screen (aspect kept; "cover": to
    fill it, cut to the screen), as RGBA."""
    from PIL import Image
    try:
        img = Image.open(fp)
        img.load()
    except Exception:                              # unreadable: no card
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    img = img.convert("RGBA")
    s = (max if fit == "cover" else min)(w / img.width, h / img.height)
    img = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)
    if fit == "cover":
        x, y = (img.width - w) // 2, (img.height - h) // 2
        img = img.crop((max(0, x), max(0, y), max(0, x) + min(w, img.width), max(0, y) + min(h, img.height)))
    return img


def _solid(color: str, w: int, h: int):
    from PIL import Image
    n = int(color[1:], 16)
    return Image.new("RGBA", (w, h), (n >> 16 & 255, n >> 8 & 255, n & 255, 255))


def _text_font(ch_mgr: ChannelManager, name: str | None) -> str | None:
    return captions.font_file(ch_mgr.root_dir, name)


def _draw_pause_card(display: Display,
                     ch_mgr: ChannelManager,
                     ch: int,
                     ref_time: float) -> None:
    """The card between videos, as its template says (cards.py): its
    background, the channel's card image and its words, fading in from
    black and out to it – the browser player draws the same."""
    w, h = display.size
    display.begin()
    card = _card_now(ch_mgr, ch, ref_time)
    if card is None:
        return
    chan, idx, t, tpl = card
    a, clock, left = _card_live(card)
    if a <= 0:
        return
    key = ("cardbg", tpl["bg"], w, h)
    display.draw_image(key, lambda: _solid(tpl["bg"], w, h), 0, 0, a)

    if tpl["image"] and chan.card:
        try:
            mtime = os.path.getmtime(chan.card)
        except OSError:
            mtime = None
        if mtime is not None:
            ckey = ("card", chan.card, mtime, w, h, tpl["fit"])
            make = lambda: _card_image(chan.card, w, h, tpl["fit"])
            cw, chh = display.measure(ckey, make)
            display.draw_image(ckey, make, (w - cw) // 2, (h - chh) // 2, a)

    texts = chan.card_texts[idx] if idx < len(chan.card_texts) and chan.card_texts[idx] else []
    for b, text in zip(tpl["texts"], texts):
        text = cards.live(text, chan.durations_us[idx] / 1_000_000 - t, clock)
        if not text.strip():
            continue
        px = max(8, int(h * b["size"] / 100))
        fx, fy, ax, ay = TITLE_POS.get(b["pos"], (0.5, 0.5, 0.5, 0.5))
        bg = (*captions._rgba(b["box_color"])[:3], int(round(b["box_alpha"] * 255))) if b["box"] else (0, 0, 0, 0)
        font_fp = _text_font(ch_mgr, b["font"])
        tkey = ("cardtext", text, font_fp, px, b["color"], b["outline"], b["outline_color"], bg, ax, w)

        def make(text=text, px=px, font_fp=font_fp, b=b, bg=bg, ax=ax):
            font = captions.pil_font(font_fp, px)      # long lines wrap at 90 % of the width
            return captions.text_block(captions._wrap(text, font, int(w * 0.9 - px * 0.6)), font, b["color"], b["outline"],
                                       b["outline_color"], ax, bg, (int(px * 0.3), int(px * 0.1)))
        tw, th = display.measure(tkey, make)
        x = int(max(0, min(w - tw, fx * w - ax * tw)))
        y = int(max(0, min(h - th, fy * h - ay * th)))
        display.draw_image(tkey, make, x, y, a)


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
        self.ch_mgr    = ChannelManager(config.MOVIES_PATH, start=True)
        self.display.set_shape(self.ch_mgr.screen)   # the site's screen shape, as the browser's
        self.ref_time  = config.REFERENCE_START_TIME
        # the start channel if it is one here (as the browser player), else the first
        start = getattr(config, "START_CHANNEL", None)
        self.curr_ch   = (start if start is not None and start in self.ch_mgr.all_numbers()
                          else self.ch_mgr.min_ch)
        self.curr_path = ""
        self.playing = ""              # what curr_path is: "original", "480p copy" … (the i overlay)
        self._orig_of: dict = {}       # a copy playing → the video it stands for
        self._lf = None                # (entry's play, video, local_file()'s answer) – asked every frame
        self._cues = None              # (entry's play, video, its caption cues)

        # static resources ------------------------------------------------
        self.static_fp  = os.path.join(self.ch_mgr.root_dir, "static_video.mp4")
        own_static = os.path.isfile(self.static_fp)
        if not own_static:              # none made here: the short one that comes with PyTV
            self.static_fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "media", "static_video.mp4")
        self.static_len = _probe_len(self.static_fp)
        self.min_static = getattr(config, "STATIC_BURST_SEC", 1.0)
        # the change-over drawn live (snow on the GPU, hiss and hum made):
        # None → static_video.mp4 is played instead (also on old graphics,
        # where drawing it would be too much: display.legacy)
        self.gstatic = (GpuStatic.create(self.display.ctx, self.display.gles)
                        if getattr(config, "GPU_STATIC", True) and not self.display.legacy else None)
        self.ssound = StaticSound() if self.gstatic else None
        self._live_burst = None            # the look of a live change-over, while one is on
        self._pending = None               # the video loading behind it (player.load)
        self._tune = None                  # a receiver tuning in: its model, the two players
        # the second player: the next channel loads in it (made now – making
        # one takes a moment, not to be spent at a key press)
        self._spare = VideoPlayer() if self.gstatic is not None else None
        self._fade = None                  # (start, sec): the picture fading in after a "fade"
        why = None if self.gstatic or not own_static else static_video_problem(self.static_fp, self.ch_mgr.transition)
        if why:                                     # says so once; the video is left as it is
            print(f"Note: {why}", flush=True)

        # transition / overlay -------------------------------------------
        self.phase          = "normal"     # normal | static
        self.static_start   = 0.0
        self.next_ch: Optional[int] = None
        self.tid            = 0
        self.overlay_expire = time.time() + config.OVERLAY_DURATION
        self.force_overlay  = False
        self.show_captions  = self.ch_mgr.captions_default   # "c" switches
        self._cc_toast      = 0.0                             # "Captions on/off" until
        self._toast_msg     = ""                              # what it says
        self.volume         = 1.0                             # the remote's (or +/−) volume, 0–1
        self.muted          = False                           # m / the remote's mute
        self._base_vol      = 1.0                             # what is playing wants (a card's sound: less)
        self.title_at       = time.time()                     # tuned in: the title shows
        self._overlay_shown = False
        self._pause_key     = None
        self._sound_len: dict = {}             # cards' sounds: their length
        self._song_again = None                # when a hold song starts over
        self.guide          = LocalGuide()                    # the Guide and Today channels
        self._guide_rows    = None                            # (ch_mgr, its rows)
        if not hasattr(config, "SHOW_OVERLAYS"):
            config.SHOW_OVERLAYS = False

        # the setup page's Save (configure.py touches movies/.pytv-changed)
        self._stamp      = os.path.join(self.ch_mgr.root_dir, CHANGED_STAMP)
        self._stamp_seen = self._stamp_mtime()
        self._stamp_next = time.monotonic() + 2
        self._notice = notice.Watch(self.ch_mgr.root_dir, getattr(config, "NOTICE_URL", ""))
        self._note = None                       # the message on screen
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
        """What decides where the channel is: a change means reopen."""
        return (chan.files, chan.durations_us, chan.shift_us) if chan else None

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
        self.display.set_shape(new.screen)
        self._lf = self._cues = None
        print(f"Channels reloaded ({len(new.channels)} channels)", flush=True)
        if new.captions_default != old.captions_default:
            self.show_captions = new.captions_default
        if self.phase == "static" and self.next_ch not in new.all_numbers():
            self.next_ch = new.min_ch           # where it was going is gone
        if self.phase == "normal":
            if self.curr_ch not in new.all_numbers():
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
        time *when*.
        """
        effective_ref = self.ref_time

        if ch in self.ch_mgr.guide_numbers():                 # drawn: nothing plays
            return GUIDE_PATH, 0.0
        chan = self.ch_mgr.channels.get(ch)
        if not chan or not chan.files:                        # static loop
            off = ((when - effective_ref) % self.static_len) if self.static_len else 0.0
            return self.static_fp, off

        off = self.ch_mgr.offset(ch, when, effective_ref)
        if chan.path == PAUSE_SENTINEL:
            return chan.path, off
        # config.LOCAL_QUALITY: the original or a copy of that size (a deleted
        # original always plays its copy) – the same timing either way
        # (asked again at each new entry, as the scheduler has it: a copy made
        # or an original deleted meanwhile counts from the next one)
        key = (ch, chan.play)
        if self._lf and self._lf[0] == key:
            fp, self.playing = self._lf[1]
        else:
            if self.ch_mgr.missing(chan.path):      # not here: a card, as long as it lasts
                self.playing = "missing"
                return PAUSE_SENTINEL, off
            fp, self.playing = local_file(chan.path, config.LOCAL_QUALITY, self.ch_mgr.root_dir)
            self._lf = (key, (fp, self.playing))
        if fp != chan.path:                  # a copy: its captions are its original's
            if len(self._orig_of) > 4096:
                self._orig_of.clear()
            self._orig_of[fp] = chan.path
        return fp, off

    def _look_for(self, ch: int) -> dict:
        """The change-over to *ch*: its own look, else the site's (as the
        browser's lookFor)."""
        chan = self.ch_mgr.channels.get(ch)
        return getattr(chan, "transition", None) or self.ch_mgr.transition

    def _level(self) -> float:
        """The viewer's volume now (0 when muted)."""
        return 0.0 if self.muted else self.volume

    def _set_vol(self, base: float) -> None:
        """What is playing wants *base* (1.0; a card's sound its own), at
        the viewer's volume, nothing while muted."""
        self._base_vol = base
        self.player.set_volume(0.0 if self.muted else base * self.volume)
        if self.ssound is not None:
            self.ssound.set_level(self._level())

    def _sound_toast(self, msg: str) -> None:
        self._toast_msg, self._cc_toast, self._dirty = msg, time.time() + 1.5, True

    def _open_channel(self, ch: int, overlay: bool = True):
        # The player is told *when* this offset is due and locks to the wall
        # clock from there, so open/seek latency doesn't become drift.
        now = time.time()
        path, off = self._path_off(ch, now)
        if path == GUIDE_PATH:                  # a guide: silent, as in the browser
            self.player.close()
            self.guide.tuned()
        elif path not in (PAUSE_SENTINEL, self.static_fp):
            self._set_vol(1.0)
            self.player.open(path, off, at=now)
        elif path == PAUSE_SENTINEL:
            self._card_sound(ch, now)
        else:
            self.player.close()
        self.curr_path = path
        self._dirty = True
        if overlay:
            self.overlay_expire = time.time() + config.OVERLAY_DURATION

    def _card_sound(self, ch: int, now: float) -> None:
        """A card's sound (its template's, movies/sounds), from the card's
        place in the schedule – none: silence."""
        self._song_again = None
        card = _card_now(self.ch_mgr, ch, self.ref_time, now)
        fp = None
        if card and card[3]["sound"]:
            fp = os.path.join(self.ch_mgr.root_dir, cards.CARD_SOUND_DIR, card[3]["sound"])
        if not fp or not os.path.isfile(fp):
            self.player.close()
            return
        if fp not in self._sound_len:
            self._sound_len[fp] = _probe_len(fp)
        n = self._sound_len[fp] or 0.0
        t = cards.sound_at(card[3], card[2], n)
        if t is None:
            self.player.close()                 # it is over already
            return
        if card[3]["loop"] and n:               # a hold song: from the top again then
            self._song_again = now + n - t
        self._set_vol(card[3]["volume"])
        self.player.open(fp, t, at=now)

    # ── static-masked transition -----------------------------------------
    def _begin_static(self, dest: int):
        # cut to static on the same pipeline; position is random, so a fast
        # keyframe seek is fine here
        # at least as long as the browser's (the site's look, setup page)
        try:
            self.min_static = float(self.ch_mgr.transition["sec"])
        except (KeyError, TypeError, ValueError):
            pass
        look = self._look_for(dest)
        now = time.time()
        if self.gstatic is not None and look["type"] == "static" and getattr(config, "TUNE_IN", True) \
                and self._tune_begin(dest, look, now):
            pass                                # tuned in, as a receiver (_tune_tick)
        elif self.gstatic is not None:
            # drawn live: nothing to open – the channel's picture and sound stop
            self._tune_abort()
            self.min_static = float(look["sec"])
            # the channel loads behind it, aimed at the moment it ends (as the
            # browser): its first frame and sound come then, nothing waits
            self._pending = None
            end = now + self.min_static
            path, off = self._path_off(dest, end)
            if path and path not in (GUIDE_PATH, PAUSE_SENTINEL, self.static_fp):
                self.player.load(path, off, at=end)
                self._pending = path
                self._set_vol(1.0)
            else:                               # a guide, a card, nothing: opened at the end
                self.player.close()
            if look["type"] == "static":
                self.gstatic.start(look, now)
                self.ssound.on(look, self._level(), now)
            else:                               # "fade" / "cut": black, silent
                self.gstatic.stop()
                self.ssound.off(now)
            self._live_burst = look
            self._dirty = True                  # drawn now (a black one has no new frames)
        else:
            off = random.uniform(0.0, max(0.0, self.static_len - self.min_static))
            self.player.open(self.static_fp, off, accurate=False)
            self._set_vol(1.0)

        args = self._guide_args(dest)            # a guide: drawn while the static plays
        if args:
            self.guide.prepare(self.display.size, *args)

        self.phase        = "static"
        self.static_start = time.time()
        self.next_ch      = dest
        self.tid         += 1
        self.overlay_expire = time.time() + config.OVERLAY_DURATION

    # ── a receiver tuning in (tuning_model.py) ------------------------------
    def _tune_begin(self, dest: int, look: dict, now: float) -> bool:
        """The change as a receiver makes it: the station left fades into
        the snow (its picture rolls, its sound into the hiss) while the next
        channel loads in the second player, aimed at the moment its station
        starts to come through; its sound comes before its picture, colour
        last – every change a little different.  False: not for this
        destination (a guide, a card, nothing there)."""
        m = TuneIn(look.get("standard", ""), float(look["sec"]), float(look.get("audio_fade", 0.5)))
        t0 = now
        t = self._tune
        if t is not None:
            # a change during a change: the station heard most is the one left,
            # from as far gone as it is
            s = t["s"]
            new_on = t["new"].frame is not None and not t["new"].loading and s["new_vol"] >= s["old_vol"]
            keep = t["new"] if new_on else t["old"]
            level = (s["new_vol"] / max(t["model"].loud, 1e-6)) if new_on else s["old_vol"]
            if new_on:
                if t["old"] is not None:
                    t["old"].close()
                self.player, self._spare = t["new"], self.player
            else:
                t["new"].close()
            if keep is None:
                level = 0.0
            x = 0.0                             # where the model's departure is that far
            while x < m.fade_out * 1.5 and m.at(x)["old_vol"] > level:
                x += 0.01
            m._state = None
            t0 = now - x
        first = m.first_after()               # when the new station can first be noticed
        arrive = t0 + m.t_arrive + max(0.0, first - 0.05)
        path, off = self._path_off(dest, arrive)
        if not path or path in (GUIDE_PATH, PAUSE_SENTINEL, self.static_fp):
            self._tune_abort()
            return False
        if self._spare is None:
            self._spare = VideoPlayer()
        new = self._spare
        new.set_volume(0.0)
        new.load(path, off, at=arrive)
        self._last_tune = (m, None)            # the "i" panel: its numbers, worked out when asked
        self._tune = {"model": m, "t0": t0, "old": self.player if self.player.path else None,
                      # a card on the channel left: it fades into the snow as a picture would
                      "old_card": self.curr_ch if (t is None and self.curr_path == PAUSE_SENTINEL) else None,
                      "old_base": self._base_vol, "new": new, "path": path,
                      "phase": random.random(), "s": m.at(now - t0),
                      "clean": m._clean_after(), "first": first}
        self.min_static = m.sec
        self.gstatic.start(look, now)
        self.ssound.on(look, self._level(), now)
        self.ssound.follow(self._tune["s"]["hiss"], now)
        self._live_burst = look
        self._pending = None
        self._dirty = True
        return True

    def _tune_tick(self, now: float) -> None:
        """The model a frame on: the volumes, the hiss; the station left
        closed once it is gone; the next one's arrival held while it is
        not there yet (it is aimed again, still at the schedule's place)."""
        t = self._tune
        m, new = t["model"], t["new"]
        x = now - t["t0"]
        if (new.loading or new.frame is None) and new.path and x > m.t_arrive + t["first"] - 0.02 \
                and x < m.sec + STATIC_MAX:
            if not t.get("hurried"):               # late: once it is there, it settles faster
                t["hurried"] = True
                m.hurry(max(0.25, m.fade_in * 0.6))
                t["first"], t["clean"] = m.first_after(), m._clean_after()
            m.t_arrive = x + 0.02 - t["first"]      # not there yet: it comes in a moment later
        s = t["s"] = m.at(x)
        lv = self._level()
        if t["old"] is not None:
            t["old"].set_volume(lv * t["old_base"] * s["old_vol"])
            if x > m.fade_out and s["old_vol"] < 0.002 and (s["new_picture"] or s["picture"] < 0.002):
                t["old"].close()                # gone: no more decoding
                t["old"] = None
        new.set_volume(lv * s["new_vol"])
        self.ssound.follow(s["hiss"], now)

    def _tune_done(self, now: float) -> bool:
        t = self._tune
        m, s, x = t["model"], t["s"], now - t["t0"]
        if not t["new"].path or x > m.sec + STATIC_MAX:
            return True                         # it failed, or never came: opened at the end
        return (not t["new"].loading and t["new"].frame is not None and s["new_picture"]
                and x >= m.t_arrive + t["clean"] and s["chroma"] > 0.9 and abs(s["roll"]) < 0.003)

    def _tune_end(self, now: float) -> bool:
        t, self._tune = self._tune, None
        other = self.player if self.player is not t["new"] else self._spare
        if other is not None:
            other.close()
        self.player, self._spare = t["new"], other
        self.display.set_tune()
        self.gstatic.stop()
        self.ssound.off(now)
        self._live_burst = None
        self._dirty = True
        if self.player.path and not self.player.loading:
            self._base_vol = t["model"].loud    # this change's loudness, kept
            self.player.set_volume(self._level() * self._base_vol)
            self.curr_path = t["path"]
            return True
        return False

    def _tune_abort(self) -> None:
        """A change that is no tune-in: the next one's player stopped."""
        t, self._tune = self._tune, None
        if t is None:
            return
        t["new"].close()
        if t["old"] is not None and t["old"] is not self.player:
            t["old"].close()
        self.display.set_tune()

    def _maybe_finish_static(self):
        if self.phase != "static":
            return
        now = time.time()
        if self._tune is not None:
            if not self._tune_done(now):
                return
            ok = self._tune_end(now)
            self.curr_ch = self.next_ch
            self.phase = "normal"
            self.title_at = now
            if not ok:
                self._open_channel(self.curr_ch, overlay=False)
            return
        if now - self.static_start < self.min_static:
            return
        # the channel loading behind it: the change-over goes on until its
        # first frame is there (at most STATIC_MAX longer, then opened here)
        if self._pending and self.player.path == self._pending and \
                (self.player.loading or self.player.frame is None) and \
                now - self.static_start < self.min_static + STATIC_MAX:
            return

        # swap into the destination channel, at the position that is
        # correct *now* (the static open may have taken a while)
        fade = 0.0
        if self._live_burst is not None:
            self.ssound.off(now)
            self.gstatic.stop()
            if self._live_burst["type"] == "fade":
                fade = float(self._live_burst.get("fade_in", 0.0))
            self._live_burst = None
        self.curr_ch = self.next_ch
        self.phase   = "normal"
        self.title_at = now
        if self._pending and self.player.path == self._pending and not self.player.loading:
            self.curr_path = self._pending      # already playing, from the right moment
            self._dirty = True
        else:
            self._open_channel(self.curr_ch, overlay=False)
        self._pending = None
        # "fade": the picture comes up out of black (the browser's fade_in)
        self._fade = (now, fade) if fade > 0 else None

    # ── main loop ---------------------------------------------------------
    def _draw_captions(self, off: float) -> None:
        """The current .srt line over the video, timed by the schedule (the
        video is locked to it, *off* s into it), so it matches the browser
        player."""
        chan = self.ch_mgr.channels.get(self.curr_ch)
        path = self.curr_path
        w, h = self.display.size
        if time.time() < self._cc_toast:            # brief "Captions on/off"
            msg = self._toast_msg
            size = h // 24
            key = ("cctoast", msg, size)
            make = lambda: text_image(msg, get_font(size), (0, 255, 0),
                                      pad=(size // 2, size // 4))
            tw, _ = self.display.measure(key, make)
            self.display.draw_image(key, make, (w - tw) // 2, 10)
        if not self.show_captions or not chan or not chan.captions \
                or path in (None, PAUSE_SENTINEL, self.static_fp):
            return
        key = (self.curr_ch, chan.play, path)        # read again at each new entry
        if not (self._cues and self._cues[0] == key):
            self._cues = (key, captions.cues_for(self._orig_of.get(path, path)))
        cues = self._cues[1]
        if not cues:
            return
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

    def _guide_args(self, ch: int):
        """What the guide channel *ch* is drawn from (None: not a guide)."""
        kind = self.ch_mgr.guide_numbers().get(ch)
        if not kind:
            return None
        if not self._guide_rows or self._guide_rows[0] is not self.ch_mgr:
            self._guide_rows = (self.ch_mgr, guide_rows(self.ch_mgr, PAUSE_SENTINEL,
                                                        getattr(config, "GUIDE_HIDDEN", [])))
        g = self.ch_mgr.today if kind == "today" else self.ch_mgr.guide
        first = self.ch_mgr.channels.get(self.ch_mgr.min_ch)
        return (g, kind == "today", self._guide_rows[1], time.time(), self.ref_time,
                self.ch_mgr.root_dir, (first.badge.get("pos") if first else None) or "tr", ch)

    def _tech_lines(self, now: float) -> list[str]:
        """The "i" panel's second half, as the browser's: the picture, sync,
        frame timing, the clock, the last change – updated twice a second."""
        c = getattr(self, "_tech", None)
        if c and now - c[0] < 0.5:
            return c[1]
        import chrony_status
        L: list[str] = []
        p, d = self.player, self.display
        size = "–"
        try:
            st = p.frame.get_caps().get_structure(0) if p.frame is not None else None
            if st is not None:
                ok, n, dn = st.get_fraction("framerate")
                fps = f" {n / dn:.3g} fps" if ok and dn else ""
                size = f"{st.get_value('width')}×{st.get_value('height')}{fps} {st.get_value('format')}"
        except Exception:               # noqa: BLE001
            pass
        L.append(f"picture {size}  ({self.playing or 'original'}; local: no scaling)")
        a = f"{d.aspect:.3g}" if d.aspect else "whole"
        L.append(f"screen {d.size[0]}×{d.size[1]} of {d.full[0]}×{d.full[1]}  shape {a} {d.fit}")
        err = "–"
        if self.phase == "normal" and p.path and not p.loading and self.curr_ch in self.ch_mgr.channels:
            fp, off = self._path_off(self.curr_ch, now)
            if fp and os.path.basename(str(fp)) == os.path.basename(p.path):
                err = f"{(p.get_position_sec() - off) * 1000:+.1f} ms"
        L.append(f"position vs schedule {err}  load lead {p._lead * 1000:.0f} ms"
                 f"  audio {getattr(config, 'AUDIO_SLAVE_METHOD', 'skew')}")
        late = sorted(self.clock.late)
        if late:
            L.append(f"frame timing {getattr(config, 'FPS', 50)} fps  late median {late[len(late) // 2] * 1000:.1f} ms,"
                     f" p95 {late[int(len(late) * 0.95)] * 1000:.1f} ms")
        ch = chrony_status.peek()
        L.append("clock chrony: " + ("…" if ch is None else "n/a" if not ch.get("available") else
                 f"{'synced' if ch.get('synced') else 'NOT synced'}, offset {ch.get('offset_ms')} ms,"
                 f" max error {ch.get('max_error_ms')} ms"))
        L.append(f"change-over {'tuned in' if self.gstatic is not None and getattr(config, 'TUNE_IN', True) else 'snow' if self.gstatic is not None else 'static video'}"
                 f"  volume {self._level() * 100:.0f} %")
        lt = getattr(self, "_last_tune", None)
        if lt:
            m, sm = lt
            if sm is None:
                import copy
                sm = copy.copy(m).summary()     # a copy: a change still under way keeps its own state
                self._last_tune = (m, sm)
            lead = f"{sm['lead'] * 1000:.0f} ms" if sm.get("lead") is not None else "–"
            L.append(f"last change  fades {m.fade_out * 1000:.0f}/{m.fade_in * 1000:.0f} ms"
                     f"  heard before seen {lead}  loudness {sm['loud_db']:+.1f} dB")
        self._tech = (now, L)
        return L

    def _draw_guide(self) -> None:
        """The Guide or Today channel (local_guide.py: as the browser's)."""
        args = self._guide_args(self.curr_ch)
        if args:
            self.display.begin()
            self.guide.draw(self.display, *args)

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
                    self._sound_toast(f"Captions {'on' if self.show_captions else 'off'}")
                elif t in ("set_volume", "adjust_volume"):
                    v = act.get("level") if t == "set_volume" else self.volume + act.get("delta", 0.0)
                    if isinstance(v, (int, float)) and math.isfinite(v):
                        self.volume = round(min(1.0, max(0.0, v)), 2)
                        self.muted = False          # turning it up or down brings the sound back
                        self._set_vol(self._base_vol)
                        self._sound_toast(f"Volume {round(self.volume * 100)} %")
                elif t == "mute":
                    on = act.get("on")
                    self.muted = (not self.muted) if on is None else bool(on)
                    self._set_vol(self._base_vol)
                    self._sound_toast("Sound off" if self.muted
                                      else f"Sound on · {round(self.volume * 100)} %")
                elif t == "switch_channel":
                    dest = act["to"]
                    if dest == "next":
                        dest = self.ch_mgr.next(self.curr_ch, True)
                    elif dest == "prev":
                        dest = self.ch_mgr.prev(self.curr_ch, True)
                    if dest in self.ch_mgr.all_numbers():  # a channel, or a guide
                        self._begin_static(dest)
                elif t == "toggle_fullscreen":
                    if getattr(config, "HEADLESS", False):
                        continue                # no real display to toggle
                    self.display.toggle_fullscreen()
                    config.FULLSCREEN = self.display.fullscreen
                    self._dirty = True

            # where the channel is: asked once a frame (it sets chan.path too)
            off_now = 0.0
            if self.phase == "normal":
                p_now, off_now = self._path_off(self.curr_ch, time.time())
                if p_now != self.curr_path:
                    self._open_channel(self.curr_ch)
                    off_now = self._path_off(self.curr_ch, time.time())[1]
            else:
                self._maybe_finish_static()
                if self.phase == "normal":          # it just ended: the new channel's
                    off_now = self._path_off(self.curr_ch, time.time())[1]

            # Only redraw when something changed: a new video frame, the
            # overlay (which needs the frame underneath redrawn), or a new
            # pause card.  Between video frames the loop just sleeps.
            new_frame = self.player.poll()
            now_t = time.time()
            if self._tune is not None and self.phase == "static":
                for p_ in (self._tune["old"], self._tune["new"]):
                    if p_ is not None and p_ is not self.player:
                        p_.poll()
                self._tune_tick(now_t)
                # drawn at the snow's rate (the standard's: 25/30 a second) –
                # the station's picture through it too, its newest frame
                new_frame = self.gstatic.frame_due(now_t)
            if self.ssound is not None:
                self.ssound.tick(now_t)         # its fades; paused when silent
            burst = self._live_burst
            if burst is not None and burst["type"] == "static" and self.gstatic.frame_due(now_t):
                new_frame = True                # new snow (the standard's rate)
            if self._fade is not None:
                new_frame = True                # the fade moves every pass
            show = self.force_overlay or (time.time() < self.overlay_expire) \
                or self.curr_ch is None         # no channels: said (draw_overlay)
            # the channel's title, for a few seconds after tuning in (it fades:
            # redrawn every frame meanwhile)
            # (and the line under it: the video's own, as long into it as this)
            clip = (None, None)
            if self.phase == "normal" and self.curr_ch in self.ch_mgr.channels:
                clip = (self.ch_mgr.channels[self.curr_ch].path, off_now)
            titling = self.phase == "normal" and title_showing(
                self.ch_mgr, self.curr_ch, time.time() - self.title_at, *clip)
            # what changes from frame to frame: a fading title, the "i"
            # panel's clock; a badge alone is the same until it goes
            panel = self.force_overlay or bool(config.SHOW_OVERLAYS)   # "i", or with every badge
            live = titling or (show and panel)
            note = self._notice.now()           # a message on all screens
            if note != self._note:
                self._note, self._dirty = note, True
            changed = (show or titling) != self._overlay_shown

            # (during a static burst the static video plays, even if the
            # channel we left was on a pause card)
            if self.phase == "normal" and self.curr_path == GUIDE_PATH:
                self._draw_guide()              # it rolls: every frame
                redraw = True
            elif self.phase == "normal" and self.curr_path == PAUSE_SENTINEL:
                if self._song_again and time.time() >= self._song_again:
                    self._card_sound(self.curr_ch, time.time())      # its hold song, from the top
                key = _pause_card_key(self.ch_mgr, self.curr_ch,
                                      self.ref_time)
                if key != self._pause_key or self._dirty or live or changed:
                    self._pause_key = key
                    _draw_pause_card(self.display, self.ch_mgr, self.curr_ch,
                                     self.ref_time)
                    redraw = True
                else:
                    redraw = False
            else:
                self._pause_key = None
                redraw = new_frame or self._dirty or live or changed
                if redraw and self._tune is not None and self.phase == "static":
                    t_ = self._tune
                    s_ = t_["s"]
                    self.display.begin()
                    src = t_["new"] if s_["new_picture"] else t_["old"]
                    frame = src.frame if src is not None and src.path else None
                    card = (not s_["new_picture"] and t_["old_card"] is not None
                            and s_["picture"] > 0.002)
                    if card:                    # the card left, under the snow
                        _draw_pause_card(self.display, self.ch_mgr, t_["old_card"], self.ref_time)
                        frame = None
                    if self.display.ctx is not None:
                        if frame is not None:   # the station, as the set shows it
                            self.display.set_tune(s_["roll"], s_["chroma"], s_["bright"], s_["tear"],
                                                  t_["phase"] + 1.7 * (now_t - t_["t0"]))
                            render_frame(self.display, frame)
                            self.display.set_tune()
                        self.gstatic.draw(self.display.framebuffer(), self.display.size, now_t,
                                          mix=s_["snow"] if frame is not None or card else 1.0,
                                          view=self.display.view)
                elif redraw and self._live_burst is not None and self.phase == "static":
                    self.display.begin()            # black ("fade", "cut"), and the snow on it
                    if self._live_burst["type"] == "static" and self.display.ctx is not None:
                        self.gstatic.draw(self.display.framebuffer(), self.display.size, now_t,
                                          view=self.display.view)
                elif redraw:
                    render_frame(self.display, self.player.frame)
                    if self._fade is not None:
                        k = (now_t - self._fade[0]) / self._fade[1]
                        if k >= 1.0:
                            self._fade = None
                        else:
                            self.display.shade(1.0 - k)
                    if self.phase == "normal":
                        self._draw_captions(off_now)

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
                    self.clock.ms(),
                    self.playing,
                    extra=self._tech_lines(time.time()) if panel else None,
                    panel=panel,
                )
            elif redraw and badge_always(self.ch_mgr, badge_ch):
                draw_badge(self.display, badge_ch, self.ch_mgr)
            if note and redraw:
                draw_notice(self.display, note, self.ch_mgr.words_font)
            self._overlay_shown = show or titling
            self._dirty = False

            if redraw:
                self.display.present()
            self.clock.tick(config.FPS)

        self.player.close()
        if self._spare is not None:
            self._spare.close()
        if self.ssound is not None:
            self.ssound.close()
        self.display.close()
        if restart:                    # same process, the updated code
            print("Restarting: the player's code was updated", flush=True)
            os.environ["PYTV_RESTARTED"] = "1"
            os.execv(sys.executable, [sys.executable] + sys.argv)


if __name__ == "__main__":
    TVEmulator().run()
