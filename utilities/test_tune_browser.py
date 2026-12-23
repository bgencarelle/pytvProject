#!/usr/bin/env python3
"""
test_tune_browser.py – the browser player's change-over tuned in, as a
receiver (web/tuning.js), in headless Chromium, every frame recorded:

  * the channel left plays on at the key and fades into the snow, its
    sound gone in about the look's audio_fade;
  * the snow over the picture, then the snow alone, then the next channel
    through it – its sound before its picture, its colour last;
  * it plays at the schedule's place; afterwards nothing of it is left
    (no filter, no snow, one video);
  * every change its own; a change during a change; ?tune=0: the old way.

    python3 utilities/test_tune_browser.py

Needs playwright with Chromium.  Exit code 0 = all pass.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
fails = 0
VIDS = sorted(n for n in os.listdir(os.path.join(ROOT, "test_movies", "chan_02")) if n.endswith(".mp4"))

RECORD = """() => {
  window._rec = []; const k0 = wallNow(), gen = (window._recGen = (window._recGen || 0) + 1);
  const f = () => {
    if (gen !== window._recGen) return;       // a newer recording took over
    const T = S.tune, s = T && T.s;
    const vid = (v) => [v.id, v.classList.contains('on'), +v.volume.toFixed(4), v.muted, v.style.filter, v.style.transform,
                        v._state, +v.currentTime.toFixed(3)];
    window._rec.push({ x: +(wallNow() - k0).toFixed(3), phase: S.phase, tune: !!T,
      s: s ? { old: s.old_vol, new: s.new_vol, hiss: s.hiss, snow: s.snow, np: s.new_picture, chroma: s.chroma,
               roll: s.roll } : null,
      m: T ? { fade_out: T.m.fade_out, fade_in: T.m.fade_in, loud: T.m.loud, t0: T.t0 - k0 } : null,
      nw: T ? T.nw.id : null, old: T && T.old ? T.old.id : null,
      a: vid(active), b: vid(standby), snow: getComputedStyle(cv).opacity, card: $('pause').classList.contains('on'), cvOn: cv.classList.contains('on') });
    if (window._rec.length < 2000) requestAnimationFrame(f);
  };
  requestAnimationFrame(f);
}"""


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def until(page, js: str, secs: float) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        if page.evaluate(js):
            return True
        page.wait_for_timeout(50)
    return False


def change(page, key="ArrowUp", wait=3.5):
    """Press *key* with recording on, the clip on screen well inside it (and
    the one tuned to): the frames."""
    until(page, """(() => { const c = chanOf(S.ch === 1 ? 2 : 1), [i, off] = locate(c, wallNow() + 1.5, effRef());
                   return active._state === 'playing' && active.currentTime > 1 && active.duration - active.currentTime > 3
                     && c.durations_us[i] - off > 3e6 && off > 1e6; })()""", 15)
    page.evaluate(RECORD)
    page.keyboard.press(key)
    page.wait_for_timeout(int(wait * 1000))
    return page.evaluate("window._rec")


def pos_err(page) -> float | None:
    """ms the picture is off the schedule (None: not on a video)."""
    return page.evaluate("""() => {
      const c = chanOf(S.ch), [idx, off] = locate(c, wallNow(), effRef());
      if (active.dataset.key !== keyOf(S.ch, idx) || active._state !== 'playing') return null;
      return (active.currentTime - off / 1e6) * 1000; }""")


def analyse(rec, label):
    tune = [r for r in rec if r["tune"]]
    check(f"{label}: tuned in", len(tune) > 10, f"{len(tune)} frames")
    if len(tune) < 10:
        return None
    r0 = tune[0]
    old_id = r0["old"]
    check(f"{label}: the channel left plays on at the key", old_id is not None and r0["a"][1] and r0["a"][6] == "playing",
          f"{r0['a']} {r0['b']} card {r0['card']}; before: {rec[0]['a']} {rec[0]['b']} card {rec[0]['card']}")
    m = r0["m"]
    # its sound: down, without coming back, gone in about the fade
    olds = [(r["x"], r["s"]["old"]) for r in tune]
    gone = next((x for x, v in olds if v < 0.03), None)
    mono = all(b <= a + 1e-6 for (_, a), (_, b) in zip(olds, olds[1:]))
    check(f"{label}: its sound goes, once, in about the fade", gone is not None and 0.35 < gone < 0.8 and mono,
          f"under 3 % at {gone} s; fade {m['fade_out']:.3f}")
    vol_old = [r["a"][2] for r in tune if r["old"] == r["a"][0]]
    check(f"{label}: its video's volume follows", len(vol_old) > 3 and min(vol_old) < 0.2 and vol_old[0] > 0.8,
          f"{vol_old[0] if vol_old else None} → {min(vol_old) if vol_old else None}")
    snow = [float(r["snow"]) for r in tune]
    check(f"{label}: the snow over the old picture, then alone, then thinning", snow[0] < 0.3 and max(snow) > 0.97 and
          snow[-1] < 0.1, f"{snow[0]:.2f} → {max(snow):.2f} → {snow[-1]:.2f}")
    nw = r0["nw"]
    vidx = 1 if r0["b"][0] == nw else 0          # its column, by element
    def new_vid(r):
        return r["a"] if r["a"][0] == nw else r["b"]
    heard = next((r["x"] for r in tune if r["s"]["new"] > 0.5 * m["loud"] and new_vid(r)[6] == "playing"), None)
    seen = next((r["x"] for r in tune if new_vid(r)[1] and float(r["snow"]) < 0.5), None)
    lead = None if heard is None or seen is None else seen - heard
    check(f"{label}: heard before seen (a little)", lead is not None and 0.02 < lead < 0.35,
          f"heard {heard}, seen {seen}")
    vol_ok = [abs(new_vid(r)[2] - r["s"]["new"]) < 0.02 for r in tune if new_vid(r)[6] == "playing"]
    check(f"{label}: its video's volume is the model's", vol_ok and sum(vol_ok) >= 0.9 * len(vol_ok),
          f"{sum(vol_ok)}/{len(vol_ok)}")
    grey = [r for r in tune if new_vid(r)[1] and "saturate(0." in new_vid(r)[4]]
    check(f"{label}: its colour comes last", bool(grey), f"{len(grey)} frames with less colour")
    both_on = [r for r in tune if r["a"][1] and r["b"][1]]
    check(f"{label}: one picture at a time", not both_on, f"{len(both_on)} frames")
    end = next((r for r in rec if r["x"] > tune[-1]["x"]), None)
    check(f"{label}: ends", end is not None and end["phase"] == "normal", str(end and end["phase"]))
    span = tune[-1]["x"] - tune[0]["x"]
    check(f"{label}: as long as a tune-in", 0.9 < span < 2.2, f"{span:.2f} s")
    last = rec[-1]
    one = [v for v in (last["a"], last["b"]) if v[1]]
    check(f"{label}: nothing of it left after", len(one) == 1 and one[0][4] == "" and one[0][5] == "" and not last["cvOn"]
          and abs(one[0][2] - round(m["loud"], 4)) < 0.002, str(one))
    return m


def main() -> int:
    from playwright.sync_api import sync_playwright
    t = tempfile.mkdtemp()
    mv = os.path.join(t, "movies")
    for d in ("chan_01", "chan_02"):
        p = os.path.join(mv, d)
        os.makedirs(p)
        for v in VIDS:
            os.symlink(os.path.join(ROOT, "test_movies", "chan_02", v), os.path.join(p, v))
    shutil.copy(os.path.join(ROOT, "test_movies", "static_video.mp4"), mv)
    with open(os.path.join(mv, "pytv.json"), "w") as f:
        json.dump({"transition": {"sec": 1.2, "audio_fade": 0.5, "standard": "pal"}}, f)
    from playlist_builder import build_all_playlists
    with contextlib.redirect_stdout(io.StringIO()):
        build_all_playlists(mv)
    port = 8097
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "web_player.py"), "--host", "127.0.0.1",
                             "--port", str(port), "--movies", mv], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/time", timeout=1)
                break
            except Exception:
                time.sleep(0.1)
        with sync_playwright() as pw:
            b = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            page = b.new_context(viewport={"width": 640, "height": 480}).new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            logs = []
            page.on("console", lambda m: logs.append(f"{time.time():.2f} {m.text}"))
            page.goto(base + "/player?ch=1&debug=1")
            check("plays channel 1", until(page, "S.started && S.phase === 'normal' && S.ch === 1 && active._state === 'playing'", 15))
            page.wait_for_timeout(1500)
            ms = []
            for n, (key, ch) in enumerate((("ArrowUp", 2), ("ArrowDown", 1))):
                print(f"change {n + 1}: to {ch}")
                ms.append(analyse(change(page, key), f"#{n + 1}"))
                check(f"#{n + 1}: on channel {ch}", page.evaluate("S.ch") == ch)
                if page.evaluate("S.ch") != ch:
                    print("\n".join(logs[-25:]))
                errs = [pos_err(page) for _ in range(5) if page.wait_for_timeout(200) is None]
                errs = [e for e in errs if e is not None]
                check(f"#{n + 1}: at the schedule's place", errs and max(abs(e) for e in errs) < 60,
                      f"{[round(e) for e in errs]} ms")
            if all(ms):
                check("every change its own", ms[0]["fade_out"] != ms[1]["fade_out"] and ms[0]["loud"] != ms[1]["loud"],
                      f"fades {ms[0]['fade_out']:.3f} / {ms[1]['fade_out']:.3f}")
            print("a change during a change")
            page.wait_for_timeout(1500)
            page.evaluate(RECORD)
            page.keyboard.press("ArrowUp")
            page.wait_for_timeout(450)
            page.keyboard.press("ArrowDown")
            check("ends on the last one pressed, tuned in", until(page, "S.phase === 'normal' && S.ch === 1 && !S.tune", 6))
            page.wait_for_timeout(600)
            check("one video playing, plain",
                  page.evaluate("vids.filter((v) => v.classList.contains('on')).length === 1 && !active.style.filter && active._state === 'playing'"))
            rec = page.evaluate("window._rec")
            both = [r for r in rec if r["a"][1] and r["b"][1]]
            check("one picture at a time all through", not both, f"{len(both)} frames")
            print("one picture, one sound")
            page.wait_for_timeout(1500)
            page.evaluate("arm(standby, 2, 0, 1)")        # a cue left from another channel
            page.wait_for_timeout(3000)
            st = page.evaluate("[standby._state, vids.filter((v) => !v.paused).length, standby.dataset.key || '', "
                               "keyOf(S.ch, locate(chanOf(S.ch), wallNow() + NEXT_GRACE, effRef())[0])]")
            # stopped – or since then cued with this channel's own next clip (waiting, not playing)
            check("another channel's clip in the hidden player: stopped",
                  st[1] == 1 and (st[0] == "idle" or (st[2].startswith("1:") and st[0] != "playing")), str(st))
            until(page, """(() => { const c = chanOf(S.ch), [i, o] = locate(c, wallNow(), effRef());
                              return c.durations_us[i] - o > 7e6; })()""", 20)     # well inside a clip
            page.evaluate("""() => { const c = chanOf(S.ch), [i, o] = locate(c, wallNow(), effRef());
                              arm(standby, S.ch, i, o / 1e6 + 1.5, 0, true); }""")   # this clip's step-up probe
            until(page, "standby._state === 'playing'", 6)
            page.wait_for_timeout(300)
            st = page.evaluate("[standby._state, standby.muted, standby.classList.contains('on')]")
            check("this clip's own probe: let play (muted, hidden)", st == ["playing", True, False],
                  str(st) + " " + " | ".join(x[11:120] for x in logs[-14:] if "show:" not in x))
            page.evaluate("stop(standby)")
            print("?tune=0")
            page.goto(base + "/player?ch=1&tune=0")
            until(page, "S.started && S.phase === 'normal' && S.ch === 1 && active._state === 'playing'", 15)
            page.wait_for_timeout(1000)
            rec = change(page, "ArrowUp", 3)
            check("the old change-over: no tune-in", not any(r["tune"] for r in rec) and any(r["phase"] == "static" for r in rec)
                  and page.evaluate("S.ch") == 2)
            check("no page errors", not errors, "; ".join(errors[:3]))
            if os.environ.get("PYTV_TEST_LOG"):
                with open(os.environ["PYTV_TEST_LOG"], "w") as f:
                    f.write("\n".join(logs))
            b.close()
    finally:
        proc.terminate()
        proc.wait()
        shutil.rmtree(t, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
