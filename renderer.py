"""
renderer.py – draw the current GStreamer frame.

Frames arrive at their native size (normally I420); display.py uploads them
as textures and the GPU converts, scales and letter-boxes them.
"""
from __future__ import annotations


def render_frame(display, sample) -> None:
    """Clear to black and draw *sample* (None = black screen)."""
    display.begin()
    display.draw_video(sample)
