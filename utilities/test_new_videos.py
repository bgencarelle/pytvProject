#!/usr/bin/env python3
"""
test_new_videos.py – the setup page's "Add new videos…" (new_videos.py): what
is new, which channels it belongs in and where; then the real page, in a
browser, with a small interview project of throwaway clips.

    .venv/bin/python utilities/test_new_videos.py      Exit code 0 = all pass.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
import channels_file  # noqa: E402
import new_videos  # noqa: E402
from ordering import natural_sorted  # noqa: E402
import test_add_person as base  # noqa: E402

check = base.check


def rules(top):
    print("what is new, and where it goes (new_videos.py)")
    top = os.path.realpath(top)

    def put(*names):
        out = []
        for n in names:
            fp = os.path.join(top, n)
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            open(fp, "w").close()
            out.append(fp)
        return out
    who = ("01_hugo", "02_ABCo", "03_stan")
    old = put(*(f"P/Marker {q:02d}/{w}_Marker {q}.mov" for q in (1, 2, 3) for w in who))
    b, f = os.path.basename, lambda r: os.path.basename(os.path.dirname(r))
    # stan was put after hugo: 01m in the channels
    at = lambda r: b(r).replace("03_stan", "01m_stan")  # noqa: E731
    ch = {"1": [(f"{f(r)} - {at(r)}", r) for r in old],
          "2": [(f"{at(r).split('_')[0]} - {f(r)} - {at(r)}", r) for r in old],
          "5": [(b(r), r) for r in old[:2]],                              # a selection
          "6": [(f"P/{f(r)}/{b(r)}", r) for r in old],                    # the folder added whole
          "7": [(b(r), r) for r in old if "Marker 02" in r],              # one question
          "~hugo": [(f"{f(r)} - {b(r)}", r) for r in old if "hugo" in r],
          "~ABC": [(f"{f(r)} - {b(r)}", r) for r in old if "ABCo" in r]}
    N = new_videos.look(ch, "1")
    check("nothing new: nothing found", N["videos"] == [] and N["channels"] == [], str(N))
    put("P/Marker 01/.24_x_Marker 1.mov.aB3", "P/Marker 01/notes.txt", "P/Marker 01/subs/04_petra_Marker 1.srt",
        "P/Extras/bonus.mov", "Q/Marker 01/09_other_Marker 1.mov")
    check("half-sent files, captions, other folders: not new videos", new_videos.look(ch, "1")["videos"] == [])
    put("P/Marker 01/04_petra_Marker 1.mov", "P/Marker 02/04_petra_Marker 2.mov", "P/Marker 04/01_hugo_Marker 4.mov",
        "P/Marker 04/03_stan_Marker 4.mov")
    N = new_videos.look(ch, "2")
    got = {b(v["real"]): v["names"] for v in N["videos"]}
    check("all four, in a new folder too", len(got) == 4, str(list(got)))
    check("the whole channels get them, not the selection", N["channels"] == ["1", "2", "6", "7", "~hugo"], str(N["channels"]))
    check("someone new goes last", got["04_petra_Marker 1.mov"]["2"]["name"] == "04 - Marker 01 - 04_petra_Marker 1.mov", str(got))
    check("someone put in between keeps that place", got["03_stan_Marker 4.mov"]["2"]["name"] == "01m - Marker 04 - 01m_stan_Marker 4.mov"
          and got["03_stan_Marker 4.mov"]["1"]["name"] == "Marker 04 - 01m_stan_Marker 4.mov", str(got["03_stan_Marker 4.mov"]))
    check("a folder added whole: under it", got["01_hugo_Marker 4.mov"]["6"] == {"name": "01_hugo_Marker 4.mov", "under": "P/Marker 04"}, str(got))
    check("one question's channel: only that question", [n for n, x in got.items() if "7" in x] == ["04_petra_Marker 2.mov"])
    check("one person's channel: only that person", [n for n, x in got.items() if "~hugo" in x] == ["01_hugo_Marker 4.mov"])
    check("a hidden channel for the new one only", [(h["who"], len(h["names"])) for h in N["hidden"]] == [("petra", 2)], str(N["hidden"]))
    names = natural_sorted([n for n, _ in ch["1"]] + [x["1"]["name"] for x in got.values()])
    check("question by question, in order", [re.search(r"_([A-Za-z]+)_", n)[1] for n in names]
          == "hugo stan ABCo petra hugo stan ABCo petra hugo stan ABCo hugo stan".split(), str(names))
    check("asked from a selection: it says so", new_videos.look(ch, "5")["selection"])
    two = {"1": ch["1"], "~hugo": ch["~hugo"]}
    check("few have a hidden channel: none for the new one", new_videos.look(two, "1")["hidden"] == [])
    plain = put("V/a.mp4", "V/b.mp4")
    c = put("V/c.mp4")[0]
    N = new_videos.look({"1": [(b(r), r) for r in plain]}, "1")
    check("a plain folder", [(v["real"], v["names"]["1"]["name"], v["who"]) for v in N["videos"]] == [(c, "c.mp4", "")], str(N))
    check("folders the page may not show are left out", new_videos.look({"1": [(b(r), r) for r in plain]}, "1", lambda p: False)["videos"] == [])


def page_test(top):
    from playwright.sync_api import sync_playwright
    print("on the page")
    lib, mov, _ = base.project(top)
    # as a renamed hidden channel: Molly's is ABC
    os.makedirs(os.path.join(mov, "hidden/ABC"))
    clip = os.path.join(top, "clip.mp4")
    os.makedirs(os.path.join(lib, "whole/A"))
    shutil.copy(clip, os.path.join(lib, "whole/A/one.mp4"))
    os.makedirs(os.path.join(mov, "chan_05"))
    os.symlink(os.path.join(lib, "whole"), os.path.join(mov, "chan_05", "whole"))
    for q in (1, 2, 3):
        f = f"02_Molly_H264_Marker {q}.mp4"
        os.symlink(os.path.join(lib, f"all/Marker {q:02d}", f), os.path.join(mov, "hidden/ABC", f"Marker {q:02d} - {f}"))
    subprocess.run([sys.executable, os.path.join(ROOT, "playlist_builder.py")], env={**os.environ, "PYTV_MOVIES_PATH": mov},
                   cwd=ROOT, stdout=subprocess.DEVNULL, check=True)
    was = {k: [e["name"] for e in c.get("play", []) if "file" in e] for k, c in channels_file.load(mov).items()}
    for q in (1, 2, 3):
        for w in ("04_Petra", "05_tom"):
            shutil.copy(clip, os.path.join(lib, f"all/Marker {q:02d}/{w}_H264_Marker {q}.mp4"))
    shutil.copy(clip, os.path.join(lib, "whole/A/two.mp4"))
    port = base.port()
    cf = subprocess.Popen([sys.executable, "-u", "configure.py", "--movies", mov, "--library", lib, "--port", str(port)], cwd=ROOT,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        token = ""
        while not token:
            line = cf.stdout.readline()
            if not line:
                raise RuntimeError("the setup page didn't start")
            token = (re.search(r"[?&]t=([\w-]+)", line) or [0, ""])[1]
        with sync_playwright() as p:
            br = p.chromium.launch()
            page = br.new_page(viewport={"width": 1300, "height": 900})
            errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            page.goto(f"http://127.0.0.1:{port}/?t={token}")
            page.wait_for_selector("#newb")
            chip = lambda k: page.evaluate("k => { S.ch = k; render(); }", k)  # noqa: E731
            chip("2")
            page.click("#newb")
            page.wait_for_selector("#newvids[open]")
            words = page.inner_text("#newvids")
            check("two people, three videos each", words.count("3 videos") >= 2 and "04 Petra" in words and "05 tom" in words, words)
            check("both channels, before and after", len(re.findall(r"9 videos now, 15 after", words)) == 2 and "follows it" in words, words)
            check("a hidden channel for each, none for Molly", "hidden channel: Petra" in words and "hidden channel: tom" in words
                  and "olly" not in words, words)
            if os.environ.get("SHOTS"):
                page.screenshot(path=os.path.join(os.environ["SHOTS"], "new.png"))
            page.locator("#newvids .nvrow input[type=checkbox]").nth(1).uncheck()
            check("without tom: three fewer", len(re.findall(r"9 videos now, 12 after", page.inner_text("#newvids"))) == 2, page.inner_text("#newvids"))
            page.locator("#newvids .nvname").first.fill("Petra Example")
            page.click("#nvadd")
            check("nothing written before Save", len(channels_file.load(mov).get("1")["play"]) == len(was["1"]))
            page.click("#newb")
            page.wait_for_selector("#newvids[open]")
            words = page.inner_text("#newvids")
            check("asked again before Save: only tom is left", "tom" in words and "Petra" not in words, words)
            page.click("#newvids >> text=Cancel")
            chip("5")
            page.click("#newb")
            page.wait_for_selector("#newvids[open]")
            check("a video without a number is listed by its name", "A/two.mp4" in page.inner_text("#newvids"), page.inner_text("#newvids"))
            page.click("#nvadd")
            chip("~stan")
            page.click("#save")
            page.wait_for_function("document.querySelector('#ask[open]') || document.querySelector('#status').textContent.startsWith('Saved')", timeout=40000)
            if page.query_selector("#ask[open]"):
                page.click("#askyes")
            page.wait_for_function("document.querySelector('#status').textContent.startsWith('Saved')", timeout=40000)
            store = channels_file.load(mov)
            now = {k: [e["name"] for e in c.get("play", []) if "file" in e] for k, c in store.items()}
            who = lambda k: [re.search(r"\d_([^_]+)", n)[1].lower() for n in now[k]]  # noqa: E731
            check("Questions: last at each question", who("1") == ["hugo", "molly", "stan", "petra"] * 3, str(now["1"]))
            check("Interviews: the whole interview at the end", who("2") == [w for w in ("hugo", "molly", "stan", "petra") for _ in range(3)], str(now["2"]))
            check("what was there is there, in its order", all([n for n in now[k] if n in was[k]] == was[k] for k in was), str(now))
            check("the folder added whole: beside the others in it", now["5"] == ["whole/A/one.mp4", "whole/A/two.mp4"], str(now["5"]))
            st = store.get("~Petra")
            check("Petra's hidden channel, looks as the one before", who("~Petra") == ["petra"] * 3 and st["badge"]["size"] == 5 and st["number"] not in (None, 89), str(st)[:200])
            check("no other hidden channels", sorted(k for k in now if k[0] == "~") == ["~ABC", "~Petra", "~stan"], str(list(now)))
            check("the real name", store.get("1")["meta"]["names"].get("petra") == "Petra Example")
            check("every video leads to a file", all(os.path.exists(store.at(e["file"])) for _, c in store.items() for e in c.get("play", []) if "file" in e))
            page.click("#tabch")
            page.fill("#goto", os.path.join(lib, "all/Marker 01"))
            page.press("#goto", "Enter")
            page.wait_for_function("S.path.endsWith('Marker 01')")
            check("in a question's own folder: no “Add a person…”", not page.query_selector("#personb"))
            check("no page errors", not errs, "; ".join(errs)[:300])
            br.close()
    finally:
        cf.terminate()
        cf.wait()


def main() -> int:
    if os.path.exists(os.path.join(ROOT, ".setup-run")):
        print("a setup page is running from this folder – not touching it")
        return 1
    with tempfile.TemporaryDirectory(prefix="pytv-new-") as top:
        rules(os.path.join(top, "rules"))
        page_test(os.path.join(top))
    print("PASS" if not base.fails else f"{base.fails} FAILED")
    return 1 if base.fails else 0


if __name__ == "__main__":
    sys.exit(main())
