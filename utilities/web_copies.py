#!/usr/bin/env python3
"""
web_copies.py – lighter copies of the channels' videos for the browser player.

1080p masters are heavy to stream.  This makes smaller copies of every
video the channels play (1080p, 720p, 480p, 360p and 180p, H.264) in the
folder pytv-copies.  They are fragmented MP4 (a small header, then a piece
per second): a browser starts anywhere in a clip after a few KB, where an
"index first" MP4 needs its whole index – 1.3 MB for half an hour – before
the first frame.  Copies made before that are rewritten on the next run
(no re-encode, seconds each, checked against themselves).  The browser player then picks the copy that suits each
viewer's connection (or ?q=… in its link); the local player keeps playing
the originals.

Sync is kept: only the picture is re-encoded – every frame keeps its
timestamp (same count, same rate) and the audio is copied untouched (but
for the slow-line sizes, 360p and 180p, whose sound is made lighter when
the original's is heavy) – and each copy is checked against its original
(duration, frame rate, audio start) before it is used.

    python3 utilities/web_copies.py              # make what is missing
    python3 utilities/web_copies.py --list       # what exists, what is missing
    python3 utilities/web_copies.py --rungs 720,480 --jobs 2
    python3 utilities/web_copies.py --clean      # drop copies nobody plays
    python3 utilities/web_copies.py --crf 18     # finer picture, bigger files
    python3 utilities/web_copies.py --preset medium   # slower, a little smaller
    python3 utilities/web_copies.py --rungs 720,480 --deletable   # originals you may delete
    python3 utilities/web_copies.py --copies-dir /mnt/big/pytv-copies   # keep them there
    python3 utilities/web_copies.py --auto       # the sizes the setup page allows

--auto makes every size from the setup page's "best picture" down to the
smallest (720 → 720, 480, 360, 180; the originals → all).  It is what
runs by itself after each Save in the setup page, when setup_server.sh
installed pytv-copies.path; a run already going is left to carry on.

Each copy is named after its original, in the same folders, so you can
see what it is a copy of:

    /srv/films/Interviews/01_a.mov  →  pytv-copies/srv/films/Interviews/01_a.mov [720p].mp4
                                       pytv-copies/srv/films/Interviews/01_a.mov [captions].srt

(with the copies next to the originals' folder, e.g. /srv/pytv-copies,
that is pytv-copies/films/Interviews/…).  Copies made by older versions
(named by a number, in the hidden movies/.web or .pytv-copies) are
renamed so on the next run – nothing is made again.

Where the copies go is asked on the first run: movies/pytv-copies, or a
folder next to the originals (pytv-copies, on their disk); movies/.web,
where the players look, leads there.  --copies-dir moves them later.  --min-free (default 5 GB)
is kept free on that disk: no video is started without room for its
copies, and encoding stops if the disk gets close to full.  One run at a
time (movies/.web.lock).

Picture quality is x264's CRF: lower is finer (18 ≈ indistinguishable from
the original, 20 – the default – very close, 23 x264's usual).  Copies
made with another setting are made again on the next run.  All sizes of a
video are made in one pass (the original is read once), at x264's
"veryfast" speed – about twice as fast as "medium"; --crf sets the
picture, a slower preset mostly packs it a little tighter.

Run it again after adding videos (after Save, the setup page says how
many videos have no copies yet).  It works at low priority (nice), so playback carries on.
Every video gets every size asked for – even one whose original is already
light – so each has the same set of files (a picture is never enlarged: a
copy of a 576-line original stays 576 lines in the "720" file).

Originals can be deleted once their copies are made: both players and the
setup page then use the copies in their place – same channel, same place
in it, same length (measured from the original and kept in the index),
same captions (kept here too).  --deletable lists the originals that are
ready for that, one per line; nothing is deleted by this script.  After
that, nothing can be made again from those videos (another --crf, a new
size), and --clean, for a video taken out of every channel, deletes the
last copy there is.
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
import captions                                 # noqa: E402
from copy_length import set_length              # noqa: E402
try:                                            # the playlist builder's own measure
    from playlist_builder import _probe_duration_us   # noqa: E402
except Exception:                               # noqa: BLE001 – no PyAV: ffprobe's
    _probe_duration_us = None

WEB_DIR = ".web"                    # inside the movies folder
INDEX = "index.json"
# name → (height, max kbit/s of the picture)
# (only the busiest moments reach the limit; the quality setting decides the rest)
RUNGS = {"1080": (1080, 8000), "720": (720, 4000), "480": (480, 1500),
         "360": (360, 700), "180": (180, 250)}
# the smallest sizes are for slow lines: their sound is made lighter too
# (AAC at this many kbit/s) when the original's is heavier – otherwise the
# sound would weigh more than the picture
LOW_AUDIO = {"360": 96, "180": 64}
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
# the copies' MP4 layout: fragmented, a fragment per keyframe (every
# second), with a table of them up front (global_sidx).  delay_moov, not
# empty_moov: the header is written once the first fragment's times are
# known, so it keeps the edit lists – with empty_moov the picture lands
# 80 ms late (B-frames) and the sound 21 ms (AAC's lead-in), and check()
# turns the copy down
FRAG_MOVFLAGS = "+frag_keyframe+delay_moov+default_base_moof+global_sidx"
# the picture's transfer tag (H.264's VUI): sRGB, not BT.709 as cameras and
# the originals have it.  Apple's browsers (Safari, Chrome on macOS, iOS)
# colour-manage video and show BT.709 lighter, washed out (the "gamma
# shift"); tagged sRGB they show the values as they are – as the local
# player (display.py: no colour management), Linux and Windows do anyway.
# Only the tag: the picture's bytes, matrix and range are as they were
# (utilities/color_test.py shows it per device).
# Safari goes by the MP4 header's tag (the colr box), not the stream's:
# both are set (set_colr; measured with color_test.py's page: both sRGB,
# Safari as the local player; either BT.709, lighter – greys to the 0.89)
SRGB_BSF = "h264_metadata=transfer_characteristics=13"
SRGB = 13
FMT = "frag-srgb2"                  # an index entry's "fmt": made in that layout, both tags sRGB
# an older one: "frag-srgb" (only the stream's tag) gets its header's set
# in place (2 bytes); anything older is rewritten (remux_frag, no re-encode)
FMT_HEAD_ONLY = "frag-srgb"


def set_colr(fp: str, trc: int = SRGB) -> bool:
    """The MP4 header's colour box (colr nclx) transfer field set to *trc*,
    in place – 2 bytes, nothing else in the file moves.  False: no box."""
    with open(fp, "r+b") as f:
        b = f.read(1 << 18)                # the header (moov) is up front in the copies
        i = b.find(b"colrnclx")
        if i < 0:
            return False
        if int.from_bytes(b[i + 10:i + 12], "big") != trc:
            f.seek(i + 10)
            f.write(trc.to_bytes(2, "big"))
    return True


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


COPIES = "pytv-copies"              # the copies' folder (movies/.web leads there)
NAME_MAX = 240                      # bytes in a file name (most disks allow 255)


def copy_rel(real: str, out_dir: str, rung: str) -> str:
    """Where in the copies' folder the copy of *real* goes – named after it
    and in the same folders, so you can tell what it is a copy of:

        /srv/films/Interviews/01_a.mov → srv/films/Interviews/01_a.mov [720p].mp4
                                          srv/films/Interviews/01_a.mov [captions].srt

    Folders next to the copies' folder lose that start: with the copies in
    /mnt/big/pytv-copies, /mnt/big/library/01_a.mov's are under library/.
    *rung* is a size ("720") or "cc" (the captions)."""
    base = os.path.dirname(out_dir)
    rel = (os.path.relpath(real, base) if real.startswith(base + os.sep)
           else real.lstrip(os.sep))
    folder, name = os.path.split(rel)
    tail = " [captions].srt" if rung == "cc" else f" [{rung}p].mp4"
    if len((name + tail).encode()) > NAME_MAX:     # a very long name: shortened, kept apart
        cut = name.encode()[:NAME_MAX - len(tail.encode()) - 10].decode(errors="ignore")
        name = f"{cut}~{hashlib.sha1(real.encode()).hexdigest()[:8]}"
    return os.path.join(folder, name + tail)


def in_copies(out_dir: str, rel) -> str | None:
    """The file of an index name (None if it would lead outside)."""
    rel = str(rel or "")
    parts = rel.split("/")
    if not rel or os.path.isabs(rel) or ".." in parts or "" in parts:
        return None
    return os.path.join(out_dir, rel)


def _drop(out_dir: str, rel) -> None:
    """Delete a copy and the folders it leaves empty."""
    fp = in_copies(out_dir, rel)
    if not fp:
        return
    _rm(fp)
    d = os.path.dirname(fp)
    while d.startswith(out_dir + os.sep):
        try:
            os.rmdir(d)
        except OSError:
            break
        d = os.path.dirname(d)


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
PARTS: set[str] = set()                  # copies being written (*.part.mp4)
STOP = threading.Event()


def light_audio(a: dict | None, rung: str) -> bool:
    """Is this size's sound made lighter than the original's?"""
    lim = LOW_AUDIO.get(rung)
    return bool(a and lim and (_f(a.get("bit_rate")) / 1000 or 1e9) > lim * 1.25)


def audio_args(a: dict | None, rung: str) -> list[str]:
    if a is None:
        return []
    if light_audio(a, rung):
        return ["-map", "0:a:0", "-c:a", "aac", "-b:a", f"{LOW_AUDIO[rung]}k"]
    if a.get("codec_name") in COPY_AUDIO:
        return ["-map", "0:a:0", "-c:a", "copy"]
    return ["-map", "0:a:0", "-c:a", "aac", "-b:a", "192k"]


def make_copies(real: str, rungs: list[str], out_dir: str, src: dict,
                crf: int, preset: str, base: str | None = None) -> dict:
    """Encode *real* once into every size in *rungs* (the original is read
    and decoded once for all of them) – or, with *base*, a bigger copy of it
    instead (far less to read and decode; it keeps every frame of the
    original).  Each new copy is checked against the original either way.
    Returns {rung: index entry, or the exception that kept that size from
    being made}."""
    v = _video(src)
    fps = _rate(v.get("r_frame_rate")) or _rate(v.get("avg_frame_rate")) or 25.0
    a = _audio(src)                         # the original's sound
    a_in = _audio(probe(base)) if base else a   # the sound read: the copy's, with *base*
    audio = {r: audio_args(a_in, r) for r in rungs}
    tmps = {r: os.path.join(out_dir, copy_rel(real, out_dir, r)) + ".part.mp4" for r in rungs}
    for t in tmps.values():
        os.makedirs(os.path.dirname(t), exist_ok=True)
        PARTS.add(t)
    try:
        return _encode(base or real, rungs, out_dir, src, crf, preset, fps, a, audio, tmps,
                       strict=bool(base))
    finally:
        for t in tmps.values():
            PARTS.discard(t)                # half-made: gone, and folders left empty
            _drop(out_dir, os.path.relpath(t, out_dir))


def _encode(inp, rungs, out_dir, src, crf, preset, fps, a, audio, tmps,
            strict=False) -> dict:
    # one decode, split into one scaled picture per size
    chains = [f"[0:v:0]split={len(rungs)}" + "".join(f"[s{k}]" for k in range(len(rungs)))]
    chains += [f"[s{k}]scale=-2:'min({RUNGS[r][0]},ih)'[o{k}]" for k, r in enumerate(rungs)]
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-i", inp, "-filter_complex", ";".join(chains)]
    for k, r in enumerate(rungs):
        kbps = RUNGS[r][1]
        cmd += ["-map", f"[o{k}]",
                # picture: smaller, a keyframe every second (quick start mid-clip)
                "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
                "-maxrate", f"{kbps}k", "-bufsize", f"{2 * kbps}k", "-pix_fmt", "yuv420p",
                "-g", str(max(1, round(fps))), "-sc_threshold", "0",
                # every frame keeps its time: no frames added or dropped
                "-fps_mode", "passthrough",
                *audio[r], "-bsf:v", SRGB_BSF,
                "-movflags", FRAG_MOVFLAGS, "-map_metadata", "-1", tmps[r]]
    nice = ["nice", "-n", "19"] if shutil.which("nice") else []
    p = subprocess.Popen(nice + cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                         text=True, start_new_session=True)   # Ctrl-C is ours to pass on
    RUNNING.add(p)
    if STOP.is_set() or DISK_LOW.is_set():   # stopped while it was starting
        p.terminate()
    try:
        _, err = p.communicate()
    finally:
        RUNNING.discard(p)
    # from one of our own copies, any error at all means it is damaged (the
    # original is used instead); an original's small flaws are let be
    if p.returncode or (strict and err.strip()) or STOP.is_set() or DISK_LOW.is_set():
        for t in tmps.values():
            _rm(t)
        raise RuntimeError("stopped" if STOP.is_set() else
                           "stopped: the disk is nearly full" if DISK_LOW.is_set() else
                           (_ff_error(err) or "ffmpeg failed"))
    out: dict = {}
    for r, tmp in tmps.items():
        try:
            set_length(tmp)              # the header's length (Firefox: copy_length.py)
            set_colr(tmp)                # the header's colour tag (Safari)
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
        out[r] = {"file": os.path.relpath(fp, out_dir), "height": int(gv.get("height") or 0),
                  "kbps": round(os.path.getsize(fp) * 8 / dur / 1000),
                  "crf": crf, "max": RUNGS[r][1], "fmt": FMT,
                  "audio": "copied" if a is None or (a.get("codec_name") in COPY_AUDIO
                                                       and audio[r][-1:] == ["copy"])
                           else "re-encoded"}
    return out


def remux_frag(fp: str) -> None:
    """Rewrite one copy in place in the fragmented layout (FRAG_MOVFLAGS),
    its picture tagged sRGB (SRGB_BSF): the same packets, nothing re-encoded.  The new file must line up with
    the old one (check) before it replaces it."""
    tmp = fp + ".part.mp4"
    PARTS.add(tmp)
    nice = ["nice", "-n", "19"] if shutil.which("nice") else []
    try:
        p = subprocess.run(nice + ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                                   "-i", fp, "-map", "0", "-c", "copy", "-bsf:v", SRGB_BSF,
                                   "-movflags", FRAG_MOVFLAGS,
                                   "-map_metadata", "-1", tmp],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if p.returncode:
            raise RuntimeError(_ff_error(p.stderr) or "ffmpeg failed")
        set_length(tmp)
        set_colr(tmp)
        check(probe(fp), probe(tmp))
        os.replace(tmp, fp)              # players that have the old file open keep it
    finally:
        PARTS.discard(tmp)
        if os.path.exists(tmp):
            _rm(tmp)


def _ff_error(err: str) -> str:
    """ffmpeg's last few lines, whole and without its memory addresses."""
    lines = [re.sub(r" @ 0x[0-9a-f]+", "", ln).strip() for ln in err.splitlines()]
    seen: list[str] = []
    for ln in lines:
        if ln and ln not in seen:
            seen.append(ln)
    return "\n      ".join(ln[:200] for ln in seen[-4:])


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


def keep_facts(real: str, ent: dict, out_dir: str) -> None:
    """What the players need of an original once it is deleted: its length
    exactly as the playlist builder measures it, and its captions."""
    key = source_key(real)
    if ent.get("dur_src") != key or not ent.get("dur_us"):
        dur = _probe_duration_us(real) if _probe_duration_us else 0
        if not dur:
            info = probe(real)
            dur = int(_f(_video(info).get("duration")) * 1_000_000
                      or _f(info["format"].get("duration")) * 1_000_000)
        if dur:
            ent["dur_us"], ent["dur_src"] = dur, key
    srt = captions.find_srt(real)
    if srt and not os.path.realpath(srt).startswith(out_dir + os.sep):
        dst = os.path.join(out_dir, copy_rel(real, out_dir, "cc"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        a, b = os.stat(srt), (os.stat(dst) if os.path.isfile(dst) else None)
        if not b or (a.st_size, int(a.st_mtime)) != (b.st_size, int(b.st_mtime)):
            shutil.copy2(srt, dst + ".tmp")
            os.replace(dst + ".tmp", dst)
        ent["srt"] = os.path.relpath(dst, out_dir)
    elif not srt:
        ent.pop("srt", None)


def deletable(real: str, ent: dict, rungs: list[str], crf: int, out_dir: str) -> str:
    """"" if *real* may be deleted (its copies stand in for it), else why not."""
    made = ent.get("rungs", {})
    lack = [r for r in rungs if not (r in made and same_settings(made[r], r, crf)
                                     and os.path.isfile(in_copies(out_dir, made[r]["file"]) or ""))]
    if lack:
        return "no " + "/".join(f"{r}p" for r in lack) + " copy yet"
    if not ent.get("dur_us") or ent.get("dur_src") != source_key(real):
        return "length not recorded yet"
    if captions.find_srt(real) and not os.path.isfile(in_copies(out_dir, ent.get("srt")) or ""):
        return "captions not kept yet"
    return ""


def same_settings(e: dict, rung: str, crf: int) -> bool:
    """Was this copy made with today's quality setting and size limit?"""
    return (e.get("crf", OLD_CRF) == crf
            and e.get("max", OLD_MAX.get(rung)) == RUNGS[rung][1])


# ── where the copies live, and room for them ───────────────────────────────
MOVING = ".moving"                  # copies being moved collect in <dir>.moving
DISK_LOW = threading.Event()        # the disk got close to full while encoding


def free_bytes(path: str) -> int:
    """Free space for us on the disk *path* is on (or would be on)."""
    p = os.path.abspath(path)
    while not os.path.exists(p) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    st = os.statvfs(p)
    return st.f_bavail * st.f_frsize


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB"


def _dev(path: str) -> int:
    p = os.path.abspath(path)
    while not os.path.exists(p) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    return os.stat(p).st_dev


def parallel_dir(movies: str, vids: list[str]) -> str | None:
    """<parent of the originals' folder>/pytv-copies – next to the
    originals, on their disk – or None if that makes no sense here."""
    outside = [os.path.dirname(v) for v in vids
               if os.path.isfile(v) and not v.startswith(movies + os.sep)]
    if not outside:
        return None
    try:
        common = os.path.commonpath(outside)
    except ValueError:
        return None
    parent = os.path.dirname(common)
    if len([x for x in parent.split(os.sep) if x]) < 2 or not os.access(parent, os.W_OK):
        return None                                # too high up ("/", "/mnt"), or not ours
    return os.path.join(parent, COPIES)


def ask_place(movies: str, vids: list[str]) -> str | None:
    """First run: ask where the copies go.  Returns a folder for them, or
    None for movies/pytv-copies."""
    inside = os.path.join(movies, COPIES)
    other = parallel_dir(movies, vids)
    if not sys.stdin.isatty():
        print(f"copies go in {inside}  (to put them elsewhere, e.g. on a bigger disk: "
              f"--copies-dir DIR)")
        return None
    w = max(len(inside), len(other or ""))
    say = sys.stderr.write
    say("\nWhere should the copies go?  They can take many GB.\n")
    say(f"  1) {inside:{w}}  {_gb(free_bytes(inside))} free  (in the movies folder)\n")
    if other:
        say(f"  2) {other:{w}}  {_gb(free_bytes(other))} free  (next to the originals)\n")
    best = "2" if other and free_bytes(other) > free_bytes(inside) else "1"
    say(f"Choose {'1 or 2' if other else '1'} [{best}], or type another folder: ")
    sys.stderr.flush()
    ans = sys.stdin.readline()
    if not ans:
        sys.exit("\nno answer – nothing done")
    ans = ans.strip() or best
    if ans == "1":
        return None
    if ans == "2" and other:
        return other
    if ans in ("1", "2"):
        sys.exit("no such choice")
    return os.path.abspath(os.path.expanduser(ans))


def _files(d: str) -> list[str]:
    """The copies' files in *d*, sub-folders too, as paths inside it (not
    half-made or half-moved ones)."""
    out = []
    for top, dirs, names in os.walk(d):
        dirs.sort()
        for n in sorted(names):
            if not n.endswith((".part.mp4", ".part", ".tmp")):
                out.append(os.path.relpath(os.path.join(top, n), d))
    return out


def _files_all(d: str) -> list[str]:
    """Every file in *d*, sub-folders too, half-made ones included."""
    return [os.path.relpath(os.path.join(t, n), d) for t, _, ns in os.walk(d) for n in ns]


def _prune(d: str) -> None:
    """Remove the empty folders under *d* (and *d* itself, if empty)."""
    for top, _, _ in sorted(os.walk(d), key=lambda x: -len(x[0])):
        try:
            os.rmdir(top)
        except OSError:
            pass


def _lead(movies: str, target: str) -> None:
    """Make movies/.web a link to *target* (relative when it is in movies/,
    so the movies folder can move)."""
    link = os.path.join(movies, WEB_DIR)
    to = os.path.relpath(target, movies) if target.startswith(movies + os.sep) else target
    tmp = link + ".new"
    _rm(tmp)
    os.symlink(to, tmp)
    os.replace(tmp, link)                       # a link is swapped in one step


def visible_place(movies: str) -> str | None:
    """Copies kept by older versions in a hidden folder (movies/.web
    itself, or .pytv-copies) go to a visible one, pytv-copies, in the same
    place: one rename, nothing copied.  Returns the folder, or None if
    there is nothing to do."""
    link = os.path.join(movies, WEB_DIR)
    if os.path.isdir(link) and not os.path.islink(link):
        old, new = link, os.path.join(movies, COPIES)
    elif os.path.islink(link) and os.path.isdir(link) \
            and os.path.basename(os.path.realpath(link)) == ".pytv-copies":
        old = os.path.realpath(link)
        new = os.path.join(os.path.dirname(old), COPIES)
    else:
        return None
    if os.path.lexists(new):
        print(f"(left the copies in {old}: {new} is there already)")
        return None
    os.rename(old, new)
    _lead(movies, new)
    _touch_changed(movies)
    print(f"the copies' folder is now {new} (it was {old}, hidden); movies/{WEB_DIR} leads there")
    return new


def place_copies(movies: str, target: str | None, min_free: int) -> str:
    """Put the copies' folder at *target* (None: movies/pytv-copies) and
    make movies/.web lead there (a link), moving the copies already made.
    The players and everything else keep reading movies/.web.  Safe to
    stop and run again: the old copies stay in use until all are moved."""
    link = os.path.join(movies, WEB_DIR)
    if target is None or os.path.abspath(target) == link:
        target = os.path.join(movies, COPIES)
    target = os.path.abspath(target)
    old = os.path.realpath(link) if os.path.isdir(link) else None
    if old is None:                             # no copies yet
        os.makedirs(target, exist_ok=True)
        _lead(movies, target)
        return os.path.realpath(link)
    if os.path.realpath(target) == old:
        return old                              # already there
    if target.startswith(old + os.sep) or old.startswith(os.path.realpath(target) + os.sep):
        sys.exit("the copies can't go inside their own folder")
    if os.path.lexists(target) and not os.path.isdir(target):
        sys.exit(f"{target} is not a folder")
    names = _files(old)
    if not os.path.lexists(target) and _dev(old) == _dev(os.path.dirname(target)):
        os.rename(old, target)                  # same disk: one rename does it all
        _lead(movies, target)
        _touch_changed(movies)
        print(f"copies moved to {target}; movies/{WEB_DIR} leads there")
        return os.path.realpath(link)
    os.makedirs(target, exist_ok=True)
    left = [n for n in names if not (os.path.isfile(os.path.join(target, n)) and
            os.path.getsize(os.path.join(target, n)) == os.path.getsize(os.path.join(old, n)))]
    need = sum(os.path.getsize(os.path.join(old, n)) for n in left)
    if need and _dev(old) != _dev(target) and free_bytes(target) < need + min_free:
        sys.exit(f"not enough room in {target}: the copies need {_gb(need)}, "
                 f"{_gb(free_bytes(target))} free (and {_gb(min_free)} is kept free, --min-free)")
    if left:
        print(f"moving {len(left)} file(s), {_gb(need)}, from {old} to {target} …")
    for k, n in enumerate(left, 1):
        src, dst = os.path.join(old, n), os.path.join(target, n)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst + ".part")
        if os.path.getsize(dst + ".part") != os.path.getsize(src):
            sys.exit(f"copying {n} went wrong – nothing switched; run again")
        os.replace(dst + ".part", dst)
        if k % 50 == 0:
            print(f"  {k}/{len(left)}")
    # switch: movies/.web now leads to the new place
    if not os.path.islink(link):                # an old folder in movies/: emptied below
        os.rename(link, link + MOVING)
        old = link + MOVING
    _lead(movies, target)
    _touch_changed(movies)
    for n in names:                             # the moved files' old copies
        _rm(os.path.join(old, n))
    for top, _, fs in os.walk(old):
        for n in fs:
            if n.endswith((".part.mp4", ".part", ".tmp")):
                _rm(os.path.join(top, n))
    _prune(old)
    if os.path.isdir(old):
        print(f"  (left {old}: it has other files in it)")
    print(f"copies are now in {target}; movies/{WEB_DIR} leads there")
    return os.path.realpath(link)


# ── names: copies named after their originals ──────────────────────────────
def rename_copies(movies: str, out_dir: str, index: dict) -> int:
    """Give every copy (and kept captions) its name after its original –
    copies made by older versions were named by a number, e.g.
    2930500511672991-720.mp4, and copies moved to another folder keep
    names that fit where they were.  Nothing is made again.  The new name
    is a second name of the same file (a hard link) until the index says
    so; only then does the old name go – so a stop half-way loses nothing.
    Returns how many files were renamed."""
    old_names, n = [], 0
    for real, ent in index.items():
        if not isinstance(ent, dict):
            continue
        items = [(r, e) for r, e in (ent.get("rungs") or {}).items() if isinstance(e, dict)]
        for rung, e in items + ([("cc", ent)] if ent.get("srt") else []):
            key = "srt" if rung == "cc" else "file"
            want = copy_rel(real, out_dir, rung)
            have = in_copies(out_dir, e.get(key))
            if e.get(key) == want or not have or not os.path.isfile(have):
                continue
            dst = os.path.join(out_dir, want)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst) and not os.path.samefile(have, dst):
                _rm(dst)                        # something stale in its way
            try:
                if not os.path.exists(dst):
                    os.link(have, dst)
                old_names.append(e[key])
            except OSError:                     # a disk without hard links: rename
                os.rename(have, dst)
                e[key] = want
                save_index(movies, index)
                n += 1
                continue
            e[key] = want
            n += 1
    if old_names:
        save_index(movies, index)
        now = {e.get("file") for v in index.values() if isinstance(v, dict)
               for e in (v.get("rungs") or {}).values() if isinstance(e, dict)}
        now |= {v.get("srt") for v in index.values() if isinstance(v, dict)}
        for name in old_names:
            if name not in now:
                _drop(out_dir, name)
    if n:
        _touch_changed(movies)
    return n


def best_picture(movies: str) -> str:
    """The setup page's "best picture" (movies/pytv.json max_quality):
    "source" or a copy's height."""
    from channel_manager import GLOBAL_SETTINGS, normalize_max_quality
    try:
        with open(os.path.join(movies, GLOBAL_SETTINGS), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    return normalize_max_quality(st.get("max_quality") if isinstance(st, dict) else None)


def auto_rungs(movies: str) -> list[str]:
    """The sizes --auto makes: from the best picture down to the smallest
    (the originals: all of them; below every size: the smallest)."""
    best = best_picture(movies)
    sizes = sorted(RUNGS, key=int, reverse=True)
    if best == "source":
        return sizes
    return [r for r in sizes if int(r) <= int(best)] or sizes[-1:]


def take_lock(movies: str, quiet: bool = False):
    """One run at a time (two would overwrite each other's index).
    *quiet*: None instead of an exit when another run has it."""
    import fcntl
    f = open(os.path.join(movies, WEB_DIR + ".lock"), "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        if quiet:
            f.close()
            return None
        f.seek(0)
        pid = f.read().strip()
        sys.exit(f"web_copies.py is already running here{f' (pid {pid})' if pid else ''}"
                 f" – wait for it, or stop it with Ctrl-C")
    f.seek(0)
    f.truncate()
    f.write(f"{os.getpid()}\n")
    f.flush()
    return f


def estimate_bytes(src: dict, rungs: list[str]) -> int:
    """At most how big the copies of a video get (each size's ceiling,
    plus audio)."""
    dur = _f(src["format"].get("duration")) or _f(_video(src).get("duration")) or 3600.0
    a = _audio(src)
    akbps = (_f(a.get("bit_rate")) / 1000 or 320) if a else 0
    return int(dur * sum(RUNGS[r][1] + min(akbps, LOW_AUDIO.get(r, akbps)) for r in rungs) * 1000 / 8)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--movies", default=config.MOVIES_PATH)
    ap.add_argument("--rungs", default=None,
                    help="sizes to make, from " + ", ".join(RUNGS) + " (default: all)")
    ap.add_argument("--auto", action="store_true",
                    help="the sizes the setup page's best picture allows, from it down to "
                         "the smallest; quietly done if a run is already going (what runs "
                         "after a Save)")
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
    ap.add_argument("--deletable", action="store_true",
                    help="list the originals whose copies (of --rungs) can stand in for "
                         "them – one path per line; deletes nothing")
    ap.add_argument("--copies-dir", metavar="DIR",
                    help="keep the copies in DIR (movies/.web then leads there); copies "
                         "already made are moved.  Asked on the first run otherwise")
    ap.add_argument("--min-free", type=float, default=5, metavar="GB",
                    help="space to leave free on the copies' disk (default 5): no video is "
                         "started without room for its copies and this much, and "
                         "encoding stops if the disk gets within half of it")
    a = ap.parse_args()
    if not 14 <= a.crf <= 30:
        sys.exit("--crf: choose 14–30 (18 ≈ the original, 23 x264's usual)")
    sys.stdout.reconfigure(line_buffering=True)   # each line shows up at once, also in a log
    movies = a.movies if os.path.isabs(a.movies) else os.path.join(ROOT, a.movies)
    movies = os.path.realpath(movies)
    if a.auto and a.rungs:
        sys.exit("--auto chooses the sizes itself (setup page: best picture) – leave out --rungs")
    rungs = (auto_rungs(movies) if a.auto else
             [r.strip() for r in (a.rungs or ",".join(RUNGS)).split(",") if r.strip()])
    if a.auto:
        print(f"auto: best picture {best_picture(movies)} → {', '.join(r + 'p' for r in rungs)}")
    bad = [r for r in rungs if r not in RUNGS]
    if bad:
        sys.exit(f"unknown size(s): {', '.join(bad)} – choose from {', '.join(RUNGS)}")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        sys.exit("ffmpeg is needed:  sudo apt install ffmpeg")

    min_free = int(max(0.0, a.min_free) * 1e9)
    vids = played_videos(movies)
    link = os.path.join(movies, WEB_DIR)
    if a.list:
        out_dir = os.path.realpath(link)
        print(f"copies in {out_dir}" + (f"  ({_gb(free_bytes(out_dir))} free)"
                                        if os.path.isdir(out_dir) else "  (none yet)"))
    else:
        held = take_lock(movies, quiet=a.auto)  # noqa: F841 – held until exit
        if held is None:                        # --auto: one is running, it carries on
            print("auto: a run is already going – it picks up what was added")
            return 0
        if a.copies_dir:
            out_dir = place_copies(movies, os.path.expanduser(a.copies_dir), min_free)
        elif os.path.islink(link) and not os.path.isdir(link):
            sys.exit(f"movies/{WEB_DIR} leads to {os.readlink(link)}, which isn't there "
                     f"(disk not mounted?) – nothing done")
        elif os.path.isdir(link):
            visible_place(movies)               # out of a hidden folder, if it is in one
            out_dir = os.path.realpath(link)
        else:
            out_dir = place_copies(movies, ask_place(movies, vids), min_free)
        os.makedirs(out_dir, exist_ok=True)
        print(f"copies in {out_dir}  ({_gb(free_bytes(out_dir))} free)",
              file=sys.stderr if a.deletable else sys.stdout)
    index = load_index(movies)
    if not a.list:
        vids = [v for v in vids if not v.startswith(out_dir + os.sep)]   # not copies of copies
        moved = rename_copies(movies, out_dir, index)
        if moved:
            print(f"{moved} copies renamed after their originals (nothing made again)",
                  file=sys.stderr if a.deletable else sys.stdout)

    # entries for changed originals are dropped
    for real in list(index):
        try:
            if index[real].get("src") != source_key(real):
                for e in index[real].get("rungs", {}).values():
                    _drop(out_dir, e.get("file"))
                if index[real].get("srt"):
                    _drop(out_dir, index[real]["srt"])
                del index[real]
        except OSError:
            pass

    todo, have, redo, deleted = [], 0, 0, 0
    for real in vids:
        ent = index.get(real) or {}
        if not os.path.isfile(real):    # original deleted: its copies are all there is
            deleted += 1
            continue
        made = {r: e for r, e in ent.get("rungs", {}).items()
                if os.path.isfile(os.path.join(out_dir, e["file"]))}
        for r in rungs:
            if r in made and same_settings(made[r], r, a.crf):
                have += 1
            elif r in made:
                redo += 1               # the old copy plays until the new one is ready
                todo.append((real, r))
            else:                       # also the ones once left out as "light already"
                todo.append((real, r))
    print(f"{len(vids)} videos in channels; {have} copies ready at crf {a.crf}, "
          f"{len(todo)} to check/make ({', '.join(rungs)})"
          + (f", {redo} of them made again (other quality or limit)" if redo else "")
          + (f"; {deleted} original(s) deleted – they play from their copies" if deleted else ""),
          file=sys.stderr if a.deletable else sys.stdout)     # stdout: only the list

    if a.clean:
        keep = set(vids)
        gone = [r for r in index if r not in keep]
        for real in gone:
            for e in index[real].get("rungs", {}).values():
                _drop(out_dir, e.get("file"))
            if index[real].get("srt"):
                _drop(out_dir, index[real]["srt"])
            del index[real]
        known = {e["file"] for v in index.values() for e in v.get("rungs", {}).values()}
        known |= {v["srt"] for v in index.values() if v.get("srt")}
        for name in _files(out_dir):
            if name.endswith((".mp4", ".srt")) and name not in known:
                _drop(out_dir, name)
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
                have_s = "no copies yet (plays the original)"
            elif not os.path.isfile(real):
                have_s += "  (original deleted)"
            print(f"  {have_s:60}  {real}")
        return 0
    # the originals' size and rate, for the browser's choice; their exact
    # length and captions, for when they are deleted
    for real in vids:
        if not os.path.isfile(real):
            continue
        ent = index.get(real)
        try:
            if ent is None or "orig" not in ent:
                info = orig_info(probe(real), real)
                ent = index.setdefault(real, {"src": source_key(real), "rungs": {}})
                ent["orig"] = info
            keep_facts(real, ent, out_dir)
        except Exception:                      # noqa: BLE001 – reported later
            continue
    save_index(movies, index)
    if a.deletable:
        ready, why, size = [], {}, 0
        for real in vids:
            if not os.path.isfile(real):
                continue
            no = deletable(real, index.get(real, {}), rungs, a.crf, out_dir)
            if no:
                why[no] = why.get(no, 0) + 1
            else:
                ready.append(real)
                size += os.path.getsize(real)
        for real in ready:
            print(real)
        print(f"{len(ready)} original(s) can be deleted ({size / 1e9:.1f} GB): their "
              f"{', '.join(r + 'p' for r in rungs)} copies, length and captions are kept"
              + "".join(f"\n  not yet, {n}: {w}" for w, n in why.items()),
              file=sys.stderr)
        return 0
    # copies from before the fragmented layout: rewritten (seconds each);
    # those about to be made again anyway are left to that
    again = set(todo)
    head = [(real, rung, os.path.join(out_dir, e["file"]))
            for real in vids
            for rung, e in sorted((index.get(real) or {}).get("rungs", {}).items())
            if isinstance(e, dict) and e.get("file") and e.get("fmt") == FMT_HEAD_ONLY
            and os.path.isfile(os.path.join(out_dir, e["file"]))]
    if head:
        n_ok = 0
        for real, rung, fp in head:
            try:
                ok = set_colr(fp)
            except OSError:
                ok = False
            if ok:
                index[real]["rungs"][rung]["fmt"] = FMT
                n_ok += 1
        save_index(movies, index)
        print(f"{n_ok} copies' colour tag set in their header (2 bytes each, Safari)"
              + (f"; {len(head) - n_ok} without a colour box, left as they are" if n_ok < len(head) else ""))
        if n_ok:
            _touch_changed(movies)
    conv = [(real, rung, os.path.join(out_dir, e["file"]))
            for real in vids
            for rung, e in sorted((index.get(real) or {}).get("rungs", {}).items())
            if isinstance(e, dict) and e.get("file") and e.get("fmt") != FMT
            and (real, rung) not in again and os.path.isfile(os.path.join(out_dir, e["file"]))]
    if conv:
        print(f"{len(conv)} copies to rewrite – quick to start, the colours as the local player's in "
              "Apple's browsers too (no re-encode) …")
        done_n, bad = 0, 0
        try:
            for k, (real, rung, fp) in enumerate(conv, 1):
                if min_free and free_bytes(out_dir) < os.path.getsize(fp) + min_free:
                    print(f"  stopped: the copies' disk is nearly full ({_gb(free_bytes(out_dir))} free)")
                    break
                try:
                    remux_frag(fp)
                except Exception as e:         # noqa: BLE001 – it keeps playing as it was
                    bad += 1
                    print(f"  {rung}p {os.path.basename(real)}: not rewritten, it plays as it "
                          f"was – {str(e).splitlines()[0][:160]}")
                    continue
                index[real]["rungs"][rung]["fmt"] = FMT
                done_n += 1
                if done_n % 50 == 0:
                    save_index(movies, index)
                    print(f"  [{k}/{len(conv)}] rewritten")
        except KeyboardInterrupt:
            save_index(movies, index)
            if done_n:
                _touch_changed(movies)
            print(f"\nstopped – {done_n} rewritten so far; run again to carry on")
            return 130
        save_index(movies, index)
        print(f"rewritten: {done_n}" + (f", {bad} could not be (they play as they were)" if bad else ""))
        if done_n:
            _touch_changed(movies)
    if a.clean and not todo:
        return 0
    if not todo:
        return 0
    if min_free and free_bytes(out_dir) < min_free:
        print(f"only {_gb(free_bytes(out_dir))} free on the copies' disk ({out_dir}); "
              f"{_gb(min_free)} is kept free (--min-free) – nothing made.  Free some "
              f"space, or move the copies to a bigger disk with --copies-dir DIR")
        return 3

    lock = threading.Lock()
    failed = made = 0
    room = threading.Lock()
    pending: dict[str, int] = {}              # video → room its copies may still take
    full = threading.Event()                  # no room for another video: start no more
    skipped = 0

    per_video: dict[str, list[str]] = {}      # one ffmpeg per video, all its sizes
    for real, rung in todo:
        per_video.setdefault(real, []).append(rung)

    def parts() -> int:
        return sum(os.path.getsize(t) for t in list(PARTS) if os.path.isfile(t))

    def base_for(real, sizes):
        """The smallest fresh copy of *real* bigger than every size to make
        (its 480p copy, for 360p and 180p) – or None: from the original."""
        with lock:
            ent = index.get(real) or {}
            if ent.get("src") != source_key(real):
                return None
            have = [(int(r), os.path.join(out_dir, e["file"])) for r, e in ent.get("rungs", {}).items()
                    if r.isdigit() and r not in sizes and int(r) > max(int(x) for x in sizes)
                    and e.get("file")]
        have = [h for h in sorted(have) if os.path.isfile(h[1])]
        return have[0] if have else None

    def one(real):
        if STOP.is_set():
            raise RuntimeError("stopped")
        if full.is_set():
            return None
        src = probe(real)
        sizes = per_video[real]
        base = base_for(real, sizes)
        remake = []                   # a bigger copy found broken: made again too
        if base:
            try:
                check(src, probe(base[1]))
            except Exception:         # noqa: BLE001 – not a copy to start from
                print(f"  its {base[0]}p copy of {os.path.basename(real)} is damaged"
                      " – making it again from the original")
                remake, base = [str(base[0])], None
        need = estimate_bytes(src, sizes)
        with room:                    # room for this video's copies, and the reserve?
            others = max(0, sum(pending.values()) - parts())
            if min_free and free_bytes(out_dir) - others < need + min_free:
                full.set()
                return None
            pending[real] = need
        print(f"  making {', '.join(r + 'p' for r in sizes + remake)} of "
              f"{os.path.basename(real)}" + (f" from its {base[0]}p copy" if base else "") + " …")
        try:
            try:
                res = make_copies(real, sizes + remake, out_dir, src, a.crf, a.preset,
                                  base and base[1])
            except Exception as e:     # noqa: BLE001 – ffmpeg gave up on it
                if not base or STOP.is_set() or DISK_LOW.is_set():
                    raise
                # the copy would not decode: it is made again with the rest
                print(f"  could not read its {base[0]}p copy of {os.path.basename(real)}"
                      f" ({str(e).splitlines()[0][:160]}) – from the original instead,"
                      f" and its {base[0]}p copy made again")
                res = {r: e for r in sizes}
                remake = [str(base[0])]
            bad = [r for r, got in res.items() if isinstance(got, Exception)]
            if base and bad and not STOP.is_set() and not DISK_LOW.is_set():
                # what didn't come out right from the copy: from the original after all
                res.update(make_copies(real, bad + remake, out_dir, src, a.crf, a.preset))
            return res
        finally:
            with room:
                pending.pop(real, None)

    def watch():                      # the disk nearly full while encoding: stop
        while not (STOP.is_set() or done.wait(5)):
            if free_bytes(out_dir) < min_free / 2:
                DISK_LOW.set()
                full.set()
                for p in list(RUNNING):
                    p.terminate()
                return

    done = threading.Event()
    if min_free:
        threading.Thread(target=watch, daemon=True).start()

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
            if res is None:                 # not started: no room
                skipped += 1
                continue
            with lock:
                ent = index.setdefault(real, {"src": source_key(real), "rungs": {}})
                for rung, got in res.items():
                    extra = rung not in per_video[real]     # a broken copy made again
                    n += not extra
                    tag = "  again:" if extra else f"[{n}/{len(todo)}]"
                    if isinstance(got, Exception):
                        failed += 1
                        print(f"{tag} {rung}p {name}: NOT made – {got}")
                    else:
                        ent["rungs"][rung] = got
                        made += 1
                        if rung in ent.get("skip", []):     # left out by older versions
                            ent["skip"].remove(rung)
                        note = "" if got["audio"] == "copied" else "  (audio re-encoded)"
                        print(f"{tag} {rung}p {name}: {got['kbps']} kb/s{note}")
                save_index(movies, index)
    except KeyboardInterrupt:            # one Ctrl-C stops everything
        STOP.set()
        ex.shutdown(wait=False, cancel_futures=True)
        for p in list(RUNNING):
            p.terminate()
        ex.shutdown(wait=True)
        for name in _files_all(out_dir):
            if name.endswith(".part.mp4"):
                _drop(out_dir, name)
        with lock:
            save_index(movies, index)
        _touch_changed(movies)
        print("\nstopped – the copies made so far are kept; run again to carry on")
        return 130
    done.set()
    ex.shutdown()
    # the players told only when there is something new: a run that made
    # nothing (all failed, no room) must not set off the next --auto run
    # (pytv-copies.path watches the same stamp), or it would go round
    if made:
        _touch_changed(movies)
    if full.is_set():
        print(f"\nSTOPPED: the copies' disk is getting full ({_gb(free_bytes(out_dir))} free "
              f"in {out_dir}; {_gb(min_free)} is kept free, --min-free).  "
              f"{skipped} video(s) not started.  The copies made so far are kept and "
              f"used.  Free some space, or move the copies to a bigger disk with "
              f"--copies-dir DIR, then run again to carry on.")
        return 3
    print("done" + (f" – {failed} failed" if failed else "") +
          ".  The browser player uses the copies within a few seconds.")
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
    try:
        sys.exit(main())
    except BrokenPipeError:               # output cut short (e.g. | head): not an error
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
