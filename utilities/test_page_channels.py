#!/usr/bin/env python3
"""
test_page_channels.py – web page channels (movies/pytv.json "pages"):
which are kept, their numbers next to the channels and guides, the local
player leaving them out, the browser's schedule carrying them, and the
setup page's Save keeping them.  (utilities/test_page_channel_browser.py
plays one in headless Chromium.)

    python3 utilities/test_page_channels.py

Exit code 0 = all pass.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from channel_manager import ChannelManager, normalize_pages  # noqa: E402

fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def main() -> int:
    print("which pages are kept")
    got = normalize_pages([
        {"number": 7, "name": "VI", "url": "https://gencarelle.fun/"},
        {"number": "8", "url": "http://example.org/x?y=1"},
        {"number": 9, "url": "javascript:alert(1)"},
        {"number": 10, "url": "file:///etc/passwd"},
        {"number": 11, "url": "https://"},
        {"number": 0, "url": "https://a.example/"},
        {"number": 1000, "url": "https://a.example/"},
        {"number": 7, "url": "https://again.example/"},
        {"number": "x", "url": "https://a.example/"},
        "not a page", None,
    ])
    check("http(s) with a host, numbers 1–999, each number once",
          [p["number"] for p in got] == [7, 8], json.dumps(got))
    check("no name → the host", got[1]["name"] == "example.org")
    check("20 at most", len(normalize_pages([{"number": i, "url": "https://a.example/"} for i in range(1, 40)])) == 20)
    check("not a list → none", normalize_pages({"number": 1}) == [] and normalize_pages(None) == [])
    bare = normalize_pages([{"number": 1, "url": "gencarelle.fun"}, {"number": 2, "url": " gencarelle.fun/ascii "},
                            {"number": 3, "url": "localhost:8080/x"}, {"number": 4, "url": "http://plain.example/"},
                            {"number": 5, "url": "mailto:a@b.c"}])
    check("a bare domain gets https://", [p["url"] for p in bare] == [
        "https://gencarelle.fun", "https://gencarelle.fun/ascii", "https://localhost:8080/x", "http://plain.example/"],
        str([p["url"] for p in bare]))
    hid = normalize_pages([{"number": 1, "name": "Video Interleaving", "url": "a.example", "hidden": True},
                           {"number": 2, "url": "b.example", "hidden": True, "link": "vi"},
                           {"number": 3, "url": "c.example", "hidden": True, "link": "VI"},
                           {"number": 4, "url": "d.example", "hidden": True, "link": "bad name!"},
                           {"number": 5, "url": "e.example", "hidden": False, "link": "x"}])
    check("hidden pages: a link name (from the name, kept, made unique, fixed)",
          [p.get("link") for p in hid] == ["Video-Interleaving", "vi", "VI-2", "d-example", None]
          and [bool(p.get("hidden")) for p in hid] == [True, True, True, True, False], str(hid))

    t = tempfile.mkdtemp()
    try:
        movies = os.path.join(t, "movies")
        os.makedirs(os.path.join(movies, "chan_01"))
        for n in os.listdir(os.path.join(ROOT, "test_movies", "chan_03")):
            if n.endswith(".mp4"):
                os.symlink(os.path.join(ROOT, "test_movies", "chan_03", n), os.path.join(movies, "chan_01", n))
        with open(os.path.join(movies, "pytv.json"), "w") as f:
            json.dump({"guide": {"on": True, "number": 5},
                       "pages": [{"number": 7, "name": "VI", "url": "https://gencarelle.fun/"},
                                 {"number": 1, "url": "https://clash-channel.example/"},
                                 {"number": 5, "url": "https://clash-guide.example/"}]}, f)
        with contextlib.redirect_stdout(io.StringIO()):
            cm = ChannelManager(movies)

        print("numbers")
        check("a page at a channel's or the guide's number is left out", list(cm.page_numbers()) == [7],
              str(cm.page_numbers()))
        check("the local player's lineup has no pages", 7 not in cm.all_numbers() and cm.all_numbers() == [1, 5],
              str(cm.all_numbers()))

        print("the browser's schedule")
        import web_player
        with contextlib.redirect_stdout(io.StringIO()):
            s = web_player.schedule_json(cm)
        p = s["channels"].get("7") or {}
        check("channel 7: the page, live", p.get("page") == {"url": "https://gencarelle.fun/", "name": "VI"}
              and p.get("live") is True and p.get("name") == "VI", json.dumps(p)[:200])
        check("… shaped as a channel (no videos, one long stretch)",
              p.get("files") == [None] and p.get("total_us", 0) > 0 and p.get("badge") is not None)
        check("… no timeline id (not on the schedule)", "tl" not in p)
        check("the clashing pages aren't sent", s["channels"]["1"].get("page") is None
              and s["channels"]["5"].get("guide") is True)

        print("hidden web pages")
        with open(os.path.join(movies, "pytv.json"), "w") as f:
            json.dump({"pages": [{"number": 7, "name": "VI", "url": "gencarelle.fun"},
                                 {"number": 8, "name": "Secret page", "url": "gencarelle.fun/ascii", "hidden": True,
                                  "link": "ascii"},
                                 {"number": 1, "url": "x.example", "hidden": True, "link": "onchannel"}]}, f)
        with contextlib.redirect_stdout(io.StringIO()):
            cm = ChannelManager(movies)
        get = lambda h: json.loads(web_player.schedule_bytes(cm, h, False)[0])["channels"]
        none = get("")
        check("not opened: only the public page", "7" in none and "8" not in none
              and not any(c.get("page", {}).get("url", "").endswith("ascii") for c in none.values()), str(list(none)))
        check("… https:// filled in", none["7"]["page"]["url"] == "https://gencarelle.fun")
        got = get("ASCII,onchannel")
        p8 = got.get("8") or {}
        check("opened by its link: at its number, hidden, a page", p8.get("hidden") is True and p8.get("label") == "ascii"
              and p8.get("number") == 8 and p8.get("page", {}).get("url") == "https://gencarelle.fun/ascii", json.dumps(p8)[:200])
        check("… one whose number a channel has: by its link only (-1)", got.get("-1", {}).get("label") == "onchannel"
              and got["-1"].get("page"))
        check("the local player: no pages", cm.all_numbers() == [1])
        v1 = web_player.site_version(cm)
        with open(os.path.join(movies, "pytv.json"), "w") as f:
            json.dump({"pages": [{"number": 8, "url": "gencarelle.fun/ascii", "hidden": True, "link": "other"}]}, f)
        with contextlib.redirect_stdout(io.StringIO()):
            cm2 = ChannelManager(movies)
        check("a hidden page changed: a new version (open players notice)", web_player.site_version(cm2) != v1)

        print("the setup page's Save")
        import configure
        lib = configure.Library(movies, [])
        configure._write_site(lib, {"pages": [{"number": 12, "name": " Feed ", "url": " https://gencarelle.fun/ "},
                                              {"number": 13, "url": "ftp://nope.example/"}]})
        st = json.load(open(os.path.join(movies, "pytv.json")))
        check("pages saved, cleaned", st.get("pages") == [{"number": 12, "name": "Feed", "url": "https://gencarelle.fun/"}],
              json.dumps(st.get("pages")))
        configure._write_site(lib, {"captions_default": False})
        st = json.load(open(os.path.join(movies, "pytv.json")))
        check("a Save of other settings keeps them", st.get("pages") and st["pages"][0]["number"] == 12)
        check("the setup page reads them", configure._site(lib).get("pages") == st["pages"])
    finally:
        shutil.rmtree(t)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
