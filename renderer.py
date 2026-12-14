"""
renderer.py – copy a finished GStreamer frame onto the pygame screen.

VideoPlayer already delivers frames at the screen's size, letter-boxed and in
the screen's own pixel layout, so drawing is normally a single memcpy into
the display surface (no scaling, no colour conversion, no numpy).
"""
from __future__ import annotations

import sys

import pygame
from gi.repository import Gst

# Little-endian memory order of a 32-bit surface, keyed by its RGB masks.
_LE_FORMATS = {
    (0xFF0000, 0x00FF00, 0x0000FF): "BGRx",
    (0x0000FF, 0x00FF00, 0xFF0000): "RGBx",
    (0xFF000000, 0x00FF0000, 0x0000FF00): "xBGR",
    (0x0000FF00, 0x00FF0000, 0xFF000000): "xRGB",
}
_BE_FORMATS = {
    (0xFF0000, 0x00FF00, 0x0000FF): "xRGB",
    (0x0000FF, 0x00FF00, 0xFF0000): "xBGR",
    (0xFF000000, 0x00FF0000, 0x0000FF00): "RGBx",
    (0x0000FF00, 0x00FF0000, 0xFF000000): "BGRx",
}


def gst_format_for(screen: pygame.Surface) -> tuple[str, bool]:
    """
    Pick the GStreamer raw format to request for *screen*.

    Returns (format, direct) – *direct* means frames can be memcpy'd straight
    into the surface; otherwise we request RGB and blit (slower fallback).
    """
    if screen.get_bytesize() == 4:
        table = _LE_FORMATS if sys.byteorder == "little" else _BE_FORMATS
        fmt = table.get(tuple(screen.get_masks()[:3]))
        if fmt and screen.get_pitch() == screen.get_width() * 4:
            return fmt, True
    return "RGB", False


def render_frame(screen: pygame.Surface, sample: Gst.Sample | None,
                 direct: bool) -> None:
    """Draw *sample* (already screen-sized) onto *screen*."""
    if sample is None:
        screen.fill((0, 0, 0))
        return

    buf = sample.get_buffer()
    ok, mi = buf.map(Gst.MapFlags.READ)
    if not ok:
        return
    try:
        if direct:
            view = screen.get_view("0")    # locks the surface
            dst = memoryview(view)
            try:
                dst[:] = mi.data           # single memcpy into the screen
            finally:
                dst.release()
                del view                   # unlock before flip()
        else:
            w, h = screen.get_size()
            s = sample.get_caps().get_structure(0)
            fw, fh = s.get_int("width")[1], s.get_int("height")[1]
            pitch = len(mi.data) // fh      # RGB rows are 4-byte aligned
            surf = pygame.image.frombuffer(mi.data, (fw, fh), "RGB", pitch) \
                if pitch != fw * 3 else pygame.image.frombuffer(mi.data, (fw, fh), "RGB")
            screen.blit(surf, ((w - fw) // 2, (h - fh) // 2))
    finally:
        buf.unmap(mi)
