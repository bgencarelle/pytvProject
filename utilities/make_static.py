#!/usr/bin/env python3
"""make_static.py – render the local player's CRT static loop.

`app.py` plays movies/static_video.mp4 at a random offset for every channel
change, so this writes that file by default.  The picture is rendered as a
fixed old-TV SD raster (320x240 on 4:3) and smoothly scaled by the player.
The snow look comes from config.py's STATIC_* settings.

Run directly with no arguments to make the default loop:

    python3 utilities/make_static.py

Use --out, --duration, --codec, etc. to make a test clip elsewhere.
"""
from __future__ import annotations

import argparse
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
    if strength <= 0:
        return None
    y, x = np.ogrid[-1:1:height * 1j, -1:1:width * 1j]
    d = np.sqrt(x * x + y * y)
    return (1.0 - strength * np.clip(d, 0.0, 1.0)).astype(np.float32)


class StaticRenderer:
    """One grayscale snow frame at a time, with the configured CRT look."""

    def __init__(self, width: int, height: int, gain: float,
                 seed: int | None = None):
        self.w, self.h = width, height
        self.rng = np.random.default_rng(seed)
        scale = height / 1080.0

        block = max(1, int(round(max(1, int(_cfg("STATIC_BLOCK_SIZE", 1))) * scale)))
        self.block = block
        self.scanline = float(_cfg("STATIC_SCANLINE_INTENSITY", 0.95))
        self.jitter = int(round(max(0, int(_cfg(
            "STATIC_PER_LINE_JITTER", _cfg("STATIC_PERLINE_JITTER", 0))) * scale)))
        self.tear_pct = float(_cfg("STATIC_TEAR_BAND_PCT", 0.10))
        self.tear_shift = int(round(max(0, int(_cfg("STATIC_TEAR_MAX_SHIFT", 50))) * scale))
        flicker = _cfg("STATIC_FLICKER_RANGE", (0.99, 1.1))
        self.flicker = (float(flicker[0]), float(flicker[1]))
        self.gain = float(gain)
        self.persist = float(_cfg("STATIC_PERSISTENCE", 0.0))
        self.vmask = vignette_mask(
            width, height, float(_cfg("STATIC_VIGNETTE_STRENGTH", 0.0)))
        blur_taps = max(1, int(_cfg("STATIC_BLUR_TAPS", 3))) | 1
        self.blur = vertical_blur_weights(blur_taps, height)
        self.prev = None
        self._rows = np.arange(height, dtype=np.intp)[:, None]
        self._cols = np.arange(width, dtype=np.intp)[None, :]

    def frame(self) -> np.ndarray:
        w, h, rng = self.w, self.h, self.rng
        if self.block > 1:
            sw = (w + self.block - 1) // self.block
            sh = (h + self.block - 1) // self.block
            src = rng.integers(0, 256, (sh, sw), dtype=np.uint8)
            f = np.repeat(np.repeat(src, self.block, 0), self.block, 1)
            f = f[:h, :w].astype(np.float32)
        else:
            f = rng.integers(0, 256, (h, w), dtype=np.uint8).astype(np.float32)

        if self.blur:
            acc = np.zeros((h, w), np.float32)
            for d, weight in self.blur:
                acc += weight * (f if d == 0 else np.roll(f, d, axis=0))
            f = acc

        if self.scanline != 1.0:
            f[::2] *= self.scanline

        if self.jitter:
            shifts = rng.integers(-self.jitter, self.jitter + 1, (h, 1))
            f = f[self._rows, (self._cols - shifts) % w]

        if self.tear_pct > 0:
            band_h = max(1, int(round(h * self.tear_pct)))
            if band_h >= h:
                band_h = h
            y0 = int(rng.integers(0, h - band_h + 1))
            dx = (int(rng.integers(-self.tear_shift, self.tear_shift + 1))
                  if self.tear_shift else 0)
            if dx:
                f[y0:y0 + band_h] = np.roll(f[y0:y0 + band_h], dx, axis=1)

        flick = float(rng.uniform(*self.flicker))
        f = np.clip(f * (flick * self.gain), 0.0, 255.0)

        if self.prev is not None and self.persist > 0:
            f = f * (1.0 - self.persist) + self.prev * self.persist
        if self.vmask is not None:
            f = np.clip(f * self.vmask, 0.0, 255.0)

        self.prev = f
        return f


def encode_args(width: int, height: int, fps: int, duration: float,
                codec: str, crf: int, preset: str, out: str) -> list[str]:
    if codec == "h264":
        video_codec = "libx264"
        video_opts = ["-preset", preset, "-tune", "zerolatency",
                      "-crf", str(crf)]
    else:
        video_codec = "libx265"
        video_opts = ["-preset", preset, "-crf", str(crf),
                      "-x265-params", "log-level=error"]
    audio_bitrate = _cfg("STATIC_GEN_AUDIO_BITRATE", "320k")
    cutoff = float(_cfg("STATIC_CUTOFF_HZ", 2000.0))
    return [
        "ffmpeg", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "gray",
        "-s", f"{width}x{height}", "-r", str(fps), "-i", "pipe:0",
        "-f", "lavfi",
        "-i", f"anoisesrc=color=white:duration={duration:.6f}",
        "-af", f"lowpass=f={cutoff}:p=1",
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
    ap.add_argument("--width", type=int, default=SD_WIDTH,
                    help=f"raster width (default {SD_WIDTH})")
    ap.add_argument("--height", type=int, default=SD_HEIGHT,
                    help=f"raster height (default {SD_HEIGHT})")
    ap.add_argument("--duration", type=float,
                    default=float(_cfg("STATIC_GEN_DURATION", 900.0)),
                    help="loop length in seconds")
    ap.add_argument("--fps", type=int,
                    default=min(30, int(_cfg("STATIC_GEN_FPS", 30))),
                    help="frame rate (default from config, capped at 30)")
    ap.add_argument("--codec", choices=("h264", "h265"), default="h264",
                    help="video codec (default h264)")
    ap.add_argument("--out",
                    help=f"output file (default {output_folder()}/{OUTPUT_NAME})")
    ap.add_argument("--crf", type=int, default=30,
                    help="x264/x265 quality, lower is better (default 30)")
    ap.add_argument("--preset", default="fast",
                    help="x264/x265 speed preset (default fast)")
    ap.add_argument("--gain", type=float, default=None,
                    help="brightness gain (default: config's STATIC_BRIGHTNESS_GAIN, "
                         "normalised for the old uint8-blur tuning)")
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

    # config.py's gain 1.9 was tuned against the old uint8-wrapped blur,
    # whose mean level was ~85 instead of ~127.5.  With that wrap fixed (and
    # the old full-res blur now sub-row at SD), scale the legacy setting by
    # 127.5/85 = 1.5 down to keep the rendered brightness instead of
    # clipping half the picture to white.
    if args.gain is None:
        gain = float(_cfg("STATIC_BRIGHTNESS_GAIN", 1.0)) * (85.0 / 127.5)
    else:
        gain = args.gain

    fps = args.fps
    total = max(1, int(round(args.duration * fps)))
    duration = total / fps
    out = (os.path.abspath(args.out) if args.out
           else os.path.join(output_folder(), OUTPUT_NAME))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)

    cmd = encode_args(args.width, args.height, fps, duration,
                      args.codec, args.crf, args.preset, out)
    print(f"Rendering {args.width}x{args.height} @ {fps} fps, "
          f"{duration:g}s, gain {gain:.3f} -> {out}")
    print("  $", " ".join(shlex.quote(a) for a in cmd))

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    renderer = StaticRenderer(args.width, args.height, gain, args.seed)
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
