#!/usr/bin/env python3
"""
test_hidden_channels.py – hidden channels with numbers: which number each
gets (next to the channels, guides and web pages), the local player
leaving them out, the browser's schedule carrying the ones a viewer has
opened at their numbers, and the setup page's Save hiding a channel and
showing it again (its folder moves, links and card kept).
(utilities/test_hidden_channels_browser.py: the unlocking, in Chromium.)

    python3 utilities/test_hidden_channels.py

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
fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


VIDS = sorted(n for n in os.listdir(os.path.join(ROOT, "test_movies", "chan_02")) if n.endswith(".mp4"))


def chan(movies: str, d: str, settings: dict | None = None, video: str | None = None) -> str:
    p = os.path.join(movies, *d.split("/"))
    os.makedirs(p, exist_ok=True)
    v = video or VIDS[0]
    os.symlink(os.path.join(ROOT, "test_movies", "chan_02", v), os.path.join(p, v))
    if settings:
        with open(os.path.join(p, "channel.json"), "w") as f:
            json.dump(settings, f)
    return p


def manager(movies: str):
    from channel_manager import ChannelManager
    from playlist_builder import build_all_playlists
    with contextlib.redirect_stdout(io.StringIO()):
        build_all_playlists(movies)
        return ChannelManager(movies)


def main() -> int:
    t = tempfile.mkdtemp()
    try:
        m = os.path.join(t, "movies")
        chan(m, "chan_01")
        chan(m, "chan_02")
        chan(m, "hidden/secret", {"number": 5, "name": "Secret"})
        chan(m, "hidden/legacy")                                   # from before numbers
        chan(m, "hidden/clashes", {"number": 2})                   # a channel has 2
        chan(m, "hidden/onguide", {"number": 9})                   # the guide has 9
        chan(m, "hidden/aa", {"number": 6})
        chan(m, "hidden/bb", {"number": 6})                        # aa came first
        chan(m, "hidden/follower", {"follow": "~secret", "number": 8})
        with open(os.path.join(m, "pytv.json"), "w") as f:
            json.dump({"guide": {"on": True, "number": 9},
                       "pages": [{"number": 5, "url": "https://page-on-hidden.example/"},
                                 {"number": 12, "url": "https://page.example/"}]}, f)
        cm = manager(m)

        print("numbers")
        hn = cm.hidden_numbers()
        check("a hidden channel's number (channel.json)", hn.get(5) == "secret", str(hn))
        check("a follower keeps its own number", hn.get(8) == "follower")
        check("at a channel's or the guide's number: none", "clashes" not in hn.values() and "onguide" not in hn.values())
        check("two at one number: the first by name", hn.get(6) == "aa" and "bb" not in hn.values())
        check("without one: none (link only, as before)", "legacy" not in hn.values())
        check("a web page at a hidden channel's number is left out", list(cm.page_numbers()) == [12],
              str(cm.page_numbers()))
        check("the local player's lineup: no hidden channels", cm.all_numbers() == [1, 2, 9], str(cm.all_numbers()))

        print("the browser's schedule")
        import web_player
        get = lambda h: json.loads(web_player.schedule_bytes(cm, h, False)[0])["channels"]
        none = get("")
        check("nothing opened: no hidden channel", not any(c.get("hidden") for c in none.values()), str(list(none)))
        two = get("SECRET,legacy,nope,secret")
        check("opened ones at their numbers (case-insensitive, unknown left out, each once)",
              two.get("5", {}).get("label") == "secret" and two.get("-1", {}).get("label") == "legacy"
              and sum(1 for c in two.values() if c.get("hidden")) == 2, str({k: c.get("label") for k, c in two.items()}))
        check("… flagged hidden, with their number", two["5"]["hidden"] is True and two["5"]["number"] == 5
              and two["-1"]["number"] is None)
        check("… their videos under /media/~name", str(two["5"]["files"][0]).startswith("/media/~secret/"))
        three = get("aa,follower,clashes")
        check("several at once; one whose number is taken: link only (-1)",
              three.get("6", {}).get("label") == "aa" and three.get("8", {}).get("label") == "follower"
              and three.get("-1", {}).get("label") == "clashes", str({k: c.get("label") for k, c in three.items()}))
        v1 = web_player.site_version(cm)
        with open(os.path.join(m, "hidden", "secret", "channel.json"), "w") as f:
            json.dump({"number": 7, "name": "Secret"}, f)
        cm2 = manager(m)
        check("a new number: a new version (open players fetch the schedule again)",
              web_player.site_version(cm2) != v1 and get.__call__ and
              json.loads(web_player.schedule_bytes(cm2, "secret", False)[0])["channels"].get("7", {}).get("label") == "secret")

        print("the setup page: hide and show again")
        import configure
        lib = configure.Library(m, [])
        # a channel with a card and a link into the movies folder (relative)
        os.makedirs(os.path.join(m, "library"))
        shutil.copy(os.path.join(ROOT, "test_movies", "chan_02", VIDS[1]), os.path.join(m, "library", VIDS[1]))
        c3 = chan(m, "chan_03")
        os.symlink(os.path.relpath(os.path.join(m, "library", VIDS[1]), c3), os.path.join(c3, VIDS[1]))
        card = os.path.join(t, "card.png")
        from PIL import Image
        Image.new("RGB", (8, 8), "red").save(card)
        os.symlink(card, os.path.join(c3, "card.png"))
        with open(os.path.join(c3, "channel.json"), "w") as f:
            json.dump({"name": "Three", "card": "card.png"}, f)
        manager(m)
        keep = [{"keep": n} for n in sorted(os.listdir(c3)) if n.endswith(".mp4")]
        base = {"channels": {"1": [{"keep": VIDS[0]}], "2": [{"keep": VIDS[0]}]},
                "hidden": {n: [{"keep": VIDS[0]}] for n in ("secret", "legacy", "clashes", "onguide", "aa", "bb")},
                "settings": {"~secret": {"number": 7, "name": "Secret"}, "~aa": {"number": 6}, "~bb": {"number": 6},
                             "~clashes": {"number": 2}, "~onguide": {"number": 9}, "~legacy": {"number": 11}}}
        base["hidden"]["follower"] = []
        base["settings"]["~follower"] = {"follow": "~secret", "number": 8}
        plan = json.loads(json.dumps(base))
        plan["hidden"]["three"] = keep
        plan["settings"]["~three"] = {"number": 3, "name": "Three", "card": {"keep": 1}}
        plan["moves"] = [{"from": "3", "to": "~three"}]
        with contextlib.redirect_stdout(io.StringIO()):
            notes = configure.apply(lib, plan, wait_player=False)
        h3 = os.path.join(m, "hidden", "three")
        st = json.load(open(os.path.join(h3, "channel.json")))
        check("hidden: the folder moved", os.path.isdir(h3) and not os.path.exists(c3), "; ".join(notes))
        check("… its number and name kept", st.get("number") == 3 and st.get("name") == "Three", str(st))
        check("… its links play (the relative one re-pointed)",
              all(os.path.isfile(os.path.join(h3, e["keep"])) for e in keep), str(os.listdir(h3)))
        check("… its card kept", os.path.isfile(os.path.join(h3, "card.png")))
        check("… a hidden channel without a number got one (Save)", json.load(open(os.path.join(
            m, "hidden", "legacy", "channel.json"))).get("number") == 11)
        check("… a follower keeps its number", json.load(open(os.path.join(
            m, "hidden", "follower", "channel.json"))).get("number") == 8)
        cm3 = manager(m)
        check("… out of the local lineup, at 3 for viewers who open it",
              3 not in cm3.all_numbers() and cm3.hidden_numbers().get(3) == "three")

        plan = json.loads(json.dumps(base))
        plan["channels"]["3"] = keep
        plan["settings"]["3"] = {"name": "Three", "card": {"keep": 1}}
        plan["moves"] = [{"from": "~three", "to": "3"}]
        with contextlib.redirect_stdout(io.StringIO()):
            configure.apply(lib, plan, wait_player=False)
        st = json.load(open(os.path.join(c3, "channel.json")))
        check("shown again: back at 3, links and card", os.path.isdir(c3) and not os.path.exists(h3)
              and all(os.path.isfile(os.path.join(c3, e["keep"])) for e in keep)
              and os.path.isfile(os.path.join(c3, "card.png")), str(os.listdir(c3)))
        check("… no hidden number left in it", "number" not in st and st.get("name") == "Three", str(st))
        check("… in the local lineup again", 3 in manager(m).all_numbers())

        plan = json.loads(json.dumps(base))
        plan["hidden"]["secret"] = [{"keep": VIDS[0]}]
        plan["moves"] = [{"from": "3", "to": "~secret"}]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                configure.apply(lib, plan, wait_player=False)
            check("hiding onto a hidden channel that exists: refused", False)
        except ValueError as e:
            check("hiding onto a hidden channel that exists: refused", "taken" in str(e), str(e))
        check("… nothing moved", os.path.isdir(c3) and os.path.isdir(os.path.join(m, "hidden", "secret")))
    finally:
        shutil.rmtree(t)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
