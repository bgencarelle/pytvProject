#!/usr/bin/env python3
"""
test_add_person.py – the setup page's "Add a person", its warning before a
Save that moves the schedule under someone, the Watching tab and the message
on all screens: a small interview project of throwaway clips, the real setup
page, the real website and a player watching, in a browser.

    .venv/bin/python utilities/test_add_person.py      Exit code 0 = all pass.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import people  # noqa: E402
from ordering import natural_sorted  # noqa: E402

fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if not ok else ""))
    fails += not ok


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def project(top):
    """Three people, three questions; channels 1 (questions), 2 (people), 3 following 1; hugo's hidden."""
    lib, mov = os.path.join(top, "lib"), os.path.join(top, "movies")
    clip = os.path.join(top, "clip.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:r=25:d=20", "-f", "lavfi", "-i",
                    "sine=d=20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", clip], check=True)
    for c in ("chan_01", "chan_02", "chan_03", "hidden/stan"):
        os.makedirs(os.path.join(mov, c))
    for q in (1, 2, 3):
        d = os.path.join(lib, "all", f"Marker {q:02d}")
        os.makedirs(os.path.join(d, "subs"))
        for n, w in ((1, "hugo"), (2, "Molly"), (3, "stan")):
            f = os.path.join(d, f"{n:02d}_{w}_H264_Marker {q}.mp4")
            shutil.copy(clip, f)
            os.symlink(f, os.path.join(mov, "chan_01", f"Marker {q:02d} - {os.path.basename(f)}"))
            os.symlink(f, os.path.join(mov, "chan_02", f"{n:02d} - Marker {q:02d} - {os.path.basename(f)}"))
            if w == "stan":
                os.symlink(f, os.path.join(mov, "hidden/stan", f"Marker {q:02d} - {os.path.basename(f)}"))
    for c, st in (("chan_01", {"name": "Questions", "meta": {"names": {"stan": "Stanley"}}}), ("chan_02", {"name": "Interviews"}),
                  ("chan_03", {"follow": "1", "shift": 30, "name": "Questions EST"}), ("hidden/stan", {"number": 89, "badge": {"size": 5.0}})):
        with open(os.path.join(mov, c, "channel.json"), "w") as f:
            json.dump(st, f)
    new = os.path.join(lib, "new")
    os.makedirs(new)
    for n in ("petra_H264_Marker 1.mp4", "24_Petra_H264_Question 3.mp4"):     # (question 2: no answer)
        shutil.copy(clip, os.path.join(new, n))
    with open(os.path.join(new, "petra_H264_Marker 1.srt"), "w") as f:
        f.write("1\n00:00:00,000 --> 00:00:02,000\nHello\n")
    return lib, mov, new


def rules(mov, new):
    print("where everyone goes (people.py)")
    dirs = {1: os.path.join(mov, "chan_01"), 2: os.path.join(mov, "chan_02"), 3: os.path.join(mov, "chan_03")}
    P = people.look(new, dirs)
    check("who, number, place", (P["who"].lower(), P["number"], P["after"]) == ("petra", "04", "03"), str(P)[:200])
    check("the kinds of channel", P["channels"] == {"1": "question", "2": "person"}, str(P["channels"]))
    check("the missing question", P["missing"] == [2], str(P["missing"]))
    check("captions go along", any(a.endswith(".srt") and "/subs/04_" in b for a, b in P["moves"]), str(P["moves"]))
    for after, place in (("03", 3), ("02", 2), ("01", 1)):
        P = people.look(new, dirs, "", after)
        q = natural_sorted(os.listdir(dirs[1]) + [f["names"]["question"] for f in P["files"]])
        at = [n.split(" - ")[1].split("_")[1].lower() for n in q if n.startswith("Marker 01")]
        i = [n for n in natural_sorted(os.listdir(dirs[2]) + [f["names"]["person"] for f in P["files"]]) if n[0].isdigit()]
        folk = list(dict.fromkeys(re.search(r"\d\w?_([^_]+)", n)[1].lower() for n in i))
        check(f"after {after}: in place in both", at.index("petra") == place and folk.index("petra") == place, f"{at} {folk}")
    check("room between, twice", people.between("10", "11") == "10m" and people.between("10", "10m") == "10f"
          and people.between("10m", "11") == "10t")
    have = os.path.join(new, "x.mp4")
    shutil.copy(os.path.join(new, "petra_H264_Marker 1.mp4"), have)
    try:
        people.move([[have, os.path.join(new, "y.mp4")], [os.path.join(new, "none.mp4"), os.path.join(new, "z.mp4")]], lambda p: True)
        check("a move that can't be done is refused", False)
    except ValueError:
        check("a move that can't be done: nothing moved", os.path.exists(have))
    os.remove(have)


def main() -> int:
    from playwright.sync_api import sync_playwright
    top = tempfile.mkdtemp(prefix="pytv-person-")
    run_file = os.path.join(ROOT, ".setup-run")
    if os.path.exists(run_file):
        print("a setup page is running from this folder – not touching it")
        return 1
    procs = []
    try:
        lib, mov, new = project(top)
        subprocess.run([sys.executable, os.path.join(ROOT, "playlist_builder.py")], env={**os.environ, "PYTV_MOVIES_PATH": mov},
                       cwd=ROOT, stdout=subprocess.DEVNULL, check=True)
        rules(mov, new)
        pw_port, cf_port = port(), port()
        procs.append(subprocess.Popen([sys.executable, "web_player.py", "--port", str(pw_port), "--movies", mov], cwd=ROOT,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        cf = subprocess.Popen([sys.executable, "-u", "configure.py", "--movies", mov, "--library", lib, "--port", str(cf_port)], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        procs.append(cf)
        token = ""
        while not token:
            token = (re.search(r"[?&]t=([\w-]+)", cf.stdout.readline()) or [0, ""])[1]
        time.sleep(1.5)
        with sync_playwright() as p:
            b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            tv = b.new_page(viewport={"width": 640, "height": 480})
            errs = []
            tv.on("pageerror", lambda e: errs.append(str(e)))
            tv.goto(f"http://127.0.0.1:{pw_port}/player?ch=1")
            page = b.new_context(viewport={"width": 1300, "height": 900}).new_page()
            page.on("pageerror", lambda e: errs.append("setup: " + str(e)))
            # one address for both, as behind nginx
            page.route("**/api/status", lambda r: r.fulfill(response=r.fetch(url=f"http://127.0.0.1:{pw_port}/api/status")))
            page.goto(f"http://127.0.0.1:{cf_port}/?t={token}")
            page.wait_for_function("window.S || document.querySelector('#files')")
            page.wait_for_timeout(1500)

            print("the Watching tab, and a message")
            page.click("#tabwatch")
            page.wait_for_function("document.querySelectorAll('#wpls tr').length === 1", timeout=8000)
            check("one watching, on Questions", page.inner_text("#wn") == "1 watching now" and "Questions" in page.inner_text("#wchs"), page.inner_text("#watch")[:120])
            page.fill("#wtext", "Service going down\nat 22:00")
            page.click("#wshow")
            tv.wait_for_selector("#notice.on", timeout=8000)
            box = tv.eval_on_selector("#notice", "e => { const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }")
            check("on the screen, in the middle", tv.inner_text("#notice") == "Service going down\nat 22:00" and abs(box[0] - 320) < 2 and abs(box[1] - 240) < 2, str(box))
            late = b.new_page()
            late.goto(f"http://127.0.0.1:{pw_port}/player?ch=2")
            late.wait_for_selector("#notice.on", timeout=8000)
            check("someone who opens the site later sees it too", True)
            if os.environ.get("SHOTS"):
                tv.wait_for_timeout(2500)
                tv.screenshot(path=os.path.join(os.environ["SHOTS"], "tv.png"))
                page.screenshot(path=os.path.join(os.environ["SHOTS"], "watch.png"))
            page.click("#wdown")
            tv.wait_for_selector("#notice", state="hidden", timeout=8000)
            check("taken down", "No message" in page.inner_text("#wstate"), page.inner_text("#wstate"))
            page.select_option("#wfor", "60")
            page.evaluate("document.querySelector('#wfor option').value = '4'")
            page.click("#wshow")
            tv.wait_for_selector("#notice.on", timeout=8000)
            tv.wait_for_selector("#notice", state="hidden", timeout=8000)
            check("gone by itself when its time is up", True)
            late.close()
            page.wait_for_function("document.querySelectorAll('#wpls tr').length === 1", timeout=25000)   # (noticed at the next keep-alive)

            print("add a person")
            page.click("#tabch")
            page.fill("#goto", new)
            page.press("#goto", "Enter")
            page.click("#personb")
            page.wait_for_selector("#person[open]")
            words = page.inner_text("#person")
            check("the look says what will happen", "number 04" in words and "no answer to question 2" in words and "Stanley" in words
                  and "follows it" in words, words[:300])
            page.fill("#pname", "Petra Example")
            if os.environ.get("SHOTS"):
                page.screenshot(path=os.path.join(os.environ["SHOTS"], "person.png"))
            page.click("#padd")
            check("nothing moved before Save", sorted(os.listdir(new))[0].startswith("24_Petra") and len(os.listdir(new)) == 3)
            page.click("#save")
            page.wait_for_selector("#ask[open]", timeout=8000)
            if os.environ.get("SHOTS"):
                page.screenshot(path=os.path.join(os.environ["SHOTS"], "ask.png"))
            check("the warning names who is watching", "1 person is watching now" in page.inner_text("#ask") and "Questions" in page.inner_text("#ask"), page.inner_text("#ask"))
            page.click("#askno")
            page.wait_for_timeout(300)
            check("not now: nothing saved", len(os.listdir(new)) == 3)
            page.click("#save")
            page.click("#askyes")
            page.wait_for_function("document.querySelector('#status').textContent.startsWith('Saved')", timeout=40000)
            check("the files are sorted in", os.listdir(new) == [] and
                  os.path.isfile(os.path.join(lib, "all/Marker 01/04_Petra_H264_Marker 1.mp4")) and
                  os.path.isfile(os.path.join(lib, "all/Marker 01/subs/04_Petra_H264_Marker 1.srt")), str(os.listdir(new)))
            pl = {c: json.load(open(os.path.join(mov, c, "playlist.json")))["files"] for c in ("chan_01", "chan_02", "hidden/Petra")}
            who = lambda c: [re.search(r"\d\w?_([^_]+)", f)[1].lower() for f in pl[c] if f != "__PAUSE__"]  # noqa: E731
            check("Questions: after stan at each question", who("chan_01") == "hugo molly stan petra hugo molly stan hugo molly stan petra".split(), str(who("chan_01")))
            check("Interviews: at the end, in question order", who("chan_02") == ["hugo"] * 3 + ["molly"] * 3 + ["stan"] * 3 + ["petra"] * 2, str(who("chan_02")))
            st = json.load(open(os.path.join(mov, "hidden/Petra/channel.json")))
            check("a hidden channel, looks as the one before, a number of its own", len(who("hidden/Petra")) == 2 and st["badge"]["size"] == 5 and st["number"] not in (None, 89), str(st)[:200])
            check("the real name", json.load(open(os.path.join(mov, "chan_01/channel.json")))["meta"]["names"].get("petra") == "Petra Example")
            check("all links lead to a file", all(os.path.exists(os.path.join(mov, c, f)) for c in pl for f in pl[c] if f != "__PAUSE__"))

            print("the warning only when it matters")
            page.fill("#findq", "zzz")
            page.click("#ccdefault")
            page.click("#save")
            page.wait_for_function("document.querySelector('#dirty').textContent === ''", timeout=40000)
            check("a Save that leaves the schedule alone doesn't ask", not page.query_selector("#ask[open]"))
            check("no page errors", not errs, "; ".join(errs)[:300])
            b.close()
    finally:
        for pr in procs:
            pr.terminate()
        for pr in procs:
            pr.wait()
        shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
