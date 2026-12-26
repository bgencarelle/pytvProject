#!/usr/bin/env python3
"""
make_test_media.py – synthetic channels for benchmarking / headless testing.

Creates a movies-style folder (default: test_movies/) with
  chan_01  1080p30 H.264, two clips  (heaviest decode)
  chan_02   720p24 H.264, two clips
  chan_03   480p30 H.264, 8:9 pixel aspect (4:3 SD, tests aspect handling)
  static_video.mp4  low-res noise + hiss, like utilities/make_static.py
and channels.json (with pause cards).

Needs the ffmpeg CLI (with libx264).  Your real movies/ folder is never
touched unless you pass it explicitly as --out.

    python3 utilities/make_test_media.py              # default set
    python3 utilities/make_test_media.py --seconds 60 --uhd   # adds 4K channel
    python3 utilities/make_test_media.py --audio-sync        # → test_audio/
    python3 utilities/make_test_media.py --audio-sync --hd   # → test_audio_hd/ (1080p25: for copies)

--audio-sync makes channels whose sound is seeded noise (not tones, which
repeat and can't be aligned unambiguously) for utilities/audio_sync_test.py:
  chan_01  two 40 s clips          (steady-state sync)
  chan_02  three 7 s clips + pauses (a clip start every 10 s)
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# (channel, [(source, size, fps, extra -vf, tone Hz), …])
CHANNELS = {
    1: [("testsrc2", "1920x1080", 30, "", 440), ("smptehdbars", "1920x1080", 30, "", 550)],
    2: [("smptebars", "1280x720", 24, "", 660), ("testsrc2", "1280x720", 24, "", 770)],
    3: [("testsrc", "720x480", 30, ",setsar=8/9", 330)],
}
UHD = {4: [("testsrc2", "3840x2160", 30, "", 880)]}


def _ffmpeg(args: list[str]) -> None:
    # +faststart: index (moov) before the data, so browsers – Safari above
    # all – can start playing and seek without first fetching the file's end
    cmd = ["ffmpeg", "-loglevel", "error", "-y", *args[:-1],
           "-movflags", "+faststart", args[-1]]
    print("  $", " ".join(cmd[3:]))
    subprocess.run(cmd, check=True)


def make_clip(out: str, src: str, size: str, fps: int, vf: str, hz: int,
              secs: float) -> None:
    _ffmpeg([
        "-f", "lavfi", "-i", f"{src}=size={size}:rate={fps}",
        "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000",
        "-t", str(secs),
        "-vf", f"format=yuv420p{vf}",
        "-c:v", "libx264", "-preset", "veryfast", "-g", str(fps * 2),
        "-c:a", "aac", "-b:a", "128k", "-shortest", out,
    ])


def make_noise_clip(out: str, seed: int, secs: float, size: str = "640x360", fps: int = 30) -> None:
    _ffmpeg([
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}",
        "-f", "lavfi", "-i",
        f"anoisesrc=color=pink:seed={seed}:sample_rate=48000:amplitude=0.5",
        "-t", str(secs), "-c:v", "libx264", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-g", str(fps),
        "-c:a", "aac", "-b:a", "192k", "-ac", "1", out,
    ])


def make_static(out: str, secs: float) -> None:
    _ffmpeg([
        "-f", "lavfi", "-i", "nullsrc=s=320x240:r=30,geq=random(1)*255:128:128",
        "-f", "lavfi", "-i", "anoisesrc=color=white:sample_rate=48000",
        "-t", str(secs), "-af", "lowpass=f=2000",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", out,
    ])


def channels(out: str) -> None:
    """The folders made here as channels; other channels there stay."""
    import channels_file
    from playlist_builder import build
    store, made = channels_file.load(out), channels_file.from_folders(out)
    store.new.update(made.new)
    for key, c in made.items():
        if store.get(key) is None:
            store.put(key, c)
            for e in c.get("play", []):
                if "file" in e:
                    store.data["videos"].setdefault(e["file"], made.data["videos"][e["file"]])
    build(store)
    store.save()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="test_movies", help="output folder")
    ap.add_argument("--seconds", type=float, default=20.0, help="length of each clip")
    ap.add_argument("--uhd", action="store_true", help="also make a 4K channel (slow)")
    ap.add_argument("--force", action="store_true", help="regenerate existing files")
    ap.add_argument("--audio-sync", action="store_true",
                    help="make noise-audio channels for audio_sync_test.py")
    ap.add_argument("--hd", action="store_true",
                    help="with --audio-sync: 1080p at 25 fps (→ test_audio_hd/), big enough "
                         "for web_copies.py's 720/480/360 copies to be smaller than the original "
                         "– to test players at different LOCAL_QUALITY together")
    a = ap.parse_args()

    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found (apt install ffmpeg)")

    if a.audio_sync:
        out = a.out if a.out != "test_movies" else ("test_audio_hd" if a.hd else "test_audio")
        size, fps = ("1920x1080", 25) if a.hd else ("640x360", 30)
        plan = {1: [(77, 40), (154, 40)], 2: [(131, 7), (262, 7), (393, 7)]}
        for ch, clips in plan.items():
            d = os.path.join(out, f"chan_{ch:02d}")
            os.makedirs(d, exist_ok=True)
            for i, (seed, secs) in enumerate(clips):
                fp = os.path.join(d, f"noise_{secs}s_{i + 1}.mp4")
                if a.force or not os.path.exists(fp):
                    print(f"chan_{ch:02d}: {os.path.basename(fp)}")
                    make_noise_clip(fp, seed, secs, size, fps)
        sfp = os.path.join(out, "static_video.mp4")
        if a.force or not os.path.exists(sfp):
            make_static(sfp, 30)
        channels(out)
        return

    chans = dict(CHANNELS, **(UHD if a.uhd else {}))
    os.makedirs(a.out, exist_ok=True)
    for ch, clips in chans.items():
        d = os.path.join(a.out, f"chan_{ch:02d}")
        os.makedirs(d, exist_ok=True)
        for i, (src, size, fps, vf, hz) in enumerate(clips):
            fp = os.path.join(d, f"{size}_{fps}p_{i + 1}.mp4")
            if a.force or not os.path.exists(fp):
                print(f"chan_{ch:02d}: {os.path.basename(fp)}")
                make_clip(fp, src, size, fps, vf, hz, a.seconds)

    sfp = os.path.join(a.out, "static_video.mp4")
    if a.force or not os.path.exists(sfp):
        print("static_video.mp4")
        make_static(sfp, 30)

    channels(a.out)
    print(f"\nDone.  Run with:  PYTV_MOVIES_PATH={a.out} …")


if __name__ == "__main__":
    main()
