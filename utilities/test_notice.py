#!/usr/bin/env python3
"""
test_notice.py – the message on all screens in the local player (notice.py):
what is accepted, a message written on this machine, one asked from the
website (config.NOTICE_URL), drawn mid-screen, gone when its time is up, and
the picture kept in step meanwhile.  (The browser's side: test_add_person.py.)

    .venv/bin/python utilities/test_notice.py      Exit code 0 = all pass.
"""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import notice  # noqa: E402

fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if not ok else ""))
    fails += not ok


def main() -> int:
    n = notice.normalize({"text": " a \n\nb" + "x" * 900, "size": 99, "color": "red", "box_alpha": "nan", "until": None})
    check("a made-up message is kept in bounds", len(n["text"]) <= 300 and n["size"] == 15 and n["color"] == "#fbde15"
          and n["box_alpha"] == 0.8 and n["until"] == 0, str(n)[:200])
    check("no words, no message", notice.normalize({"text": "  \n "}) is None and notice.normalize([]) is None)
    check("over", notice.on_now({"text": "a", "until": time.time() - 1}) is None and notice.on_now({"text": "a", "until": 0}))

    top = tempfile.mkdtemp(prefix="pytv-notice-")
    mov = os.path.join(top, "movies")
    shutil.copytree(os.path.join(ROOT, "test_movies"), mov)
    site = {"notice": None}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            b = json.dumps(site if self.path == "/api/schedule?notice" else {}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def log_message(self, *_):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    site["notice"] = {"text": "From the site", "until": time.time() + 13}

    os.environ.update(PYTV_HEADLESS="1", PYTV_MOVIES_PATH=mov, SDL_AUDIODRIVER="dummy",
                      PYTV_NOTICE_URL=f"http://127.0.0.1:{srv.server_port}")
    import config
    config.MOVIES_PATH, config.HEADLESS, config.HEADLESS_GL, config.AUDIO_SINK = mov, True, True, "fakesink"
    config.FULLSCREEN, config.WINDOWED_SIZE, config.START_CHANNEL = False, (640, 480), 1
    import app as app_mod
    from events import EventManager
    tv = app_mod.TVEmulator()
    seen, drift = [], []
    draw = app_mod.draw_notice

    def spy(display, n, font):
        put, at = display.draw_image, []
        display.draw_image = lambda key, make, x, y, *a: (at.append((x, y, *display.measure(key, make))), put(key, make, x, y, *a))[1]
        draw(display, n, font)
        del display.draw_image
        x, y, w, h = at[0]
        seen.append((time.time(), n["text"], x + w / 2, y + h / 2, *display.size, w))
    app_mod.draw_notice = spy

    def go():
        time.sleep(5)
        notice.save(mov, {"text": "Service going down in a very little while, so please come back a bit later", "until": time.time() + 5})
        for _ in range(40):
            time.sleep(0.1)
            if tv.phase == "normal" and tv.player.path:
                got, p = tv.player.player.query_position(app_mod.Gst.Format.TIME)
                i, off = tv.ch_mgr.locate(tv.curr_ch, time.time(), tv.ref_time)
                if got:
                    drift.append(abs(p / 1e9 - off / 1e6))
        time.sleep(6)
        EventManager.post({"type": "quit"})
    t0 = time.time()
    threading.Thread(target=go, daemon=True).start()
    tv.run()
    own = [s for s in seen if s[1].startswith("Service")]
    web = [s for s in seen if s[1] == "From the site"]
    check("the website's message comes on", bool(web) and web[0][0] - t0 < 4, str([s[:2] for s in web[:1]]))
    check("this machine's own goes first, within 3 s", bool(own) and own[0][0] - t0 < 8.5, str([s[0] - t0 for s in own[:1]]))
    if own:
        _, _, x, y, w, h, wide = own[-1]
        check("drawn in the middle, its long line wrapped", abs(x - w / 2) < 2 and abs(y - h / 2) < 2 and wide < w * 0.9, str(own[-1][2:]))
        check("off when its time is up", max(s[0] for s in own) - own[0][0] < 5.2)
    check("nothing after both are over", max(s[0] for s in seen) - t0 < 14.5 if seen else False)
    mid = sorted(drift)[len(drift) // 2] if drift else 9
    check(f"playback stays in step meanwhile ({mid * 1000:.1f} ms)", mid < 0.02, f"{len(drift)} looks")
    srv.shutdown()
    shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    os._exit(rc)
