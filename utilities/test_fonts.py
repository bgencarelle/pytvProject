#!/usr/bin/env python3
"""
test_fonts.py – every word on the screen is Century Schoolbook or its bold;
only the channel number has the TV's own font.  Whatever a setting names, it
is one of the two, in both players and the setup page, with or without the
files in movies/fonts; /fonts/ hands out nothing else.

    .venv/bin/python utilities/test_fonts.py      Exit code 0 = all pass.
"""
import json
import os
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import captions  # noqa: E402
import cards  # noqa: E402
import configure  # noqa: E402
import web_player  # noqa: E402
from channel_manager import TITLE_POS, ChannelManager, normalize_badge, normalize_guide, normalize_start, normalize_title  # noqa: E402

REG, BOLD = captions.FONT_KEYS["regular"], captions.FONT_KEYS["bold"]
fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if not ok else ""))
    fails += not ok


def main() -> int:
    for f, want in ((None, None), ("", None), (REG, REG), (BOLD, BOLD), ("Papyrus.ttf", REG), ("Impact-Bold.otf", BOLD), (7, None)):
        got = [n({"font": f})["font"] for n in (normalize_badge, normalize_title, normalize_guide, normalize_start)]
        got.append(cards.normalize_text({"font": f}, TITLE_POS)["font"])
        check(f"a setting with {f!r} → {want}", got == [want] * 5, str(got))
    free = [captions.font_file("/nowhere", k) for k in (None, REG, BOLD)]
    check("no movies/fonts: the free Century Schoolbook (C059), plain and bold",
          [os.path.basename(x or "") for x in free] == ["C059-Roman.otf", "C059-Roman.otf", "C059-Bold.otf"], str(free))
    top = tempfile.mkdtemp(prefix="pytv-fonts-")
    d = os.path.join(top, "fonts")
    os.makedirs(d)
    os.makedirs(os.path.join(top, "chan_01"))
    shutil.copy(free[0], os.path.join(d, REG))
    shutil.copy(free[2], os.path.join(d, BOLD))
    shutil.copy(free[0], os.path.join(d, "Other.ttf"))
    with open(os.path.join(top, "chan_01", "channel.json"), "w") as f:
        json.dump({"captions": {"font": "Other.ttf"}, "title": {"on": True, "font": BOLD}, "badge": {"font": None}}, f)
    with open(os.path.join(top, "chan_01", "playlist.json"), "w") as f:
        json.dump({"files": ["a.mp4"], "durations_us": [1000000], "start_us": [0], "total_us": 1000000}, f)
    m = ChannelManager(top, write=False)
    c = m.channels[1]
    check("a channel: captions plain, title bold, number the TV's own",
          (c.caption_font, c.title_font, c.badge_font) == (os.path.join(d, REG), os.path.join(d, BOLD), None),
          str((c.caption_font, c.title_font, c.badge_font)))
    check("/fonts/ has the two, and no other file of the folder", {REG, BOLD} <= set(m.font_files()) and "Other.ttf" not in m.font_files(),
          str(sorted(m.font_files())))
    check("the start screen and cards name one of them", web_player._start_json(m)["font"].endswith(REG)
          and all(x["font"].split("/")[-1] in (REG, BOLD) for t in web_player.templates_json(m).values() for x in t["texts"]))
    lib = configure.Library(top, [])
    check("the setup page keeps only the two", [configure._font_choice(lib, x) for x in
          (None, {"folder": BOLD}, {"folder": "Other.ttf"}, {"path": "/etc/passwd"})] == [None, BOLD, REG, None])
    page = open(os.path.join(ROOT, "configure.html"), encoding="utf-8").read()
    check("… and offers only them", re.findall(r"\['(\w+\.ttf)', '([^']+)'\]", page) == [(REG, "Century Schoolbook"), (BOLD, "Century Schoolbook Bold")])
    for f in ("web/player.js", "web/player.css"):
        s = open(os.path.join(ROOT, f), encoding="utf-8").read()
        check(f"{f}: no other words' font", not re.search(r"Arial|Helvetica|\"DejaVu Sans\"", s))
    shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
