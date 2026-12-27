#!/usr/bin/env python3
"""
test_static_hiss.py – the change-over's hiss and hum in the browser player
(web/static.js, moved every frame by web/tuning.js), recorded in Chromium and
Firefox: as loud as the tune-in asks at every moment, no buzz of its own, and
the same in both.

    .venv/bin/python utilities/test_static_hiss.py      Exit code 0 = all pass.

Needs playwright with Chromium and Firefox (and a sound server for Firefox).
"""
import math
import os
import sys

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HISS, HUM, BIN = 0.2, 0.0, 0.05
fails = 0

RECORD = """async ([hissLevel, humLevel]) => {
  const ctx = new AudioContext();
  await ctx.resume();
  const rec = ctx.createScriptProcessor(1024, 1, 1), out = [];
  let on = false, t0 = 0;
  rec.onaudioprocess = (e) => { if (on) out.push([e.playbackTime, Array.from(e.inputBuffer.getChannelData(0))]); };
  rec.connect(ctx.destination);
  Object.defineProperty(ctx, 'destination', { value: rec });
  const h = window.PyStatic.hiss(ctx);
  const look = { type: 'static', hiss: hissLevel, hum: humLevel, tone: 2000, audio_fade: 0.5, standard: 'pal' };
  await new Promise((r) => setTimeout(r, 300));
  const m = new window.PyTune.TuneIn('pal', 1.2, 0.5, () => 0.5), asked = [];
  on = true;
  t0 = ctx.currentTime;
  await new Promise((done) => {
    const f = () => {
      const x = ctx.currentTime - t0, v = m.at(x).hiss;
      asked.push([x, v]);
      if (x > 1.6) { h.off(look); setTimeout(done, 900); return; }
      h.follow(look, v);
      requestAnimationFrame(f);
    };
    f();
  });
  on = false;
  return { rate: ctx.sampleRate, asked, out: out.map(([t, d]) => [t - t0, d]) };
}"""


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-700:]}]" if not ok or "-v" in sys.argv else ""))
    fails += not ok


def levels(got, hiss):
    """[(t, loudness heard ÷ the loudest asked for, asked)] each BIN."""
    rate, sound = got["rate"], [s for _, d in got["out"] for s in d]
    start = got["out"][0][0]
    n, rows = int(rate * BIN), []
    for i in range(0, len(sound) - n, n):
        t = start + (i + n / 2) / rate
        if not 0.05 < t < 1.55:
            continue
        rms = math.sqrt(sum(s * s for s in sound[i:i + n]) / n)
        want = min(got["asked"], key=lambda a: abs(a[0] - t))[1]
        rows.append((round(t, 2), rms, want))
    return rows


def main() -> int:
    seen = {}
    with sync_playwright() as p:
        for name, kind, args in (("chromium", p.chromium, {"args": ["--autoplay-policy=no-user-gesture-required"]}),
                                 ("firefox", p.firefox, {"firefox_user_prefs": {"media.autoplay.default": 0, "media.autoplay.blocking_policy": 0}})):
            b = kind.launch(**args)
            g = b.new_page()
            g.goto("about:blank")
            for f in ("static.js", "tuning.js"):
                g.add_script_tag(path=os.path.join(ROOT, "web", f))
            got = g.evaluate(RECORD, [HISS, HUM])
            b.close()
            rows = levels(got, HISS)
            loud = [r for r in rows if r[2] > 0.9]
            full = sorted(r[1] / r[2] for r in loud)[len(loud) // 2] if loud else 0
            seen[name] = full
            show = " ".join(f"{t}:{20 * math.log10(max(r, 1e-6) / HISS):.0f}/{20 * math.log10(max(w, 1e-3)):.0f}" for t, r, w in rows[::2])
            check(f"{name}: it hisses", full > 0.02, show)
            # what is heard follows what is asked for (dB; some 25 ms behind, on a steep slope)
            off = [abs(20 * math.log10(max(r, 1e-6) / (full or 1) / w)) for t, r, w in rows if w > 0.3 and t > 0.35]
            check(f"{name}: as loud as asked for all along", off and max(off) < 8, (round(max(off or [99]), 1), show))
            # …and evenly: no buzz (the loudness of 2 ms pieces, within one moment)
            step, sound, start = int(got["rate"] * .002), [s for _, d in got["out"] for s in d], got["out"][0][0]
            i0 = int((0.6 - start) * got["rate"])
            e = [math.sqrt(sum(s * s for s in sound[i:i + step]) / step) for i in range(i0, i0 + int(.25 * got["rate"]), step)]
            mean = sum(e) / len(e)
            uneven = math.sqrt(sum((x - mean) ** 2 for x in e) / len(e)) / (mean or 1)
            check(f"{name}: evenly, no buzz", uneven < 0.4, round(uneven, 2))
    if len(seen) == 2 and all(seen.values()):
        d = 20 * math.log10(seen["firefox"] / seen["chromium"])
        check("as loud in Firefox as in Chromium", abs(d) < 2, f"{d:.1f} dB")
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
