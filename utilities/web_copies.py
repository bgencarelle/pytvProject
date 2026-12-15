#!/usr/bin/env python3
"""
web_copies.py – lighter copies of the channels' videos for the browser player.

1080p masters are heavy to stream.  This makes smaller copies of every
video the channels play (1080p, 720p and 480p, H.264, index first) in
movies/.web/.  The browser player then picks the copy that suits each
viewer's connection (or ?q=… in its link); the local player keeps playing
the originals.

Sync is kept: only the picture is re-encoded – every frame keeps its
timestamp (same count, same rate) and the audio is copied untouched – and
each copy is checked against its original (duration, frame rate, audio
start) before it is used.

    python3 utilities/web_copies.py              # make what is missing
    python3 utilities/web_copies.py --list       # what exists, what is missing
    python3 utilities/web_copies.py --rungs 720,480 --jobs 2
    python3 utilities/web_copies.py --clean      # drop copies nobody plays
    python3 utilities/web_copies.py --crf 18     # finer picture, bigger files
    python3 utilities/web_copies.py --preset medium   # slower, a little smaller

Picture quality is x264's CRF: lower is finer (18 ≈ indistinguishable from
the original, 20 – the default – very close, 23 x264's usual).  Copies
made with another setting are made again on the next run.  All sizes of a
video are made in one pass (the original is read once), at x264's
"veryfast" speed – about twice as fast as "medium"; --crf sets the
picture, a slower preset mostly packs it a little tighter.

Run it again after adding videos (after Save, the setup page says how
many videos have no copies yet).  It works at low priority (nice), so playback carries on; a
video is skipped for a size that would not be smaller than the original.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import config                                   # noqa: E402
from ordering import channel_videos             # noqa: E402

WEB_DIR = ".web"                    # inside the movies folder
INDEX = "index.json"
# name → (height, max kbit/s of the picture)
# (only the busiest moments reach the limit; the quality setting decides the rest)
RUNGS = {"1080": (1080, 8000), "720": (720, 4000), "480": (480, 1500)}
DEFAULT_CRF = 20
# x264 speed; the picture is set by --crf, a slower preset only packs it a
# little tighter
DEFAULT_PRESET = "veryfast"
PRESETS = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"]
# copies made before these were kept with each copy
OLD_CRF = 23
OLD_MAX = {"1080": 5000, "720": 2500, "480": 1000}
CHAN_RE = re.compile(r"^chan_(\d+)$", re.IGNORECASE)
# audio a browser plays inside MP4 – copied as it is; anything else is
# re-encoded to AAC (which can move it by a few ms, so it is reported)
COPY_AUDIO = {"aac", "mp3", "opus"}


# ── what the channels play ──────────────────────────────────────────────────
def channel_dirs(movies: str) -> list[str]:
    out = [e.path for e in os.scandir(movies)
           if e.is_dir() and CHAN_RE.match(e.name)]
    hidden = os.path.join(movies, "hidden")
    if os.path.isdir(hidden):
        out += [e.path for e in os.scandir(hidden)
                if e.is_dir() and not e.name.startswith(".")]
    return sorted(out)


def played_videos(movies: str) -> list[str]:
    """Real paths of every video some channel plays, each once."""
    seen: dict[str, None] = {}
    for d in channel_dirs(movies):
        for rel in channel_videos(d):
            seen.setdefault(os.path.realpath(os.path.join(d, rel)))
    return list(seen)


def copy_name(real: str, rung: str) -> str:
    return f"{hashlib.sha1(real.encode()).hexdigest()[:16]}-{rung}.mp4"


# ── index of copies (read by web_player.py) ─────────────────────────────────
def load_index(movies: str) -> dict:
    try:
        with open(os.path.join(movies, WEB_DIR, INDEX), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_index(movies: str, index: dict) -> None:
    d = os.path.join(movies, WEB_DIR)
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, INDEX + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=1)
    os.replace(tmp, os.path.join(d, INDEX))


def source_key(real: str) -> dict:
    st = os.stat(real)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns}


# ── probing ────────────────────────────────────────────────────────────────
def probe(fp: str) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=index,codec_type,codec_name,width,height,r_frame_rate,"
         "avg_frame_rate,start_time,duration,bit_rate,nb_frames:format=duration,bit_rate",
         "-of", "json", fp], capture_output=True, text=True, timeout=120)
    if out.returncode:
        raise RuntimeError(out.stderr.strip() or "ffprobe failed")
    return json.loads(out.stdout)


def _video(info: dict) -> dict:
    return next(s for s in info["streams"] if s["codec_type"] == "video")


def _audio(info: dict) -> dict | None:
    return next((s for s in info["streams"] if s["codec_type"] == "audio"), None)


def _rate(s: str) -> float:
    n, _, d = (s or "0/1").partition("/")
    return float(n) / float(d or 1) if float(d or 1) else 0.0


def _f(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ── making one copy ────────────────────────────────────────────────────────
RUNNING: set[subprocess.Popen] = set()   # ffmpegs to stop on Ctrl-C
STOP = threading.Event()


def make_copies(real: str, rungs: list[str], out_dir: str, src: dict,
                crf: int, preset: str) -> dict:
    """Encode *real* once into every size in *rungs* (the original is read
    and decoded once for all of them).  Returns {rung: index entry, or the
    exception that kept that size from being made}."""
    v = _video(src)
    fps = _rate(v.get("r_frame_rate")) or _rate(v.get("avg_frame_rate")) or 25.0
    a = _audio(src)
    if a is None:
        audio = []
    elif a.get("codec_name") in COPY_AUDIO:
        audio = ["-map", "0:a:0", "-c:a", "copy"]
    else:
        audio = ["-map", "0:a:0", "-c:a", "aac", "-b:a", "192k"]
    tmps = {r: os.path.join(out_dir, copy_name(real, r)) + ".part.mp4" for r in rungs}
    # one decode, split into one scaled picture per size
    chains = [f"[0:v:0]split={len(rungs)}" + "".join(f"[s{k}]" for k in range(len(rungs)))]
    chains += [f"[s{k}]scale=-2:'min({RUNGS[r][0]},ih)'[o{k}]" for k, r in enumerate(rungs)]
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-i", real, "-filter_complex", ";".join(chains)]
    for k, r in enumerate(rungs):
        kbps = RUNGS[r][1]
        cmd += ["-map", f"[o{k}]",
                # picture: smaller, a keyframe every second (quick start mid-clip)
                "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
                "-maxrate", f"{kbps}k", "-bufsize", f"{2 * kbps}k", "-pix_fmt", "yuv420p",
                "-g", str(max(1, round(fps))), "-sc_threshold", "0",
                # every frame keeps its time: no frames added or dropped
                "-fps_mode", "passthrough",
                *audio, "-movflags", "+faststart", "-map_metadata", "-1", tmps[r]]
    nice = ["nice", "-n", "19"] if shutil.which("nice") else []
    p = subprocess.Popen(nice + cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                         text=True, start_new_session=True)   # Ctrl-C is ours to pass on
    RUNNING.add(p)
    if STOP.is_set():                    # Ctrl-C came while it was starting
        p.terminate()
    try:
        _, err = p.communicate()
    finally:
        RUNNING.discard(p)
    if p.returncode or STOP.is_set():
        for t in tmps.values():
            _rm(t)
        raise RuntimeError("stopped" if STOP.is_set() else
                           (err.strip()[-400:] or "ffmpeg failed"))
    out: dict = {}
    for r, tmp in tmps.items():
        try:
            got = probe(tmp)
            check(src, got)
        except Exception as e:           # noqa: BLE001 – this size only
            _rm(tmp)
            out[r] = e
            continue
        fp = tmp[:-len(".part.mp4")]
        os.replace(tmp, fp)
        gv = _video(got)
        dur = _f(got["format"].get("duration")) or 1.0
        out[r] = {"file": os.path.basename(fp), "height": int(gv.get("height") or 0),
                  "kbps": round(os.path.getsize(fp) * 8 / dur / 1000),
                  "crf": crf, "max": RUNGS[r][1],
                  "audio": "copied" if a is None or a.get("codec_name") in COPY_AUDIO
                           else "re-encoded"}
    return out


def check(src: dict, got: dict) -> None:
    """The copy must line up with the original, frame for frame."""
    sv, gv = _video(src), _video(got)
    sfps = _rate(sv.get("r_frame_rate")) or _rate(sv.get("avg_frame_rate"))
    gfps = _rate(gv.get("r_frame_rate")) or _rate(gv.get("avg_frame_rate"))
    if sfps and gfps and abs(sfps - gfps) > 0.01:
        raise RuntimeError(f"frame rate changed: {sfps:.3f} → {gfps:.3f}")
    frame = 1.0 / (sfps or 25.0)
    sd = _f(sv.get("duration")) or _f(src["format"].get("duration"))
    gd = _f(gv.get("duration")) or _f(got["format"].get("duration"))
    if abs(sd - gd) > frame * 1.01:
        raise RuntimeError(f"video length changed: {sd:.3f} s → {gd:.3f} s")
    if abs(_f(sv.get("start_time")) - _f(gv.get("start_time"))) > frame * 0.5:
        raise RuntimeError("video start moved")
    sa, ga = _audio(src), _audio(got)
    if (sa is None) != (ga is None):
        raise RuntimeError("audio track lost")
    if sa and abs(_f(sa.get("start_time")) - _f(ga.get("start_time"))) > 0.0015:
        raise RuntimeError(f"audio start moved: {_f(sa.get('start_time')):.4f} → "
                           f"{_f(ga.get('start_time')):.4f} s")


def _rm(fp: str) -> None:
    try:
        os.remove(fp)
    except OSError:
        pass


# ── planning ───────────────────────────────────────────────────────────────
def orig_info(src: dict, real: str) -> dict:
    """The original's picture height and overall rate – so the browser
    can choose it for big screens on fast lines."""
    v = _video(src)
    dur = _f(src["format"].get("duration")) or 1.0
    return {"height": int(v.get("height") or 0),
            "kbps": round(os.path.getsize(real) * 8 / dur / 1000)}


def wanted(src: dict, rungs: list[str]) -> list[str]:
    """Sizes worth making for this original: not taller than it, and
    lighter than it."""
    v = _video(src)
    h = int(v.get("height") or 0)
    kb = (_f(v.get("bit_rate")) or _f(src["format"].get("bit_rate"))) / 1000
    out = []
    for r in rungs:
        height, kbps = RUNGS[r]
        if h and height > h:
            continue
        if kb and kb <= kbps * 1.25:
            continue                    # would not save much
        out.append(r)
    return out


def same_settings(e: dict, rung: str, crf: int) -> bool:
    """Was this copy made with today's quality setting and size limit?"""
    return (e.get("crf", OLD_CRF) == crf
            and e.get("max", OLD_MAX.get(rung)) == RUNGS[rung][1])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--movies", default=config.MOVIES_PATH)
    ap.add_argument("--rungs", default=",".join(RUNGS),
                    help="sizes to make, from " + ", ".join(RUNGS) + " (default: all)")
    ap.add_argument("--jobs", type=int, default=1,
                    help="copies made at once (default 1: gentle on a server)")
    ap.add_argument("--crf", type=int, default=DEFAULT_CRF,
                    help=f"picture quality, lower is finer: 18 ≈ the original, "
                         f"{DEFAULT_CRF} (default) very close, 23 x264's usual")
    ap.add_argument("--preset", default=DEFAULT_PRESET, choices=PRESETS,
                    help=f"x264 speed: slower makes slightly smaller files for the same "
                         f"picture (default {DEFAULT_PRESET}; medium is about twice as slow)")
    ap.add_argument("--list", action="store_true", help="only show what is there")
    ap.add_argument("--clean", action="store_true",
                    help="delete copies of videos no channel plays any more")
    a = ap.parse_args()
    if not 14 <= a.crf <= 30:
        sys.exit("--crf: choose 14–30 (18 ≈ the original, 23 x264's usual)")
    sys.stdout.reconfigure(line_buffering=True)   # each line shows up at once, also in a log
    movies = a.movies if os.path.isabs(a.movies) else os.path.join(ROOT, a.movies)
    movies = os.path.realpath(movies)
    rungs = [r.strip() for r in a.rungs.split(",") if r.strip()]
    bad = [r for r in rungs if r not in RUNGS]
    if bad:
        sys.exit(f"unknown size(s): {', '.join(bad)} – choose from {', '.join(RUNGS)}")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        sys.exit("ffmpeg is needed:  sudo apt install ffmpeg")

    vids = played_videos(movies)
    index = load_index(movies)
    out_dir = os.path.join(movies, WEB_DIR)
    os.makedirs(out_dir, exist_ok=True)

    # entries for changed originals are dropped
    for real in list(index):
        try:
            if index[real].get("src") != source_key(real):
                for e in index[real].get("rungs", {}).values():
                    _rm(os.path.join(out_dir, e["file"]))
                del index[real]
        except OSError:
            pass

    todo, have, redo = [], 0, 0
    for real in vids:
        ent = index.get(real) or {}
        made = {r: e for r, e in ent.get("rungs", {}).items()
                if os.path.isfile(os.path.join(out_dir, e["file"]))}
        skip = set(ent.get("skip", []))
        for r in rungs:
            if r in made and same_settings(made[r], r, a.crf):
                have += 1
            elif r in made:
                redo += 1               # the old copy plays until the new one is ready
                todo.append((real, r))
            elif r not in skip:
                todo.append((real, r))
    print(f"{len(vids)} videos in channels; {have} copies ready at crf {a.crf}, "
          f"{len(todo)} to check/make ({', '.join(rungs)})"
          + (f", {redo} of them made again (other quality or limit)" if redo else ""))

    if a.clean:
        keep = set(vids)
        gone = [r for r in index if r not in keep]
        for real in gone:
            for e in index[real].get("rungs", {}).values():
                _rm(os.path.join(out_dir, e["file"]))
            del index[real]
        known = {e["file"] for v in index.values() for e in v.get("rungs", {}).values()}
        for name in os.listdir(out_dir):
            if name.endswith(".mp4") and name not in known:
                _rm(os.path.join(out_dir, name))
        save_index(movies, index)
        print(f"removed copies of {len(gone)} video(s) no channel plays")
    if a.list:
        for real in vids:
            ent = index.get(real, {})
            r = ent.get("rungs", {})
            have_s = ", ".join("%sp %s kb/s crf %s max %s" % (k, v["kbps"], v.get("crf", OLD_CRF),
                                                               v.get("max", OLD_MAX.get(k)))
                               for k, v in sorted(r.items(), key=lambda x: -int(x[0])))
            if not have_s:
                have_s = ("original is light already" if ent.get("skip")
                          else "no copies yet (plays the original)")
            print(f"  {have_s:60}  {real}")
        return 0
    # the originals' size and rate, for the browser's choice
    for real in vids:
        ent = index.get(real)
        if ent is None or "orig" not in ent:
            try:
                info = orig_info(probe(real), real)
            except Exception:                  # noqa: BLE001 – reported later
                continue
            index.setdefault(real, {"src": source_key(real), "rungs": {}, "skip": []})["orig"] = info
    save_index(movies, index)
    if a.clean and not todo:
        return 0

    lock = threading.Lock()
    failed = 0

    per_video: dict[str, list[str]] = {}      # one ffmpeg per video, all its sizes
    for real, rung in todo:
        per_video.setdefault(real, []).append(rung)

    def one(real):
        if STOP.is_set():
            raise RuntimeError("stopped")
        src = probe(real)
        rungs = per_video[real]
        want = wanted(src, rungs)
        made = make_copies(real, want, out_dir, src, a.crf, a.preset) if want else {}
        return {r: made.get(r, "skip") for r in rungs}

    ex = cf.ThreadPoolExecutor(max(1, a.jobs))
    futs = {ex.submit(one, real): real for real in per_video}
    n = 0
    try:
        for fut in cf.as_completed(futs):
            real = futs[fut]
            name = os.path.basename(real)
            try:
                res = fut.result()
            except Exception as e:          # noqa: BLE001 – report and go on
                res = {r: e for r in per_video[real]}
            with lock:
                ent = index.setdefault(real, {"src": source_key(real), "rungs": {}, "skip": []})
                for rung, got in res.items():
                    n += 1
                    if got == "skip":
                        ent.setdefault("skip", []).append(rung)
                        print(f"[{n}/{len(todo)}] {rung}p {name}: not needed (original is small enough)")
                    elif isinstance(got, Exception):
                        failed += 1
                        print(f"[{n}/{len(todo)}] {rung}p {name}: NOT made – {got}")
                    else:
                        ent["rungs"][rung] = got
                        note = "" if got["audio"] == "copied" else "  (audio re-encoded)"
                        print(f"[{n}/{len(todo)}] {rung}p {name}: {got['kbps']} kb/s{note}")
                save_index(movies, index)
    except KeyboardInterrupt:            # one Ctrl-C stops everything
        STOP.set()
        ex.shutdown(wait=False, cancel_futures=True)
        for p in list(RUNNING):
            p.terminate()
        ex.shutdown(wait=True)
        for name in os.listdir(out_dir):
            if name.endswith(".part.mp4"):
                _rm(os.path.join(out_dir, name))
        with lock:
            save_index(movies, index)
        _touch_changed(movies)
        print("\nstopped – the copies made so far are kept; run again to carry on")
        return 130
    ex.shutdown()
    print("done" + (f" – {failed} failed" if failed else "") +
          ".  The browser player uses the copies within a few seconds.")
    _touch_changed(movies)
    return 1 if failed else 0


def _touch_changed(movies: str) -> None:
    """Make a running web_player.py reload (as configure.py does)."""
    try:
        from channel_manager import CHANGED_STAMP
        import time
        with open(os.path.join(movies, CHANGED_STAMP), "w") as f:
            f.write(f"{time.time()}\n")
    except Exception:                      # noqa: BLE001
        pass


if __name__ == "__main__":
    sys.exit(main())
