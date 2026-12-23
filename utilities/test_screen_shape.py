#!/usr/bin/env python3
"""
test_screen_shape.py – the local player draws inside the site's screen shape
(movies/pytv.json "screen", setup page → Look & fonts), as the browser's
#screen.shaped: a 4:3 screen in a 16:9 window, black around it; the video in
it "contain" (whole, bars) or "cover" (filled, edges cut); the snow inside it
only; "auto": the whole window.

    python3 utilities/test_screen_shape.py      Exit code 0 = all pass.
"""
from __future__ import annotations

import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import config  # noqa: E402
config.HEADLESS_GL = True
import gi  # noqa: E402
gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402
from display import Display  # noqa: E402
from static_gl import GpuStatic  # noqa: E402
from channel_manager import normalize_transition  # noqa: E402

fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    fails += 0 if ok else 1
    print(f"  {'ok  ' if ok else 'FAIL'} {what}" + (f"  ({detail})" if detail else ""))


def grab(d: Display) -> np.ndarray:
    """The whole window (top row first), brightness 0..765."""
    fw, fh = d.full
    raw = d.framebuffer().read(viewport=(0, 0, fw, fh), components=4)
    return np.frombuffer(raw, np.uint8).reshape(fh, fw, 4)[::-1, :, :3].astype(int).sum(2)


def white_sample(w: int, h: int):
    """A white I420 frame, w × h."""
    y, c = bytes([235]) * (w * h), bytes([128]) * (2 * (w // 2) * (h // 2))
    caps = Gst.Caps.from_string(f"video/x-raw,format=I420,width={w},height={h},framerate=25/1")
    return Gst.Sample.new(Gst.Buffer.new_wrapped(y + c), caps, None, None)


def lit_box(img: np.ndarray):
    """x0, y0, x1, y1 of what is not black."""
    ys, xs = np.nonzero(img > 60)
    return (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1) if len(xs) else None


def main() -> int:
    Gst.init(None)
    d = Display(False, (1280, 720), headless=True)
    if d.ctx is None:
        print("no OpenGL here: skipped")
        return 0
    print("a 4:3 screen in a 1280 × 720 window")
    d.set_shape({"aspect": "4:3", "fit": "contain"})
    check("the screen: 960 × 720, centred", d.size == (960, 720) and d.view == (160, 0, 960, 720),
          f"{d.size} at {d.view[:2]}")

    g = GpuStatic.create(d.ctx, d.gles)
    if g is not None:
        g.start(normalize_transition({}), time.time())
        d.begin()
        g.draw(d.framebuffer(), d.size, time.time(), view=d.view)
        a = grab(d)
        check("the snow fills the screen", lit_box(a) == (160, 0, 1120, 720), str(lit_box(a)))
        check("black around it", a[:, :160].max() == 0 and a[:, 1120:].max() == 0)

    smp = white_sample(320, 180)                    # a 16:9 video
    d.begin()
    d.draw_video(smp)
    check("contain: the 16:9 video whole, bars above and below, in the screen",
          lit_box(grab(d)) == (160, 90, 1120, 630), str(lit_box(grab(d))))
    d.set_shape({"aspect": "4:3", "fit": "cover"})
    d.begin()
    d.draw_video(smp)
    check("cover: it fills the screen (its sides cut), nothing outside", lit_box(grab(d)) == (160, 0, 1120, 720),
          str(lit_box(grab(d))))
    d.set_shape({"aspect": "auto", "fit": "contain"})
    d.begin()
    d.draw_video(smp)
    check("auto: the whole window", d.size == (1280, 720) and lit_box(grab(d)) == (0, 0, 1280, 720),
          str(lit_box(grab(d))))
    d.set_shape({"aspect": "16:9"})
    check("16:9 in 16:9: the whole window", d.view == (0, 0, 1280, 720))
    d.close()
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
