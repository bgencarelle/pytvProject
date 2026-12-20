#!/usr/bin/env python3
"""make_static.py – render the local player's CRT static loop.

`app.py` plays movies/static_video.mp4 at a random offset for every channel
change, so this writes that file by default.  The picture is rendered as a
fixed old-TV SD raster (320x240 on 4:3) and smoothly scaled by the player.

The look is the site's change-over as the setup page saves it
(movies/pytv.json "transition", Look & fonts → Channel change), drawn the
way the browser player draws it (web/static.js), with config.py's STATIC_*
settings for anything not set there – so both players show the same snow
and hiss.  Per-channel looks are the browser's only.  After changing the
look in the setup page, run this again for the local player.

Run directly with no arguments to make the default loop:

    python3 utilities/make_static.py
    python3 utilities/make_static.py --look config   # config.py only

Use --out, --duration, --codec, etc. to make a test clip elsewhere.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config  # noqa: E402

SD_WIDTH = 320
SD_HEIGHT = 240
OUTPUT_NAME = "static_video.mp4"


def _cfg(name: str, default):
    return getattr(config, name, default)


def output_folder() -> str:
    folder = _cfg("STATIC_GEN_OUTPUT_FOLDER", _cfg("MOVIES_PATH", "movies"))
    return folder if os.path.isabs(folder) else os.path.join(ROOT, folder)


def vertical_blur_weights(blur_taps: int, height: int) -> list[tuple[int, float]]:
    """Fractional vertical box-blur taps, in raster rows.

    `blur_taps` is the look's width in 1080-line pixels (an odd number);
    scale it to this raster and split the box across pixel rows with
    fractional edge weights.  Width <= 1 raster row is the identity.
    """
    width = min(float(height), max(0.0, float(blur_taps)) * height / 1080.0)
    if width <= 1.0:
        return []
    half = width / 2.0
    max_d = int(np.floor(half + 0.5))
    taps: list[tuple[int, float]] = []
    total = 0.0
    for d in range(-max_d, max_d + 1):
        # overlap of the box [-half, half] with the pixel cell [d-.5, d+.5]
        overlap = min(half, d + 0.5) - max(-half, d - 0.5)
        if overlap > 1e-9:
            taps.append((d, overlap))
            total += overlap
    if len(taps) <= 1:
        return []
    return [(d, w / total) for d, w in taps]


def vignette_mask(width: int, height: int, strength: float):
    """Dark edges, as the browser's radial gradient (closest-side)."""
    if strength <= 0:
        return None
    y, x = np.ogrid[-1:1:height * 1j, -1:1:width * 1j]
    d = np.sqrt(x * x + y * y)
    return (1.0 - strength * np.clip(d, 0.0, 1.0)).astype(np.float32)


def raster(look: dict, width: int, height: int) -> tuple[int, int]:
    """The raster web/static.js draws on a width:height screen: at most
    SD_HEIGHT lines, fewer for a block above 4 (1080/block), even (yuv420p)."""
    rows = min(float(height), 1080.0 / max(1, look["block"]))
    cols = rows * width / height
    even = lambda v: max(2, int(round(v / 2)) * 2)
    return even(cols), even(rows)


def site_look(movies: str) -> dict:
    """The site's change-over look (movies/pytv.json "transition", set on the
    setup page), with config.py's defaults for anything it doesn't say –
    the look the browser player draws."""
    from channel_manager import GLOBAL_SETTINGS, normalize_transition
    try:
        with open(os.path.join(movies, GLOBAL_SETTINGS), encoding="utf-8") as f:
            t = json.load(f).get("transition")
    except (OSError, ValueError, AttributeError):
        t = None
    return normalize_transition(t)


class StaticRenderer:
    """One snow frame at a time, as web/static.js draws it: noise, vertical
    blur, rows rolled (jitter), a torn band, flicker × gain, afterglow,
    tint; scan-lines and vignette on top."""

    def __init__(self, width: int, height: int, look: dict,
                 seed: int | None = None):
        self.w, self.h = width, height
        self.rng = np.random.default_rng(seed)
        scale = height / 1080.0
        self.jitter = int(round(look["jitter"] * scale))
        self.tear_pct = float(look["tear"])
        self.tear_shift = int(round(look["tear_shift"] * scale))
        self.flicker = (float(look["flicker"][0]), float(look["flicker"][1]))
        self.gain = float(look["gain"])
        self.persist = float(look["persist"])
        n = int(look["tint"][1:], 16)
        self.tint = np.array([n >> 16 & 255, n >> 8 & 255, n & 255], np.float32) / 255.0
        # the browser darkens every other line of a 1080-line screen: far
        # finer than this raster, so here it is their average
        self.scan = 1.0 - float(look["scanlines"]) / 2.0
        self.vmask = vignette_mask(width, height, float(look["vignette"]))
        self.blur = vertical_blur_weights(int(look["blur"]), height)
        self.prev = None
        self._rows = np.arange(height, dtype=np.intp)[:, None]
        self._cols = np.arange(width, dtype=np.intp)[None, :]

    def frame(self) -> np.ndarray:
        """An RGB frame (h, w, 3), float 0–255."""
        w, h, rng = self.w, self.h, self.rng
        f = rng.integers(0, 256, (h, w), dtype=np.uint8).astype(np.float32)

        if self.blur:
            acc = np.zeros((h, w), np.float32)
            for d, weight in self.blur:
                acc += weight * (f if d == 0 else np.roll(f, -d, axis=0))
            f = acc

        shifts = (rng.integers(-self.jitter, self.jitter + 1, (h, 1))
                  if self.jitter else np.zeros((h, 1), np.int64))
        band_h = int(np.floor(h * self.tear_pct)) if self.tear_pct > 0 else 0
        if band_h:
            band_h = max(1, min(h, band_h))
            y0 = int(rng.integers(0, h - band_h + 1))
            if self.tear_shift:
                shifts[y0:y0 + band_h] += int(rng.integers(-self.tear_shift, self.tear_shift + 1))
        if self.jitter or band_h:
            f = f[self._rows, (self._cols - shifts) % w]

        flick = float(rng.uniform(*self.flicker))
        f = np.minimum(f * (flick * self.gain), 255.0)

        if self.prev is not None and self.persist > 0:
            f = f * (1.0 - self.persist) + self.prev * self.persist
        self.prev = f                                   # afterglow: before the overlay

        out = f * self.scan
        if self.vmask is not None:
            out = out * self.vmask
        return out[:, :, None] * self.tint


def encode_args(width: int, height: int, fps: int, duration: float,
                codec: str, crf: int, preset: str, out: str,
                hiss: float = 1.0, tone: float = 2000.0) -> list[str]:
    if codec == "h264":
        video_codec = "libx264"
        video_opts = ["-preset", preset, "-tune", "zerolatency",
                      "-crf", str(crf)]
    else:
        video_codec = "libx265"
        video_opts = ["-preset", preset, "-crf", str(crf),
                      "-x265-params", "log-level=error"]
    audio_bitrate = _cfg("STATIC_GEN_AUDIO_BITRATE", "320k")
    return [
        "ffmpeg", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-r", str(fps), "-i", "pipe:0",
        "-f", "lavfi",
        # the browser's hiss: white noise at the look's volume, low-passed
        "-i", f"anoisesrc=color=white:amplitude={max(0.0, min(1.0, hiss)):.4f}:duration={duration:.6f}",
        "-af", f"lowpass=f={tone:g}:p=1",
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", video_codec, *video_opts,
        "-pix_fmt", "yuv420p",
        "-g", str(max(1, fps * 2)),
        "-c:a", "aac", "-b:a", audio_bitrate, "-ar", "48000", "-ac", "2",
        "-shortest", "-movflags", "+faststart",
        out,
    ]


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--look", choices=("site", "config"), default="site",
                    help="site: the setup page's look (movies/pytv.json), "
                         "config: config.py's STATIC_* only (default site)")
    ap.add_argument("--movies", default=None,
                    help="movies folder with pytv.json (default config's MOVIES_PATH)")
    ap.add_argument("--width", type=int, default=SD_WIDTH,
                    help=f"screen shape, width (default {SD_WIDTH})")
    ap.add_argument("--height", type=int, default=SD_HEIGHT,
                    help=f"most raster lines (default {SD_HEIGHT}); fewer for a block "
                         "above 4, as in the browser")
    ap.add_argument("--duration", type=float,
                    default=float(_cfg("STATIC_GEN_DURATION", 120.0)),
                    help="loop length in seconds")
    ap.add_argument("--fps", type=int,
                    default=min(30, int(_cfg("STATIC_GEN_FPS", 30))),
                    help="frame rate (default from config, capped at 30)")
    ap.add_argument("--codec", choices=("h264", "h265"), default="h264",
                    help="video codec (default h264)")
    ap.add_argument("--out",
                    help=f"output file (default {output_folder()}/{OUTPUT_NAME})")
    # snow hardly compresses: above ~22 x264 smears it into flat blocks
    ap.add_argument("--crf", type=int, default=22,
                    help="x264/x265 quality, lower is better (default 22)")
    ap.add_argument("--preset", default="fast",
                    help="x264/x265 speed preset (default fast)")
    ap.add_argument("--gain", type=float, default=None,
                    help="brightness gain (default: the look's)")
    ap.add_argument("--seed", type=int, default=None,
                    help="random seed (for repeatable test renders)")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    if args.width <= 0 or args.height <= 0:
        sys.exit("width and height must be positive")
    if args.width % 2 or args.height % 2:
        sys.exit("width and height must be even for yuv420p")
    if args.duration <= 0:
        sys.exit("duration must be positive")
    if args.fps <= 0:
        sys.exit("fps must be positive")
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found (install ffmpeg)")

    from channel_manager import TRANSITION_DEFAULT, normalize_transition
    movies = args.movies or _cfg("MOVIES_PATH", "movies")
    movies = movies if os.path.isabs(movies) else os.path.join(ROOT, movies)
    # config.py's gain is scaled in TRANSITION_DEFAULT (it was tuned on the
    # old uint8-wrapped blur, mean ~85 instead of ~127.5)
    look = site_look(movies) if args.look == "site" else normalize_transition(TRANSITION_DEFAULT)
    if args.gain is not None:
        look["gain"] = args.gain
    if look["type"] != "static":
        print(f"(the site's change-over is \"{look['type']}\" – the browser shows no "
              "snow; the local player still plays this loop)")
    width, height = raster(look, args.width, args.height)
    gain = look["gain"]

    fps = args.fps
    total = max(1, int(round(args.duration * fps)))
    duration = total / fps
    out = (os.path.abspath(args.out) if args.out
           else os.path.join(movies if args.movies else output_folder(), OUTPUT_NAME))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)

    cmd = encode_args(width, height, fps, duration,
                      args.codec, args.crf, args.preset, out, look["hiss"], look["tone"])
    print(f"Rendering {width}x{height} @ {fps} fps, {duration:g}s, "
          f"look: {args.look} (block {look['block']}, blur {look['blur']}, gain {gain:.3f}, "
          f"tint {look['tint']}, hiss {look['hiss']:g}) -> {out}")
    print("  $", " ".join(shlex.quote(a) for a in cmd))

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    renderer = StaticRenderer(width, height, look, args.seed)
    step = max(1, total // 10)
    try:
        for i in range(total):
            f = renderer.frame()
            proc.stdin.write(np.clip(f, 0.0, 255.0).astype(np.uint8).tobytes())
            if (i + 1) % step == 0 or i + 1 == total:
                print(f"  {i + 1}/{total} frames ({100 * (i + 1) / total:.0f}%)",
                      flush=True)
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        rc = proc.wait()
    if rc != 0:
        sys.exit(f"ffmpeg failed (exit {rc})")
    print("Saved", out)


if __name__ == "__main__":
    main()
