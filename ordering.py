"""ordering.py – the play order of a channel folder, shared by
playlist_builder, channel_manager and configure.

A channel folder holds videos and folders (or links to either).  A folder
plays every video inside it, sub-folders included; at every level names
are sorted *naturally*: numbers by value, so "Marker 2" comes before
"Marker 10", and case is ignored.
"""
from __future__ import annotations

import os
import re

VIDEO_RE = re.compile(r"\.(?:mkv|mp4|mov|avi|webm|flv)$", re.IGNORECASE)
_NUM = re.compile(r"(\d+)")


def natural_key(name: str) -> tuple:
    """Sort key: text parts case-blind, digit runs by value."""
    parts = _NUM.split(name.casefold())
    return (tuple(int(p) if i % 2 else p for i, p in enumerate(parts)), name)


def natural_sorted(names) -> list:
    return sorted(names, key=natural_key)


def channel_videos(top: str) -> list[str]:
    """Every video under *top*, as paths relative to it, in play order.
    Follows links; a folder already visited (a loop) is skipped."""
    out: list[str] = []
    seen: set[str] = set()

    def walk(d: str, rel: str) -> None:
        real = os.path.realpath(d)
        if real in seen:
            return
        seen.add(real)
        try:
            names = natural_sorted(n for n in os.listdir(d)
                                   if not n.startswith("."))
        except OSError:
            return
        for name in names:
            fp = os.path.join(d, name)
            r = f"{rel}/{name}" if rel else name
            if VIDEO_RE.search(name) and os.path.isfile(fp):
                out.append(r)
            elif os.path.isdir(fp):
                walk(fp, r)

    walk(top, "")
    return out
