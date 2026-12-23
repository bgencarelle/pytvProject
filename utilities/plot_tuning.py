#!/usr/bin/env python3
"""
plot_tuning.py – what tuning_model.py does over one change-over, drawn:
several changes on top of each other, so each one's own small variations
show.  Sound (the old station, the hiss, the new one), the picture (snow,
brightness), the receiver's loops (roll, tear, colour).

    python3 utilities/plot_tuning.py [--standard pal] [--sec 1.2] [--fade 0.5]
                                     [-n 6] [--out tuning.png]
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PIL import Image, ImageDraw, ImageFont          # noqa: E402

import tuning_model as tm                              # noqa: E402

W, PH, LM, TM = 1400, 230, 70, 40
PANELS = [
    ("sound", [("old_vol", (90, 160, 255), "old station"), ("hiss", (170, 170, 170), "hiss"),
               ("new_vol", (255, 150, 60), "new station")], (0, 1.1)),
    ("picture", [("snow", (170, 170, 170), "snow"), ("bright", (255, 210, 80), "brightness (AGC)"),
                 ("picture", (255, 150, 60), "picture")], (0, 1.6)),
    ("receiver", [("roll", (120, 220, 140), "roll (of the height)"), ("tear", (230, 90, 90), "tear"),
                  ("chroma", (200, 120, 255), "colour")], (-0.5, 1.1)),
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--standard", default="pal")
    ap.add_argument("--sec", type=float, default=1.2)
    ap.add_argument("--fade", type=float, default=0.5)
    ap.add_argument("-n", type=int, default=6)
    ap.add_argument("--out", default="tuning.png")
    a = ap.parse_args()
    span = a.sec + 0.6
    H = TM + len(PANELS) * (PH + 40) + 60
    im = Image.new("RGB", (W, H), (18, 18, 22))
    d = ImageDraw.Draw(im)
    try:
        f = ImageFont.truetype("DejaVuSans.ttf", 15)
    except OSError:
        f = ImageFont.load_default()
    runs = [tm.TuneIn(a.standard, a.sec, a.fade) for _ in range(a.n)]
    lines = [r.timeline(0.004, 0.6) for r in runs]
    x = lambda t: LM + (W - LM - 30) * t / span
    d.text((LM, 10), f"{a.n} channel changes, {a.standard or 'no standard'}: look {a.sec} s, fades {a.fade} s"
                     f" – the key at 0", fill=(230, 230, 230), font=f)
    for pi, (name, keys, (lo, hi)) in enumerate(PANELS):
        top = TM + pi * (PH + 40) + 20
        y = lambda v: top + PH - (PH * (v - lo) / (hi - lo))
        d.rectangle([LM, top, W - 30, top + PH], outline=(70, 70, 80))
        for t in [i * 0.1 for i in range(int(span * 10) + 1)]:
            d.line([x(t), top, x(t), top + PH], fill=(40, 40, 48) if round(t * 10) % 5 else (60, 60, 72))
            if round(t * 10) % 2 == 0:
                d.text((x(t) - 10, top + PH + 4), f"{t:.1f}", fill=(150, 150, 150), font=f)
        for v in (0, 1):
            if lo <= v <= hi:
                d.line([LM, y(v), W - 30, y(v)], fill=(80, 80, 95))
                d.text((LM - 24, y(v) - 8), str(v), fill=(150, 150, 150), font=f)
        d.line([x(a.sec), top, x(a.sec), top + PH], fill=(120, 60, 60))
        d.text((8, top + 4), name, fill=(230, 230, 230), font=f)
        lx = LM + 10
        for key, col, label in keys:
            for tl in lines:
                pts = [(x(t), y(max(lo, min(hi, s[key])))) for t, s in tl]
                d.line(pts, fill=col, width=1)
            d.text((lx, top + 6), "■ " + label, fill=col, font=f)
            lx += 10 + d.textlength("■ " + label, font=f) + 16
    rows = [r.summary() for r in runs]
    txt = "  ·  ".join(f"heard {s['heard']:.2f} seen {s['seen']:.2f} (lead {s['lead']*1000:.0f} ms)"
                       for s in rows[:4])
    d.text((LM, H - 40), "new station clear: " + txt, fill=(200, 200, 200), font=f)
    im.save(a.out)
    print(a.out)
    for s in rows:
        print("  ".join(f"{k} {v:.3f}" for k, v in s.items() if isinstance(v, float)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
