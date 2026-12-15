"""
overlays.py

Overlay renderer for the fake-TV emulator (Pillow text, drawn by display.py).
"""

from __future__ import annotations

import os
import time
import config
from channel_manager import (BADGE_DEFAULT, PAUSE_SENTINEL, TITLE_FADE, TITLE_POS,
                             badge_text)
import captions


# ── colours ────────────────────────────────────────────────────────────────
WHITE = (255, 255, 255)
GREEN = (0, 255, 0)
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
from display import get_font, line_height, text_image   # noqa: E402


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


def draw_badge(display, ch_num: int, ch_mgr) -> int:
    """The channel badge – words, font, colours and place from the
    channel's settings (the browser player draws the same)."""
    sw, sh = display.size
    chan = ch_mgr.channels.get(ch_num)
    b = chan.badge if chan else BADGE_DEFAULT
    if not b.get("show", True):                 # the channel has no badge
        return 0
    font_fp = chan.badge_font if chan else None
    text = badge_text(b, f"{ch_num:02d}", chan.name if chan else None)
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


def badge_always(ch_mgr, ch_num: int) -> bool:
    chan = ch_mgr.channels.get(ch_num)
    return bool(chan and chan.badge.get("always") and chan.badge.get("show", True))


def title_showing(ch_mgr, ch_num: int, age: float) -> bool:
    """Is the channel's title on screen *age* s after tuning in?"""
    chan = ch_mgr.channels.get(ch_num)
    return bool(chan and chan.title["on"] and 0 <= age <= chan.title["sec"])


def draw_title(display, ch_num: int, ch_mgr, age: float) -> None:
    """The channel's title, *age* s after tuning in: placed on the grid or
    the thirds, fading in and out (the browser player draws the same)."""
    chan = ch_mgr.channels.get(ch_num)
    if not title_showing(ch_mgr, ch_num, age):
        return
    t = chan.title
    sw, sh = display.size
    text = badge_text(t, f"{ch_num:02d}", chan.name)
    px = max(8, int(sh * t["size"] / 100))
    fx, fy, ax, ay = TITLE_POS.get(t["pos"], (0.5, 0.5, 0.5, 0.5))
    bg = (*_rgb(t["box_color"]), int(round(t["box_alpha"] * 255))) if t["box"] else (0, 0, 0, 0)
    key = ("title", text, chan.title_font, px, t["color"], t["outline"], t["outline_color"], bg, ax)

    def make():
        font = captions.pil_font(chan.title_font, px)
        return captions.text_block(text.split("\n"), font, t["color"], t["outline"],
                                   t["outline_color"], ax, bg, (int(px * 0.3), int(px * 0.1)))
    w, h = display.measure(key, make)
    x = int(max(0, min(sw - w, fx * sw - ax * w)))
    y = int(max(0, min(sh - h, fy * sh - ay * h)))
    alpha = max(0.0, min(1.0, age / TITLE_FADE, (t["sec"] - age) / TITLE_FADE))
    display.draw_image(key, make, x, y, alpha)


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


def _next_real(index: int, files: list[str]) -> int:
    """Return the index of the next entry that is **not** a pause sentinel."""
    n = len(files)
    for i in range(1, n + 1):
        j = (index + i) % n
        if files[j] != PAUSE_SENTINEL:
            return j
    return index  # fallback – should never reach


# ── main entry point ───────────────────────────────────────────────────────
def draw_overlay(
    display,
    ch_num: int,
    ch_mgr,
    ref_time: float,
    static_elapsed: float,
    transitioning: bool,
    offset: float,
    run_ms: int = 0,
) -> None:
    sw, sh = display.size
    tiny_pt, small_pt, large_pt = _compute_font_sizes(sh)
    FT = get_font(tiny_pt)
    FS = get_font(small_pt)
    FL = get_font(large_pt)

    # ── channel badge (always) ───────────────────────────────────────────
    badge_h = draw_badge(display, ch_num, ch_mgr)

    if not config.SHOW_OVERLAYS:
        return

    now = time.time()
    # fold the dynamic offset into the reference
    effective_ref = ref_time + offset

    # ── wall clock ───────────────────────────────────────────────────────
    run_m, run_s = divmod(run_ms // 1000, 60)
    off_ms       = offset * 1000.0
    clock_txt    = (
        f"{time.strftime('%H:%M:%S')}  +{run_m:02d}:{run_s:02d}  "
        f"Δ{off_ms:+.0f} ms"
    )
    _, clock_h = _boxed(display, clock_txt, FS, small_pt, YEL, 10, 10)

    # ── CPU load ─────────────────────────────────────────────────────────
    try:
        cpu_pct = os.getloadavg()[0] / os.cpu_count() * 100
    except Exception:
        cpu_pct = 0.0
    _boxed(display, f"CPU {cpu_pct:.0f}%", FS, small_pt, RED, 10, 10 + clock_h + 5)

    # ── playlist panel ──────────────────────────────────────────────────
    lines: list[str] = []
    chan             = ch_mgr.channels.get(ch_num)

    if chan and chan.files:
        durations = [d / 1_000_000 for d in chan.durations_us]
        total_dur = chan.total_us / 1_000_000

        lines.append(f"Total len  {_fmt_hms(total_dur)}")

        # use the shifted ref for computing playback offset
        off = ch_mgr.offset(ch_num, now, effective_ref)
        pin = off % total_dur
        lines.append(f"Position      {_fmt_hms(pin)}")

        idx     = chan.files.index(chan.path)
        cur_fp  = "PAUSE" if chan.path == PAUSE_SENTINEL else os.path.basename(os.path.realpath(chan.path))
        cur_len = durations[idx]
        remain  = max(0.0, cur_len - (off - sum(durations[:idx])))

        nxt_idx = _next_real(idx, chan.files)
        nxt_fp  = os.path.basename(os.path.realpath(chan.files[nxt_idx]))

        lines += [
            f"Current  {cur_fp}",
            f"   rem   {_fmt_hms(remain)}",
            f"Next    {nxt_fp}",
            "——  upcoming  ——",
        ]

        cum = 0.0
        for fp, dur in zip(chan.files, durations):
            start = cum
            cum += dur
            if fp == PAUSE_SENTINEL:
                continue
            until = start - pin if start >= pin else total_dur - pin + start
            lines.append(f"{os.path.basename(os.path.realpath(fp))}  in {_fmt_hms(until)}")
    else:
        lines.append("No videos – static loop")

    if transitioning:
        lines.append(
            f"Static burst {_fmt_hms(static_elapsed)} / "
            f"{_fmt_hms(config.STATIC_BURST_SEC)}"
        )

    # draw the side panel
    key  = ("panel", tuple(lines), tiny_pt)
    make = lambda: text_image(lines, FT, WHITE, BG, pad=(10, 5), line_gap=2)
    pw, _ = display.measure(key, make)
    display.draw_image(key, make, sw - pw - 10, 10 + badge_h + 10)

    # ── bottom-right timestamp ────────────────────────────────────────────
    if transitioning:
        ttxt = f"{static_elapsed:04.1f}s"
    else:
        # recompute off here to pick up the latest offset immediately
        off = ch_mgr.offset(ch_num, now, effective_ref)
        ttxt = _fmt_hmsf(off, config.FPS)
    _boxed(display, ttxt, FS, small_pt, WHITE, sw - 10, sh - 10, "br")
