"""
overlays.py

Overlay renderer for the fake-TV emulator (Pillow text, drawn by display.py).
"""

from __future__ import annotations

import os
import time
import config
from channel_manager import (timeline_id, BADGE_DEFAULT, PAUSE_SENTINEL, TITLE_FADE, TITLE_POS,
                             badge_text)
import captions


# ── colours ────────────────────────────────────────────────────────────────
WHITE = (255, 255, 255)
RED   = (255,  50, 50)
YEL   = (200, 200, 50)
BG    = (0, 0, 0, 180)

if not hasattr(config, "SHOW_OVERLAYS"):
    config.SHOW_OVERLAYS = False
if not hasattr(config, "STATIC_BURST_SEC"):
    config.STATIC_BURST_SEC = 0.50



# ── fonts ──────────────────────────────────────────────────────────────────
# Monospace Pillow fonts, cached by size (display.get_font).  Text is drawn
# into small images that the display keeps as textures, keyed by content, so
# unchanged text is not re-rendered.
from display import get_font, text_image   # noqa: E402


def _boxed(display, text: str, font, pt: int, color, x, y, anchor="tl"):
    """Draw *text* on a translucent box; returns its (w, h)."""
    key = ("box", text, pt, color)
    make = lambda: text_image(text, font, color, BG, pad=(pt // 6, pt // 10))
    w, h = display.measure(key, make)
    if anchor[1] == "r":
        x -= w
    if anchor[0] == "b":
        y -= h
    display.draw_image(key, make, x, y)
    return w, h


# ── helpers ────────────────────────────────────────────────────────────────
def _rgb(hex_: str) -> tuple[int, int, int]:
    n = int(hex_[1:], 16)
    return (n >> 16 & 255, n >> 8 & 255, n & 255)


def draw_notice(display, n: dict, font_path) -> None:
    """A message on all screens (notice.py), mid-screen over everything, its
    long lines wrapped (web/player.css #notice draws the same)."""
    sw, sh = display.size
    px = max(10, int(sh * n["size"] / 100))
    key = ("notice", n["text"], font_path, px, sw, n["color"], n["box_color"], n["box_alpha"])

    def make():
        font, most, lines = captions.pil_font(font_path, px), sw * 0.86 - 1.6 * px, []
        for ln in n["text"].split("\n"):
            cur = ""
            for w in ln.split(" "):
                if cur and font.getlength(f"{cur} {w}") > most:
                    lines.append(cur)
                    cur = w
                else:
                    cur = f"{cur} {w}" if cur else w
            lines.append(cur)
        bg = (*_rgb(n["box_color"]), int(round(n["box_alpha"] * 255)))
        return captions.text_block(lines, font, n["color"], 0, "#000000", 0.5, bg, (int(px * 0.8), int(px * 0.5)))
    w, h = display.measure(key, make)
    display.draw_image(key, make, (sw - w) // 2, (sh - h) // 2)


def draw_no_channels(display, ch_mgr) -> None:
    """No channels in the movies folder (a fresh install, a clone not done
    yet): says so, mid-screen; they play by themselves once they come."""
    sw, sh = display.size
    pt = max(12, sh // 30)
    lines = ["No channels yet", f"in {ch_mgr.root_dir}", "",
             "configure.py makes them, utilities/clone_wizard.sh brings them –",
             "they start here by themselves."]
    key = ("no-channels", tuple(lines), pt)
    make = lambda: text_image(lines, get_font(pt), WHITE, BG, pad=(pt, pt // 2), line_gap=4)  # noqa: E731
    w, h = display.measure(key, make)
    display.draw_image(key, make, (sw - w) // 2, (sh - h) // 2)


def draw_badge(display, ch_num: int, ch_mgr) -> int:
    """The channel badge – words, font, colours and place from the
    channel's settings (the browser player draws the same)."""
    if ch_num is None:                          # no channels at all
        return 0
    sw, sh = display.size
    chan, name = _badge_chan(ch_mgr, ch_num)
    b = chan.badge if chan else BADGE_DEFAULT
    if not b.get("show", True):                 # the channel has no badge
        return 0
    font_fp = chan.badge_font if chan else None
    text = badge_text(b, f"{ch_num:02d}", name)
    px = max(8, int(sh * b["size"] / 100))
    bg = (*_rgb(b["box_color"]), int(round(b["box_alpha"] * 255))) if b["box"] else (0, 0, 0, 0)
    key = ("badge", text, font_fp, px, b["color"], bg)

    def make():
        font = captions.pil_font(font_fp, px) if font_fp else get_font(px)
        return text_image(text, font, _rgb(b["color"]), bg,
                          pad=(int(px * 0.3), int(px * 0.15)))
    w, h = display.measure(key, make)
    m = int(sh * 0.015)
    pos = b["pos"]
    x = {"l": m, "c": (sw - w) // 2, "r": sw - w - m}[pos[-1] if pos != "c" else "c"]
    y = {"t": m, "c": (sh - h) // 2, "b": sh - h - m}[pos[0]]
    display.draw_image(key, make, x, y)
    return h if pos == "tr" else 0              # room it takes top right


def _badge_chan(ch_mgr, ch_num: int):
    """(the channel whose badge it wears, the name in it): a guide channel
    wears the first channel's, with its own name – as in the browser."""
    chan = ch_mgr.channels.get(ch_num)
    if chan:
        return chan, chan.name
    kind = ch_mgr.guide_numbers().get(ch_num)
    if kind and ch_mgr.channels:
        g = ch_mgr.today if kind == "today" else ch_mgr.guide
        return ch_mgr.channels[ch_mgr.min_ch], g["name"]
    return None, None


def badge_always(ch_mgr, ch_num: int) -> bool:
    if ch_num is None:
        return False
    chan, _ = _badge_chan(ch_mgr, ch_num)
    return bool(chan and chan.badge.get("always") and chan.badge.get("show", True))


def _under_age(chan, path, clip_age):
    """Seconds since the line under the title last started: at tune-in, and
    (under_each) at the start of every video.  None: no line for *path*."""
    if not chan or path not in chan.files:
        return None
    return clip_age if chan.title["under_each"] else None


def _alpha(age, sec) -> float:
    if age is None or not 0 <= age <= sec:
        return 0.0
    return max(0.0, min(1.0, age / TITLE_FADE, (sec - age) / TITLE_FADE))


def _title_parts(chan, ch_num: int, age: float, path=None, clip_age=None):
    """[(text, size %, alpha)] – the title, then the line under it (from the
    video's file name), each only while it shows."""
    if not chan:
        return []
    t, out = chan.title, []
    if t["on"] and _alpha(age, t["sec"]):
        out.append((badge_text(t, f"{ch_num:02d}", chan.name), t["size"], _alpha(age, t["sec"])))
    under = chan.under[chan.files.index(path)] if path in chan.files and chan.under else ""
    if under:
        a = max(_alpha(age, t["sec"]), _alpha(_under_age(chan, path, clip_age), t["sec"]))
        if a:
            out.append((under, t["under_size"], a))
    return out


def title_showing(ch_mgr, ch_num: int, age: float, path=None, clip_age=None) -> bool:
    """Is the channel's title (or the line under it) on screen *age* s after
    tuning in, *clip_age* s into the video *path*?"""
    return bool(_title_parts(ch_mgr.channels.get(ch_num), ch_num, age, path, clip_age))


def draw_title(display, ch_num: int, ch_mgr, age: float, path=None, clip_age=None) -> None:
    """The channel's title, *age* s after tuning in, and the line under it:
    placed on the grid or the thirds, fading in and out (the browser player
    draws the same)."""
    chan = ch_mgr.channels.get(ch_num)
    parts = _title_parts(chan, ch_num, age, path, clip_age)
    if not parts:
        return
    t = chan.title
    sw, sh = display.size
    fx, fy, ax, ay = TITLE_POS.get(t["pos"], (0.5, 0.5, 0.5, 0.5))
    bg = (*_rgb(t["box_color"]), int(round(t["box_alpha"] * 255))) if t["box"] else (0, 0, 0, 0)
    blocks = []
    for text, size, alpha in parts:
        px = max(8, int(sh * size / 100))
        key = ("title", text, chan.title_font, px, t["color"], t["outline"], t["outline_color"], bg, ax)

        def make(text=text, px=px):
            font = captions.pil_font(chan.title_font, px)
            return captions.text_block(text.split("\n"), font, t["color"], t["outline"],
                                       t["outline_color"], ax, bg, (int(px * 0.3), int(px * 0.1)))
        blocks.append((key, make, display.measure(key, make), alpha))
    # one group, its anchor on the spot, kept inside the screen; lined up
    # inside it the way the text is
    gw = max(w for _, _, (w, _), _ in blocks)
    gh = sum(h for _, _, (_, h), _ in blocks)
    gx = int(max(0, min(sw - gw, fx * sw - ax * gw)))
    y = int(max(0, min(sh - gh, fy * sh - ay * gh)))
    for key, make, (w, h), alpha in blocks:
        display.draw_image(key, make, gx + int((gw - w) * ax), y, alpha)
        y += h


def _compute_font_sizes(h: int) -> tuple[int, int, int]:
    return max(12, h // 60), max(16, h // 45), max(24, h // 15)


def _fmt_hms(sec: float) -> str:
    sec = int(max(0, sec))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _fmt_hmsf(sec: float, fps: int) -> str:
    tf     = int(max(0.0, sec) * fps + 1e-4)
    frame  = tf % fps
    s_int  = tf // fps
    m, s   = divmod(s_int, 60)
    h, m   = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{frame:02d}"


UPCOMING_MAX = 10      # the "i" panel lists this many of the videos to come


def _entry_name(chan, i: int) -> str:
    """Entry *i* of *chan* as the scheduler has it: its words in the Guide
    (worked out when the channel loaded), else its name in the playlist –
    nothing asked of the disk."""
    fp = chan.files[i]
    if fp == PAUSE_SENTINEL:
        return "PAUSE"
    x = chan.listing[i] if i < len(chan.listing) else ""
    return " – ".join(w for w in x.split("\n") if w) if x else os.path.basename(fp)


def _next_real(index: int, files: list[str]) -> int:
    """Return the index of the next entry that is **not** a pause sentinel."""
    n = len(files)
    for i in range(1, n + 1):
        j = (index + i) % n
        if files[j] != PAUSE_SENTINEL:
            return j
    return index  # fallback – should never reach


# ── the "i" panel's words (also the web remote's /overlay) ────────────────
def info_lines(ch_mgr, ch_num: int, ref_time: float, now: float, playing: str = "",
               static_elapsed: float = 0.0, transitioning: bool = False) -> list[str]:
    """Where channel *ch_num* is at *now*, as text lines – all from the
    scheduler (locate(): no side effects, so another thread may ask too)."""
    lines: list[str] = []
    chan             = ch_mgr.channels.get(ch_num)

    if chan and chan.files:
        total_dur = chan.total_us / 1_000_000

        lines.append(f"Total len  {_fmt_hms(total_dur)}  timeline {timeline_id(chan)}")

        # where in the loop we are: the video (locate) and how far into it
        idx, off_us = ch_mgr.locate(ch_num, now, ref_time)
        idx     = max(0, idx)
        off     = off_us / 1_000_000
        pin     = chan.start_us[idx] / 1_000_000 + off
        lines.append(f"Position      {_fmt_hms(pin)}  ({_fmt_hms(off)} in)")

        path    = chan.files[idx]
        cur_fp  = _entry_name(chan, idx)
        cur_len = chan.durations_us[idx] / 1_000_000
        remain  = max(0.0, cur_len - off)

        nxt_idx = _next_real(idx, chan.files)
        nxt_fp  = _entry_name(chan, nxt_idx)

        lines += [
            f"Current  {cur_fp}" + (f"  ({playing})" if playing and path != PAUSE_SENTINEL else ""),
            f"   rem   {_fmt_hms(remain)}",
            f"Next    {nxt_fp}",
            "——  upcoming  ——",
        ]

        # the next few videos, from here on round the loop (the whole
        # channel was hundreds of lines, rebuilt every second)
        n, shown = len(chan.files), 0
        for k in range(1, n + 1):
            if shown >= UPCOMING_MAX:
                lines.append(f"…  {n} entries in all")
                break
            j = (idx + k) % n
            if chan.files[j] == PAUSE_SENTINEL:
                continue
            start = chan.start_us[j] / 1_000_000
            until = start - pin if start >= pin else total_dur - pin + start
            lines.append(f"{_entry_name(chan, j)}  in {_fmt_hms(until)}")
            shown += 1
    elif ch_mgr.guide_numbers().get(ch_num):
        kind = ch_mgr.guide_numbers()[ch_num]
        g = ch_mgr.today if kind == "today" else ch_mgr.guide
        lines.append(f"{'TODAY' if kind == 'today' else 'GUIDE'}  {g['name']}  ·  {len(ch_mgr.channels)} channels")
        lines.append("the whole day, page by page" if kind == "today" else
                     f"shows {g['span']} min" if g["span"] else "shows: fit to the videos")
    else:
        lines.append("No videos – static loop")

    if transitioning:
        lines.append(
            f"Static burst {_fmt_hms(static_elapsed)} / "
            f"{_fmt_hms(config.STATIC_BURST_SEC)}"
        )

    return lines


# ── main entry point ───────────────────────────────────────────────────────
def draw_overlay(
    display,
    ch_num: int,
    ch_mgr,
    ref_time: float,
    static_elapsed: float,
    transitioning: bool,
    run_ms: int = 0,
    playing: str = "",
    extra: list[str] | None = None,
    panel: bool | None = None,
) -> None:
    if ch_num is None:                          # no channels: only that, said
        draw_no_channels(display, ch_mgr)
        return
    sw, sh = display.size
    tiny_pt, small_pt, large_pt = _compute_font_sizes(sh)
    FT = get_font(tiny_pt)
    FS = get_font(small_pt)
    FL = get_font(large_pt)

    # ── channel badge (always) ───────────────────────────────────────────
    badge_h = draw_badge(display, ch_num, ch_mgr)

    # the panel: asked for ("i"), or with every badge (config SHOW_OVERLAYS)
    if not (config.SHOW_OVERLAYS if panel is None else panel):
        return

    now = time.time()
    effective_ref = ref_time

    # ── wall clock ───────────────────────────────────────────────────────
    run_m, run_s = divmod(run_ms // 1000, 60)
    clock_txt    = f"{time.strftime('%H:%M:%S')}  +{run_m:02d}:{run_s:02d}"
    _, clock_h = _boxed(display, clock_txt, FS, small_pt, YEL, 10, 10)

    # ── CPU load ─────────────────────────────────────────────────────────
    try:
        cpu_pct = os.getloadavg()[0] / os.cpu_count() * 100
    except Exception:
        cpu_pct = 0.0
    _boxed(display, f"CPU {cpu_pct:.0f}%", FS, small_pt, RED, 10, 10 + clock_h + 5)

    lines = info_lines(ch_mgr, ch_num, effective_ref, now, playing,
                       static_elapsed, transitioning)
    if extra:                                   # the player's own: picture, sync, clock (app.py)
        lines = lines + ["——  player  ——"] + list(extra)

    # draw the side panel
    key  = ("panel", tuple(lines), tiny_pt)
    make = lambda: text_image(lines, FT, WHITE, BG, pad=(10, 5), line_gap=2)
    pw, _ = display.measure(key, make)
    display.draw_image(key, make, sw - pw - 10, 10 + badge_h + 10)

    # ── bottom-right timestamp ────────────────────────────────────────────
    if transitioning:
        ttxt = f"{static_elapsed:04.1f}s"
    else:
        off = max(0, ch_mgr.locate(ch_num, now, effective_ref)[1]) / 1_000_000
        ttxt = _fmt_hmsf(off, config.VIDEO_FPS)
    _boxed(display, ttxt, FS, small_pt, WHITE, sw - 10, sh - 10, "br")
