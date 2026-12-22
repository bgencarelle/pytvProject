#!/usr/bin/env python3
"""
test_copy_color.py – the web copies' colour tag (web_copies.SRGB_BSF): a
new copy's picture is tagged sRGB (transfer 13), its matrix and range
BT.709 / TV as the original's; an older copy (fmt "frag", tagged BT.709)
is rewritten – the same packets (nothing re-encoded), the same length,
the tag now sRGB, its index entry the new fmt – and a run after that has
nothing to rewrite.  In a throw-away movies folder.  Exit 0 = pass.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
fails = 0


def check(name, ok, detail=""):
    global fails
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}" + (f"  [{detail[-600:]}]" if detail and not ok else ""))
    fails += 0 if ok else 1


def tags(fp):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=color_range,color_space,color_transfer,color_primaries,nb_frames:format=duration",
                        "-of", "json", fp], capture_output=True, text=True)
    j = json.loads(r.stdout)
    return {**j["streams"][0], "duration": j["format"]["duration"]}


def colr(fp):
    b = open(fp, "rb").read(1 << 18)
    i = b.find(b"colrnclx")
    return int.from_bytes(b[i + 10:i + 12], "big") if i >= 0 else None


def packets(fp):
    """The video packets' hashes (-c copy: the coded bytes, not the picture)."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", fp, "-map", "0:v", "-c", "copy", "-f", "framemd5", "-"],
                       capture_output=True, text=True)
    return [ln.split(",")[-1].strip() for ln in r.stdout.splitlines() if ln and not ln.startswith("#")]


def main() -> int:
    t = tempfile.mkdtemp(prefix="pytv-copycolor-")
    try:
        movies = os.path.join(t, "movies")
        os.makedirs(os.path.join(movies, "chan_01"))
        src = os.path.join(movies, "chan_01", "a.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x480:rate=25",
                        "-f", "lavfi", "-i", "sine=f=440:sample_rate=48000", "-t", "3",
                        "-vf", "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709,"
                               "format=yuv420p",
                        "-c:v", "libx264", "-color_trc", "bt709", "-colorspace", "bt709", "-color_primaries", "bt709",
                        "-c:a", "aac", src], check=True)
        run = lambda: subprocess.run([PY, os.path.join(ROOT, "utilities", "web_copies.py"), "--movies", movies,  # noqa: E731
                                      "--rungs", "360", "--min-free", "0.1",
                                      "--copies-dir", os.path.join(t, "copies")],
                                     capture_output=True, text=True, input="", cwd=ROOT)
        r = run()
        index = json.load(open(os.path.join(movies, ".web", "index.json")))
        ent = next(iter(index.values()))
        e = ent["rungs"]["360"]
        cp = os.path.join(movies, ".web", e["file"])
        tg = tags(cp) if os.path.isfile(cp) else {}
        print("a new copy")
        check("tagged sRGB (transfer 13); matrix, primaries, range BT.709 / TV as the original",
              r.returncode == 0 and tg.get("color_transfer") == "iec61966-2-1" and tg.get("color_space") == "bt709"
              and tg.get("color_primaries") == "bt709" and tg.get("color_range") == "tv",
              f"{tg} {r.stdout[-300:]} {r.stderr[-300:]}")
        check("… its MP4 header's colour box sRGB too (Safari reads that)", colr(cp) == 13, str(colr(cp)))
        check("… its index entry: the new fmt", e.get("fmt") == "frag-srgb2", str(e))
        print("an older copy (fmt frag, BT.709)")
        old = cp + ".old.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", cp, "-map", "0", "-c", "copy", "-bsf:v",
                        "h264_metadata=transfer_characteristics=1", "-movflags",
                        "+frag_keyframe+delay_moov+default_base_moof+global_sidx", old], check=True)
        os.replace(old, cp)
        e["fmt"] = "frag"
        json.dump(index, open(os.path.join(movies, ".web", "index.json"), "w"))
        before, tb = packets(cp), tags(cp)
        r = run()
        index = json.load(open(os.path.join(movies, ".web", "index.json")))
        e2 = next(iter(index.values()))["rungs"]["360"]
        after, ta = packets(cp), tags(cp)
        check("set up as old: tagged BT.709", tb.get("color_transfer") == "bt709", str(tb))
        check("rewritten: tagged sRGB, the fmt updated", r.returncode == 0 and ta.get("color_transfer") == "iec61966-2-1"
              and e2.get("fmt") == "frag-srgb2" and "copies to rewrite" in r.stdout, f"{ta} {e2} {r.stdout[-400:]}")
        check("… the same packets (nothing re-encoded), the same length and frames",
              before and before == after and ta.get("duration") == tb.get("duration")
              and ta.get("nb_frames") == tb.get("nb_frames"), f"{len(before)} {len(after)} {tb} {ta}")
        check("… its header's colour box sRGB too", colr(cp) == 13, str(colr(cp)))
        print("a copy with only the stream tagged (fmt frag-srgb)")
        e2["fmt"] = "frag-srgb"
        json.dump(index, open(os.path.join(movies, ".web", "index.json"), "w"))
        b = bytearray(open(cp, "rb").read()); i = b.find(b"colrnclx"); b[i + 10:i + 12] = (1).to_bytes(2, "big")
        open(cp, "wb").write(b)
        size = os.path.getsize(cp)
        r = run()
        index = json.load(open(os.path.join(movies, ".web", "index.json")))
        e3 = next(iter(index.values()))["rungs"]["360"]
        check("its header set in place: sRGB, the size the same, not rewritten",
              colr(cp) == 13 and os.path.getsize(cp) == size and e3.get("fmt") == "frag-srgb2"
              and "header" in r.stdout and "copies to rewrite" not in r.stdout, f"{colr(cp)} {e3} {r.stdout[-400:]}")
        r = run()
        check("a run after that: nothing to rewrite, nothing made", r.returncode == 0
              and "copies to rewrite" not in r.stdout, r.stdout[-400:])
    finally:
        shutil.rmtree(t, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
