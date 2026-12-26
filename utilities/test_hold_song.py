#!/usr/bin/env python3
"""
test_hold_song.py – a channel without videos on purpose ("hold"): a card with
its song, round and round, at the same moment in both players; kept by the
setup page and in a clone.  The card “Missing video” repeats its song too.

    .venv/bin/python utilities/test_hold_song.py      Exit code 0 = all pass.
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
os.environ.update(PYTV_HEADLESS="1", SDL_AUDIODRIVER="dummy")
import cards  # noqa: E402
import channel_bundle as cb  # noqa: E402
import config  # noqa: E402
import configure  # noqa: E402
from channel_manager import ChannelManager, timeline_id  # noqa: E402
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
    top = tempfile.mkdtemp(prefix="pytv-hold-")
    mov = os.path.join(top, "movies")
    d = os.path.join(mov, "chan_01")
    os.makedirs(d)
    os.makedirs(os.path.join(mov, "chan_02"))                 # just an empty folder
    os.makedirs(os.path.join(mov, "sounds"))
    song = os.path.join(mov, "sounds", "song.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=4.2:r=48000", song], check=True)
    with open(os.path.join(mov, "pytv.json"), "w") as f:
        json.dump({"card_templates": [{"name": "Hold", "sound": "song.wav", "texts": [{"text": "{name}: back soon"}]}]}, f)
    with open(os.path.join(d, "channel.json"), "w") as f:
        json.dump({"hold": True, "name": "Attic", "shift": 7}, f)

    print("the schedule")
    m = build(mov)
    c = m.channels.get(1)
    check("a channel with no videos and a hold card is there", bool(c) and c.cards == ["Hold"], str(m.channels))
    check("an empty folder isn't", 2 not in m.channels)
    check("its card lasts whole rounds of the song, about an hour", c.total_us % 4_200_000 == 0 and 0 <= c.total_us - 3.6e9 < 4.2e6, str(c.total_us))
    check("no song: an hour", cards.hold_us(0) == 3_600_000_000)
    check("Missing video and Hold repeat their song, others don't", [m.card_templates[n]["loop"] for n in ("Missing video", "Hold", "Classic")] == [True, True, False])

    print("the setup page and a clone")
    lib = configure.Library(mov, [])
    st = configure.state(lib)
    check("the page shows it, not the empty folder", list(st["channels"]) == ["1"] and st["settings"]["1"]["hold"] == "Hold", str(list(st["channels"])))
    with contextlib.redirect_stdout(io.StringIO()):
        configure.apply(lib, {"channels": {"1": []}, "settings": {"1": st["settings"]["1"]}}, wait_player=False)
    check("saved again: still so", lib.store().get("1").get("hold") == "Hold" and timeline_id(ChannelManager(mov).channels[1]) == timeline_id(c))
    there = os.path.join(top, "there")
    os.makedirs(there)
    with contextlib.redirect_stdout(io.StringIO()):
        cb.apply_import(there, cb.export_bundle(mov))
    t = ChannelManager(there)
    check("a clone has it, with its song and the same timeline", 1 in t.channels and timeline_id(t.channels[1]) == timeline_id(c)
          and os.path.isfile(os.path.join(there, "sounds", "song.wav")), str(list(t.channels)))

    print("both players")
    ref = config.REFERENCE_START_TIME
    due = lambda now: ((now - ref + 7) % 4.2)                       # noqa: E731
    off = lambda pos, now: (pos - due(now) + 2.1) % 4.2 - 2.1       # noqa: E731
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = subprocess.Popen([sys.executable, "web_player.py", "--port", str(port), "--movies", mov], cwd=ROOT, stdout=subprocess.DEVNULL)
    time.sleep(1.5)
    web, loc = {"off": []}, []
    try:
        config.MOVIES_PATH, config.HEADLESS, config.HEADLESS_GL, config.AUDIO_SINK = mov, True, True, "fakesink"
        config.FULLSCREEN, config.WINDOWED_SIZE, config.START_CHANNEL = False, (640, 480), 1
        import app as app_mod
        from events import EventManager
        tv = app_mod.TVEmulator()

        def browser():
            from playwright.sync_api import sync_playwright
            try:
                with sync_playwright() as p:
                    b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
                    page = b.new_page(viewport={"width": 640, "height": 480})
                    page.on("pageerror", lambda e: web.setdefault("errors", []).append(str(e)[:150]))
                    page.goto(f"http://127.0.0.1:{port}/player?ch=1")
                    page.wait_for_function("!cardAudio.paused && cardAudio.currentTime > 0", timeout=9000)
                    page.wait_for_timeout(1500)
                    web["card"] = page.inner_text("#pause")
                    for _ in range(30):
                        pos, now, paused = page.evaluate("[cardAudio.currentTime, wallNow(), cardAudio.paused]")
                        web["off"].append((round(off(pos, now), 3), paused))
                        now = time.time()
                        loc.append((round(off(tv.player.get_position_sec() or 0.0, now), 3), round(due(now), 2)))
                        page.wait_for_timeout(300)
                    if os.environ.get("SHOTS"):
                        page.screenshot(path=os.path.join(os.environ["SHOTS"], "hold.png"))
                    b.close()
            except Exception as e:      # noqa: BLE001 – checked below
                web["err"] = str(e)[:300]
            EventManager.post({"type": "quit"})
        threading.Thread(target=browser, daemon=True).start()
        tv.run()
    finally:
        srv.terminate()
        srv.wait()
    near = lambda xs, lim: sum(abs(x[0]) < lim for x in xs)         # noqa: E731
    check("the browser shows its words", "Attic: back soon" in web.get("card", ""), str(web)[:400])
    check("no error in the page", not web.get("errors") and not web.get("err"), str(web.get("errors") or web.get("err")))
    # (two rounds and more; a reading right at the turn may fall in between)
    check("the browser's song is where the clock says, round after round", len(web["off"]) == 30 and near(web["off"], 0.3) >= 27, str(web["off"]))
    check("the local player's too", len(loc) == 30 and near(loc, 0.1) >= 27, str(loc))
    shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
