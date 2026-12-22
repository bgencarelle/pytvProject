#!/usr/bin/env python3
"""
copy_tags.py – the colour tags each web copy actually carries, read from the
files (not the index): the transfer tag in the H.264 stream and in the MP4
header's colour box.  Right: stream iec61966-2-1 (sRGB), header 13.

    .venv/bin/python utilities/copy_tags.py [MOVIES]

Anything else: web_copies.py's next run sets it (no re-encode).
"""
import json, os, subprocess, collections, sys
movies = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "movies")
idx = json.load(open(os.path.join(movies, ".web/index.json"))); out = os.path.realpath(os.path.join(movies, ".web"))
n = collections.Counter()
for e in idx.values():
    for r, x in (e.get("rungs") or {}).items():
        fp = os.path.join(out, x["file"])
        if not os.path.isfile(fp): n["missing"] += 1; continue
        b = open(fp, "rb").read(1 << 18); i = b.find(b"colrnclx")
        head = int.from_bytes(b[i+10:i+12], "big") if i >= 0 else None
        s = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_transfer", "-of", "csv=p=0", fp], capture_output=True, text=True).stdout.strip()
        n[f"{r}p stream {s} header {head}"] += 1
for k, v in sorted(n.items()): print(f"{v:5}  {k}")
