#!/usr/bin/env python3
"""
test_missing_video.py – a video of the schedule that isn't on this machine:
its time is held by the card “Missing video”, everything after it stays in
step, the timeline id is the same, both players show the card, and the video
plays again once it is back.  One taken out (its link) is taken out.

    .venv/bin/python utilities/test_missing_video.py      Exit code 0 = all pass.
"""
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
from channels_bed import edit  # noqa: E402
os.environ.update(PYTV_HEADLESS="1", SDL_AUDIODRIVER="dummy")
import config  # noqa: E402
from channel_manager import CHANGED_STAMP, ChannelManager, timeline_id  # noqa: E402
from playlist_builder import build_all_playlists  # noqa: E402

fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if not ok else ""))
    fails += not ok


def build(mov):
    with contextlib.redirect_stdout(io.StringIO()):
        build_all_playlists(mov)
    return ChannelManager(mov)


def main() -> int:
    top = tempfile.mkdtemp(prefix="pytv-missing-")
    lib, mov = os.path.join(top, "lib"), os.path.join(top, "movies")
    d = os.path.join(mov, "chan_01")
    os.makedirs(os.path.join(lib, "more"))
    os.makedirs(d)
    names = ["Marker 1 - 01_hugo.mp4", "Marker 1 - 02_stan.mp4", "Marker 1 - 03_tycho.mp4"]
    for i, (n, sec) in enumerate(zip(names, (47, 61, 53))):
        fp = os.path.join(lib, n[11:].replace(".mp4", "_Marker 1.mp4"))
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s=320x240:r=25:d={sec}", "-f", "lavfi", "-i", f"sine=d={sec}",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", fp], check=True)
        os.symlink(fp, os.path.join(d, n))
    os.symlink(os.path.join(lib, "more"), os.path.join(d, "Marker 2"))
    shutil.copy(os.path.join(lib, "01_hugo_Marker 1.mp4"), os.path.join(lib, "more", "x.mp4"))
    with open(os.path.join(mov, "pytv.json"), "w") as f:
        json.dump({"pause_cards": False, "file_text": {"names": {"stan": "Stanley"}, "markers": {"1": "What is home?"}}}, f)
    # the second video is on now, for the next minute
    ref = config.REFERENCE_START_TIME
    m = build(mov)
    c = m.channels[1]
    st = {"shift": int((c.start_us[1] / 1e6 + 2 - (time.time() - ref)) % (c.total_us / 1e6))}
    with edit(mov) as store:
        store.get("1").update(st)
    whole = build(mov).channels[1]
    stan = os.path.join(lib, "02_stan_Marker 1.mp4")

    os.rename(stan, stan + ".away")
    os.rename(os.path.join(lib, "more"), os.path.join(lib, "more.away"))
    for again in ("the next build", "the one after"):
        got = build(mov).channels[1]
        check(f"{again}: the same schedule, ids and all", got.start_us == whole.start_us and timeline_id(got) == timeline_id(whole)
              and got.names == [*names, "Marker 2/x.mp4"], str(got.names))
    with edit(mov) as store:
        play = store.get("1")["play"]
        third = play.pop(2)
    check("taken out of the channel: out of the schedule", len(build(mov).channels[1].files) == 3)
    with edit(mov) as store:
        store.data["videos"][third["file"]] = {"us": 0, "size": None}       # (its length is measured again)
        store.get("1")["play"].insert(2, third)
    check("and put back: in it again", build(mov).channels[1].start_us == whole.start_us)

    print("the website")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = subprocess.Popen([sys.executable, "web_player.py", "--port", str(port), "--movies", mov], cwd=ROOT, stdout=subprocess.DEVNULL)
    time.sleep(1.5)
    shown = []
    try:
        # the local player beside it
        config.MOVIES_PATH, config.HEADLESS, config.HEADLESS_GL, config.AUDIO_SINK = mov, True, True, "fakesink"
        config.FULLSCREEN, config.WINDOWED_SIZE, config.START_CHANNEL = False, (640, 480), 1
        import app as app_mod
        from events import EventManager
        tv = app_mod.TVEmulator()
        draw = app_mod._draw_pause_card
        app_mod._draw_pause_card = lambda dis, mgr, ch, r: (shown.append((time.time(), app_mod._card_now(mgr, ch, r))), draw(dis, mgr, ch, r))
        web = {}

        def browser():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
                page = b.new_page(viewport={"width": 640, "height": 480})
                page.goto(f"http://127.0.0.1:{port}/player?ch=1")
                try:
                    page.wait_for_function("getComputedStyle(document.querySelector('#pause')).display !== 'none' && document.querySelector('#pause').innerText.includes('stand by')", timeout=9000)
                except Exception as e:      # noqa: BLE001 – checked below
                    web["err"] = str(e)[:100]
                web["card"] = page.inner_text("#pause")
                page.wait_for_timeout(700)          # (its font in; a card's words were put right only at the next full second)
                web["mid"] = page.evaluate("(() => { const r = document.querySelector('.ctext').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, r.height]; })()")
                if os.environ.get("SHOTS"):
                    page.screenshot(path=os.path.join(os.environ["SHOTS"], "missing.png"))
                web["local"] = tv.curr_path
                web["back"] = time.time()
                os.rename(stan + ".away", stan)
                try:                          # (the site looks every 30 s)
                    page.wait_for_function("[...document.querySelectorAll('video')].some(v => v.classList.contains('on') && v.currentTime > 0 && !v.paused)", timeout=38000)
                    web["plays"] = time.time() - web["back"]
                except Exception as e:      # noqa: BLE001
                    web["err2"] = str(e)[:100]
                web["local2"], web["pos"] = tv.curr_path, tv.player.get_position_sec() - tv.ch_mgr.locate(1, time.time(), ref)[1] / 1e6
                b.close()
            EventManager.post({"type": "quit"})
        threading.Thread(target=browser, daemon=True).start()
        tv.run()
    finally:
        srv.terminate()
        srv.wait()
    check("the browser shows the card, with the person and the question", all(x in web.get("card", "") for x in ("Please stand by", "Stanley", "What is home?")), str(web))
    x, y, h = web.get("mid", (0, 0, 0))
    check("its words in the middle, on one line", abs(x - 320) < 2 and abs(y - 240) < 2 and h < 90, str(web.get("mid")))
    check("back: the browser plays it, by itself", web.get("plays", 99) < 38, str(web))
    print("the local player")
    check("shows the card", bool(shown) and shown[0][1] and shown[0][1][3]["name"] == "Missing video" and
          shown[0][1][0].card_texts[1] == ["Please stand by", "Stanley\nWhat is home?"], str(shown[:1])[:300])
    check("back: plays it, in step", os.path.realpath(web.get("local2") or "") == stan and abs(web["pos"]) < 0.05, f"{web.get('local2')} {web.get('pos')}")
    shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
