#!/usr/bin/env python3
"""
test_static_sidecar.py – utilities/make_static.py writes static_video.json
beside the video it renders, and the local player says (once, at start)
when the site's channel-change look no longer matches it – without
touching the video.

Renders half-second clips into a throw-away movies folder.

    python3 utilities/test_static_sidecar.py

Needs ffmpeg.  Exit code 0 = all pass.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from channel_manager import ChannelManager, static_video_problem  # noqa: E402

fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def render(movies: str, *args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, os.path.join(ROOT, "utilities", "make_static.py"),
                           "--movies", movies, "--duration", "0.5", "--preset", "ultrafast", *args],
                          capture_output=True, text=True)


def site(movies: str, transition: dict) -> None:
    with open(os.path.join(movies, "pytv.json"), "w") as f:
        json.dump({"transition": transition}, f)


def problem(movies: str) -> str | None:
    return static_video_problem(os.path.join(movies, "static_video.mp4"), ChannelManager(movies).transition)


def main() -> int:
    if not shutil.which("ffmpeg"):
        print("ffmpeg not found")
        return 2
    t = tempfile.mkdtemp()
    movies = os.path.join(t, "movies")
    os.makedirs(os.path.join(movies, "chan_01"))
    vid, side = os.path.join(movies, "static_video.mp4"), os.path.join(movies, "static_video.json")
    try:
        look = {"type": "static", "standard": "pal", "gain": 1.2, "tint": "#ffeedd", "sec": 1.0}
        site(movies, look)
        r = render(movies)
        check("rendered", r.returncode == 0 and os.path.isfile(vid), r.stderr[-200:])
        s = json.load(open(side)) if os.path.isfile(side) else {}
        check("sidecar beside it: PAL, its 50 fields a second, 160 lines, 4:3",
              s.get("standard") == "pal" and s.get("fps") == "50" and (s.get("width"), s.get("height")) == (214, 160), str(s)[:200])
        check("sidecar: the video's size, the site look, its hashes",
              s.get("video_bytes") == os.path.getsize(vid) and s.get("look_source") == "site"
              and s.get("look", {}).get("tint") == "#ffeedd" and len(s.get("source_hash", "")) == 12)
        check("fresh: no warning", problem(movies) is None, str(problem(movies)))

        site(movies, dict(look, sec=3.0, type="fade"))
        check("only timing changed (burst length, type): no warning", problem(movies) is None,
              str(problem(movies)))
        site(movies, dict(look, gain=2.0))
        p = problem(movies)
        check("the look changed (gain): warning", p is not None and "older site look" in p, str(p))
        site(movies, look)

        before = os.path.getsize(vid), os.path.getmtime(vid)
        r = render(movies, "--gain", "3.0")
        s = json.load(open(side))
        check("--gain: a try-out, the site look unchanged → no warning",
              r.returncode == 0 and problem(movies) is None and s.get("overrides", {}).get("gain") == 3.0,
              str(problem(movies)))
        check("… the look drawn is recorded apart", s.get("look_hash") != s.get("source_hash"))

        r = render(movies, "--look", "config")
        p = problem(movies)
        check("--look config while the site has its own look: warning names it",
              r.returncode == 0 and p is not None and "config" in p, str(p))
        render(movies)

        with open(vid, "ab") as f:
            f.write(b"\0" * 10)
        p = problem(movies)
        check("the video replaced (another size): warning", p is not None and "replaced" in p, str(p))
        render(movies)
        os.remove(side)
        p = problem(movies)
        check("no sidecar: warning", p is not None and "no static_video.json" in p, str(p))

        # the player: one line at start, the video untouched
        render(movies)
        site(movies, dict(look, gain=2.5))
        tm = os.path.join(ROOT, "test_movies", "chan_03")
        for n in os.listdir(tm):
            if n.endswith(".mp4"):
                os.symlink(os.path.join(tm, n), os.path.join(movies, "chan_01", n))
        before = (os.path.getsize(vid), os.path.getmtime(vid), open(side).read())
        code = ("import config, app; config.MOVIES_PATH = %r; config.AUDIO_SINK = 'fakesink'; "
                "tv = app.TVEmulator(); tv.player.close()" % movies)
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                           env=dict(os.environ, PYTV_HEADLESS="1", PYTV_MOVIES_PATH=movies), timeout=120)
        notes = [ln for ln in r.stdout.splitlines() if ln.startswith("Note:") and "static_video" in ln]
        check("player start: one note", len(notes) == 1, r.stdout[-300:] + r.stderr[-300:])
        check("player start: video and sidecar untouched",
              before == (os.path.getsize(vid), os.path.getmtime(vid), open(side).read()))
    finally:
        shutil.rmtree(t)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
