#!/usr/bin/env python3
"""make_static.py – render the local player's CRT static loop.

`app.py` plays movies/static_video.mp4 at a random offset for every channel
change where it can't draw the snow live (old graphics, legacy_gl.py), so
this writes that file by default.  The picture is a small raster (214x160 on
4:3, 50 a second for PAL), easy to decode, smoothly scaled by the player.

The look is the site's change-over as the setup page saves it
(movies/pytv.json "transition", Look & fonts → Channel change), drawn the
way the browser player draws it (web/static.js), with config.py's STATIC_*
settings for anything not set there – so both players show the same snow
and hiss.  Per-channel looks are the browser's only.  After changing the
look in the setup page, run this again for the local player.

Run with no arguments it makes the default loop.  --interactive asks first
(length, TV standard, lines, codec, file); Enter keeps what is in the
brackets – the usual, or what another argument says:

    python3 utilities/make_static.py
    python3 utilities/make_static.py --interactive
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
# per TV standard, as web/static.js: raster lines (one field), frame rate
# (ffmpeg's form), hum (Hz)
STANDARDS = {"": (240, "30", 60), "pal": (288, "25", 50), "ntsc": (240, "30000/1001", 60)}
# The loop is for machines that don't draw the snow themselves – old, slow
# ones: 160 lines, but every field of the standard (twice its frames), stored
# so that decoding is easy.  Snow costs by its bits: without CABAC and the
# deblocking filter it takes a third of the work 288 lines at 25 fps did.
LOOP_LINES = 160
LOOP_FPS = {"": "60", "pal": "50", "ntsc": "60000/1001"}
EASY = "cabac=0:no-deblock=1:weightp=0"
CHROMA_X = 4                     # colour noise at a quarter of the width


def std(look: dict) -> tuple[int, str, int]:
    return STANDARDS.get(look.get("standard") or "", STANDARDS[""])


def fps_value(rate: str) -> float:
    n, _, d = rate.partition("/")
    return float(n) / float(d or 1)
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


def raster(look: dict, width: int, height: int | None = None, most: int | None = None) -> tuple[int, int]:
    """The raster web/static.js draws on a width:height screen: the
    standard's lines (or *height*; at most *most*), fewer for a coarse block
    (1080/block), even (yuv420p)."""
    lines = min(height or std(look)[0], most or 10 ** 6)
    rows = min(float(lines), 1080.0 / max(1, look["block"]))
    if height is None or width == SD_WIDTH:      # --height alone: fewer lines, the same shape
        height = SD_HEIGHT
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
        self.kc = float(look.get("chroma", 0.0)) * 0.5 / 128.0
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
        src_x = (self._cols - shifts) % w
        if self.jitter or band_h:
            f = f[self._rows, src_x]

        flick = float(rng.uniform(*self.flicker))
        f = np.minimum(f * (flick * self.gain), 255.0)

        if self.prev is not None and self.persist > 0:
            f = f * (1.0 - self.persist) + self.prev * self.persist
        self.prev = f                                   # afterglow: before the overlay

        rgb = f[:, :, None] * self.tint
        if self.kc:
            # colour speckle: U, V noise a quarter of the width, as strong as
            # the luma under it, carried along with the row's roll
            cw = (w + CHROMA_X - 1) // CHROMA_X
            cu = rng.integers(-128, 128, (h, cw)).astype(np.float32)
            cv = rng.integers(-128, 128, (h, cw)).astype(np.float32)
            ci = np.broadcast_to(src_x // CHROMA_X, (h, w))
            q = f * self.kc
            U = cu[self._rows, ci] * q
            V = cv[self._rows, ci] * q
            rgb = rgb + np.stack([1.14 * V, -0.395 * U - 0.581 * V, 2.032 * U], axis=2)
            rgb = np.clip(rgb, 0.0, 255.0)
        rgb = rgb * self.scan
        if self.vmask is not None:
            rgb = rgb * self.vmask[:, :, None]
        return rgb


def encode_args(width: int, height: int, fps: str, duration: float,
                codec: str, crf: int, preset: str, out: str,
                hiss: float = 1.0, tone: float = 2000.0,
                hum: float = 0.0, hum_hz: int = 50) -> list[str]:
    if codec == "h264":
        video_codec = "libx264"
        video_opts = ["-preset", preset, "-tune", "zerolatency",
                      "-x264-params", EASY, "-crf", str(crf)]
    else:
        video_codec = "libx265"
        video_opts = ["-preset", preset, "-crf", str(crf),
                      "-x265-params", "log-level=error"]
    audio_bitrate = _cfg("STATIC_GEN_AUDIO_BITRATE", "320k")
    # as the browser's: a two-pole low-pass with Web Audio's default Q (1 dB),
    # and the mono sound on both speakers at full level (ffmpeg's own
    # mono → stereo is 3 dB down)
    lp = f"lowpass=f={tone:g}:p=2:t=q:w=1.122"
    both = "pan=stereo|c0=c0|c1=c0"
    if hum > 0:
        # mains hum and two harmonics, as web/static.js (peak 1.8 → / 1.8)
        a = max(0.0, min(1.0, hum)) / 1.8
        expr = (f"{a:.5f}*(sin(2*PI*{hum_hz}*t)+0.5*sin(4*PI*{hum_hz}*t)"
                f"+0.3*sin(6*PI*{hum_hz}*t))")
        audio = ["-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d={duration:.6f}",
                 "-filter_complex", f"[1:a]{lp}[n];[n][2:a]amix=inputs=2:normalize=0,{both}[a]",
                 "-map", "[a]"]
    else:
        audio = ["-filter_complex", f"[1:a]{lp},{both}[a]", "-map", "[a]"]
    return [
        "ffmpeg", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-r", str(fps), "-i", "pipe:0",
        "-f", "lavfi",
        # the browser's hiss: white noise at the look's volume, low-passed
        "-i", f"anoisesrc=color=white:amplitude={max(0.0, min(1.0, hiss)):.4f}:duration={duration:.6f}",
        *audio,
        "-map", "0:v:0",
        "-c:v", video_codec, *video_opts,
        "-pix_fmt", "yuv420p",
        "-g", str(max(1, round(fps_value(fps) * 2))),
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
    ap.add_argument("--height", type=int, default=None,
                    help=f"raster lines (default {LOOP_LINES}: easy on old machines; the "
                         "browser draws 240, PAL 288); fewer for a coarse block")
    ap.add_argument("--standard", choices=("none", "pal", "ntsc"), default=None,
                    help="TV standard (default: the look's): lines, frame rate, hum")
    ap.add_argument("--duration", type=float,
                    default=float(_cfg("STATIC_GEN_DURATION", 120.0)),
                    help="loop length in seconds")
    ap.add_argument("--fps", default=None,
                    help="frame rate, e.g. 25 or 30000/1001 (default: the TV standard's "
                         "fields – 50 PAL, 59.94 NTSC, else 60)")
    ap.add_argument("--codec", choices=("h264", "h265"), default="h264",
                    help="video codec (default h264)")
    ap.add_argument("--out",
                    help=f"output file (default {output_folder()}/{OUTPUT_NAME})")
    # snow hardly compresses: above ~22 x264 smears it into flat blocks
    ap.add_argument("--crf", type=int, default=18,
                    help="x264/x265 quality, lower is better (default 18)")
    ap.add_argument("--preset", default="fast",
                    help="x264/x265 speed preset (default fast)")
    ap.add_argument("--gain", type=float, default=None,
                    help="brightness gain (default: the look's)")
    ap.add_argument("--seed", type=int, default=None,
                    help="random seed (for repeatable test renders)")
    ap.add_argument("-i", "--interactive", action="store_true",
                    help="ask for length, TV standard, lines, codec and file first")
    return ap.parse_args()


def ask(question: str, default: str, check):
    """Ask until check(answer) likes it (ValueError: why not); Enter: *default*."""
    while True:
        got = input(f"{question} [{default}]: ").strip() or default
        try:
            return check(got)
        except ValueError as e:
            print(f"  {e}")


def ask_all(args: argparse.Namespace, look: dict, folder: str) -> None:
    """--interactive: the questions, put into *args*; what is left at the
    usual stays unset (it is no override in the sidecar)."""
    def seconds(v):
        try:
            n = float(v)
        except ValueError:
            n = 0.0
        if not 0 < n <= 3600:
            raise ValueError("a number of seconds, up to 3600")
        return n

    def one_of(*names):
        def check(v):
            if v.lower() not in names:
                raise ValueError("one of: " + ", ".join(names))
            return v.lower()
        return check

    def lines(v):
        if not v.isdigit() or not 16 <= int(v) <= 1080:
            raise ValueError("a whole number, 16 to 1080")
        return int(v)

    def file(v):
        v = os.path.expanduser(v)
        if not os.path.splitext(v)[1]:
            v += ".mp4"
        if not v.lower().endswith(".mp4"):
            raise ValueError("a name ending in .mp4")
        v = os.path.abspath(v) if os.path.dirname(v) else os.path.join(folder, v)
        if os.path.isdir(v):
            raise ValueError("that is a folder")
        return v

    print("=== Static loop for the local player ===")
    print("Enter keeps what is in the brackets.  The look is the setup page's.\n")
    args.duration = ask("Length in seconds", f"{args.duration:g}", seconds)
    usual = look.get("standard") or "none"
    got = ask("TV standard (pal, ntsc, none)", args.standard or usual, one_of("pal", "ntsc", "none"))
    args.standard = got if got != usual else None
    n = ask("Picture lines (more: finer snow, more work to play)", str(args.height or LOOP_LINES), lines)
    args.height = n if n != LOOP_LINES else None
    args.codec = ask("Codec (h264, h265)", args.codec, one_of("h264", "h265"))
    print(f"PyTV plays {OUTPUT_NAME}; under another name it is only a try-out.")
    args.out = ask("File", os.path.abspath(args.out) if args.out else OUTPUT_NAME, file)
    print()


def main() -> None:
    args = parse_args()
    if args.width <= 0 or (args.height is not None and args.height <= 0):
        sys.exit("width and height must be positive")
    if args.duration <= 0:
        sys.exit("duration must be positive")
    if args.fps is not None:
        try:
            if fps_value(args.fps) <= 0:
                raise ValueError
        except (ValueError, ZeroDivisionError):
            sys.exit("fps must be positive, e.g. 25 or 30000/1001")
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found (install ffmpeg)")

    from channel_manager import TRANSITION_DEFAULT, normalize_transition
    movies = args.movies or _cfg("MOVIES_PATH", "movies")
    movies = movies if os.path.isabs(movies) else os.path.join(ROOT, movies)
    # config.py's gain is scaled in TRANSITION_DEFAULT (it was tuned on the
    # old uint8-wrapped blur, mean ~85 instead of ~127.5)
    look = site_look(movies) if args.look == "site" else normalize_transition(TRANSITION_DEFAULT)
    from channel_manager import static_look_hash
    if args.interactive:
        ask_all(args, look, movies if args.movies else output_folder())
    source_hash = static_look_hash(look)       # what was read, before --gain / --standard
    overrides = {k: v for k, v in (("gain", args.gain), ("standard", args.standard), ("width", args.width
                 if args.width != SD_WIDTH else None), ("height", args.height), ("fps", args.fps)) if v is not None}
    if args.gain is not None:
        look["gain"] = args.gain
    if args.standard is not None:
        look["standard"] = "" if args.standard == "none" else args.standard
    if look["type"] != "static":
        print(f"(the site's change-over is \"{look['type']}\" – the browser shows no "
              "snow; the local player still plays this loop)")
    width, height = raster(look, args.width, args.height, None if args.height else LOOP_LINES)
    gain = look["gain"]

    hum_hz = std(look)[2]
    fps = args.fps or LOOP_FPS.get(look.get("standard") or "", LOOP_FPS[""])
    total = max(1, int(round(args.duration * fps_value(fps))))
    duration = total / fps_value(fps)
    out = (os.path.abspath(args.out) if args.out
           else os.path.join(movies if args.movies else output_folder(), OUTPUT_NAME))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)

    # made under another name: a loop that is there stays until this one is good
    part = os.path.join(os.path.dirname(out), ".making_" + os.path.basename(out))
    cmd = encode_args(width, height, fps, duration,
                      args.codec, args.crf, args.preset, part, look["hiss"], look["tone"],
                      look.get("hum", 0.0), hum_hz)
    print(f"Rendering {width}x{height} @ {fps} fps, {duration:g}s, "
          f"look: {args.look} ({(look.get('standard') or 'no').upper()} standard, block {look['block']}, "
          f"blur {look['blur']}, gain {gain:.3f}, tint {look['tint']}, colour {look.get('chroma', 0):g}, "
          f"hiss {look['hiss']:g}, hum {look.get('hum', 0):g}) -> {out}")
    print("  ffmpeg, fed by this script (alone it only waits for pictures):\n   ",
          " ".join(shlex.quote(a) for a in cmd))
    if args.interactive:
        there = " (replaces the one there)" if os.path.exists(out) else ""
        if ask(f"Make it{there}? (y, n)", "y", lambda v: v.lower()[:1]) != "y":
            sys.exit("Stopped – nothing changed.")
    print("  0% – nothing to type, it ends by itself", flush=True)

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    renderer = StaticRenderer(width, height, look, args.seed)
    step = max(1, total // 10)
    sent = 0
    try:
        try:
            for i in range(total):
                f = renderer.frame()
                proc.stdin.write(np.clip(f, 0.0, 255.0).astype(np.uint8).tobytes())
                sent += 1
                if sent % step == 0 or sent == total:
                    print(f"  {sent}/{total} frames ({100 * sent / total:.0f}%)",
                          flush=True)
        except BrokenPipeError:
            pass                                # ffmpeg stopped: said below
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            rc = proc.wait()
        if rc != 0:
            sys.exit(f"ffmpeg failed (exit {rc}) after {sent} of {total} frames; {out} not changed")
        got = video_frames(part)
        if got is not None and got < total * 0.98:
            sys.exit(f"The video has {got} of {total} frames ({sent} were sent to ffmpeg); "
                     f"{out} not changed.\n{ffmpeg_version()}")
        os.replace(part, out)
    finally:
        if os.path.exists(part):
            os.remove(part)
    side = write_sidecar(out, look, args, width, height, fps, duration, source_hash, overrides)
    print("Saved", out, "and", side)


def video_frames(path: str) -> int | None:
    """How many pictures are in the file (0: sound only); None without ffprobe."""
    if not shutil.which("ffprobe"):
        return None
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
                        "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True)
    n = p.stdout.strip().strip(",")
    return int(n) if n.isdigit() else 0


def ffmpeg_version() -> str:
    p = subprocess.run(["ffmpeg", "-version"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return p.stdout.partition("\n")[0]


def write_sidecar(out: str, look: dict, args, width: int, height: int, fps: str, duration: float,
                  source_hash: str, overrides: dict) -> str:
    """static_video.json beside the video: how it was made, so the local
    player can say when the site's look has changed since (app.py)."""
    import time
    from channel_manager import STATIC_LOOK_KEYS, static_look_hash
    side = os.path.splitext(out)[0] + ".json"
    data = {
        "made": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "video": os.path.basename(out),
        "video_bytes": os.path.getsize(out),
        "standard": look.get("standard") or "none",
        "width": width, "height": height, "fps": fps, "duration": round(duration, 3),
        "codec": args.codec, "crf": args.crf, "preset": args.preset, "seed": args.seed,
        "look_source": args.look,              # "site" (movies/pytv.json) or "config"
        "source_hash": source_hash,            # the look read – the player compares this
        "look_hash": static_look_hash(look),   # the look drawn (with the overrides)
        "overrides": overrides,                # --gain, --standard … given
        "look": {k: look.get(k) for k in STATIC_LOOK_KEYS},
    }
    tmp = side + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, side)
    return side


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped – nothing changed.")
