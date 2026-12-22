#!/usr/bin/env python3
"""
web_bench.py – the browser player on an emulated low-end client: headless
Chromium plays a channel with the CPU and/or the line held back, and
reports how it went – frames dropped, the frame loop's timing, the sync
error, stalls and quality steps – per picture size.

    python3 utilities/web_bench.py                       # 180…720 + auto, CPU 1× and 4×
    python3 utilities/web_bench.py --q 360,auto --cpu 6 --net 3g --secs 120
    python3 utilities/web_bench.py --cores 1 --quota 50  # the whole browser on half a core

Two ways to slow the CPU, which can be combined:
  --cpu N      DevTools throttling: the page's main thread (JavaScript,
               layout, the frame loop) N× slower – not the video decoder
  --cores/--quota   the whole browser, decoder included, on that many
               cores at that % of one (a systemd user scope; no sudo)
--net: none | 4g | 3g | slow3g (DevTools line emulation).

Reads only: it plays from a running web_player (--base, default the local
service) with ?debug, whose log uploads are dropped here (not written to
client-debug.log).  Headless decoding is software – no GPU – close to a
cheap device.  Needs playwright with Chromium.  --json FILE keeps the
results.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import time

NET = {   # download / upload bytes/s, latency ms (Chrome DevTools presets, roughly)
    "none": None,
    "4g": (9e6 / 8, 1.5e6 / 8, 60),
    "3g": (1.6e6 / 8, 0.75e6 / 8, 150),
    "slow3g": (0.4e6 / 8, 0.4e6 / 8, 400),
}

# in the page from the start: the frame loop's intervals and long tasks
INIT = """
window.__bench = {raf: [], long: 0, longN: 0, on: false};
(() => {
  let last = 0;
  const f = (t) => { if (__bench.on && last) __bench.raf.push(t - last); last = t; requestAnimationFrame(f); };
  requestAnimationFrame(f);
  try {
    new PerformanceObserver((l) => { if (!__bench.on) return;
      for (const e of l.getEntries()) { __bench.long += e.duration; __bench.longN++; } })
      .observe({type: 'longtask', buffered: false});
  } catch (_) {}
})();
"""

FRAMES = """() => [...document.querySelectorAll('video')].map((v) => {
  const q = v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : {};
  return [v.id, q.totalVideoFrames || 0, q.droppedVideoFrames || 0];
})"""

END = """() => ({
  raf: __bench.raf, long: __bench.long, longN: __bench.longN,
  audio: PYTV.audioLog.items().filter((x) => x && x[0] > __bench.t0 && !x[2]).map((x) => x[1]),
  q: PYTV.q, stalls: (PYTV.stalls || []).length, phase: PYTV.phase,
})"""


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def run_one(pw_browser, a, q: str, cpu: float) -> dict:
    ctx = pw_browser.new_context(viewport={"width": a.width, "height": a.height})
    ctx.add_init_script(INIT)
    ctx.route("**/api/log*", lambda r: r.fulfill(status=204, body=""))
    page = ctx.new_page()
    cdp = ctx.new_cdp_session(page)
    if cpu > 1:
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": cpu})
    net = NET[a.net]
    if net:
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": net[2],
                 "downloadThroughput": net[0], "uploadThroughput": net[1]})
    lines, errors = [], []
    page.on("console", lambda m: lines.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    url = f"{a.base}/player?ch={a.ch}&debug" + ("" if q == "auto" else f"&q={q}")
    t0 = time.monotonic()
    page.goto(url)
    started = None
    while time.monotonic() - t0 < a.start_wait:
        if page.evaluate("() => !!(window.PYTV && PYTV.started && PYTV.phase === 'normal' && "
                         "[...document.querySelectorAll('video')].some((v) => !v.paused && v.currentTime > 0))"):
            started = time.monotonic() - t0
            break
        page.wait_for_timeout(100)
    res = {"q": q, "cpu": cpu, "net": a.net, "start_s": started}
    if started is None:
        res["error"] = "no picture within %d s" % a.start_wait
        ctx.close()
        return res
    page.wait_for_timeout(a.settle * 1000)               # past the start-up's own settling
    f0 = {v: (t, d) for v, t, d in page.evaluate(FRAMES)}
    page.evaluate("() => { __bench.on = true; const it = PYTV.audioLog.items();"
                  " __bench.t0 = it.length ? it[it.length - 1][0] : 0; }")   # the sync log's time
    mark = len(lines)
    page.wait_for_timeout(a.secs * 1000)
    f1 = page.evaluate(FRAMES)
    end = page.evaluate(END)
    ctx.close()

    tot = sum(t - f0.get(v, (0, 0))[0] for v, t, d in f1)
    drop = sum(d - f0.get(v, (0, 0))[1] for v, t, d in f1)
    raf = end["raf"]
    err = [abs(e) * 1000 for e in end["audio"]]
    log = lines[mark:]
    res.update({
        "fps_decoded": round(tot / a.secs, 1),
        "dropped_pct": round(100 * drop / tot, 1) if tot else None,
        "raf_p50_ms": round(pct(raf, 50), 1) if raf else None,
        "raf_p95_ms": round(pct(raf, 95), 1) if raf else None,
        "raf_over50": sum(1 for x in raf if x > 50),
        "longtask_ms_per_s": round(end["long"] / a.secs, 1),
        "sync_p50_ms": round(statistics.median(err), 1) if err else None,
        "sync_p95_ms": round(pct(err, 95), 1) if err else None,
        "stalls": sum(1 for x in log if " stalled " in x),
        "seeks": sum(1 for x in log if " seeking " in x),
        "steps": [x for x in log if "→" in x and ("stalls" in x or "slow" in x or "mid-clip" in x)][:6],
        "q_end": end["q"],
        "errors": errors[:3],
    })
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://127.0.0.1:8180", help="a running web_player")
    ap.add_argument("--ch", default="1", help="channel to play")
    ap.add_argument("--q", default="180,360,480,720,auto", help="picture sizes (or auto), comma-separated")
    ap.add_argument("--cpu", default="1,4", help="DevTools CPU slow-down factors, comma-separated")
    ap.add_argument("--net", default="none", choices=list(NET))
    ap.add_argument("--cores", type=int, help="the whole browser on this many cores")
    ap.add_argument("--quota", type=int, help="…at this %% CPU in all (100 = one core)")
    ap.add_argument("--secs", type=int, default=60, help="measured seconds per run")
    ap.add_argument("--settle", type=int, default=8, help="s after the first picture before measuring")
    ap.add_argument("--start-wait", type=int, default=40)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--json", help="write the results here")
    a = ap.parse_args()

    if (a.cores or a.quota) and not os.environ.get("PYTV_BENCH_SCOPED"):
        cmd = []
        if a.quota:
            cmd += ["systemd-run", "--user", "--scope", "-q", "-p", f"CPUQuota={a.quota}%"]
        if a.cores:
            cmd += ["taskset", "-c", ",".join(str(i) for i in range(a.cores))]
        if not all(shutil.which(c) for c in {cmd[0]}):
            sys.exit(f"{cmd[0]} not found")
        os.environ["PYTV_BENCH_SCOPED"] = "1"
        os.execvp(cmd[0], cmd + [sys.executable] + sys.argv)

    from playwright.sync_api import sync_playwright
    limit = ", ".join(x for x in (f"{a.cores} core(s)" if a.cores else "", f"{a.quota} % CPU" if a.quota else "") if x)
    print(f"{a.base} ch {a.ch}, {a.secs} s a run, line {a.net}" + (f", browser on {limit}" if limit else ""))
    hdr = f"{'q':>5} {'cpu':>4} {'start':>6} {'fps':>5} {'drop%':>6} {'raf50':>6} {'raf95':>6} {'>50ms':>6} {'long/s':>7} {'sync50':>7} {'sync95':>7} {'stall':>5} {'seek':>5}  q at end"
    print(hdr)
    out = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        for cpu in [float(x) for x in a.cpu.split(",")]:
            for q in a.q.split(","):
                r = run_one(b, a, q.strip(), cpu)
                out.append(r)
                f = lambda k, w, d=1: (f"{r[k]:.{d}f}" if isinstance(r.get(k), (int, float)) else "–").rjust(w)
                if "error" in r:
                    print(f"{q:>5} {cpu:>4g}  {r['error']}")
                    continue
                print(f"{q:>5} {cpu:>4g} {f('start_s', 6)} {f('fps_decoded', 5)} {f('dropped_pct', 6)} "
                      f"{f('raf_p50_ms', 6)} {f('raf_p95_ms', 6)} {f('raf_over50', 6, 0)} {f('longtask_ms_per_s', 7)} "
                      f"{f('sync_p50_ms', 7)} {f('sync_p95_ms', 7)} {f('stalls', 5, 0)} {f('seeks', 5, 0)}  {r['q_end']}")
                for s in r["steps"]:
                    print(f"{'':>12}{s[:100]}")
                for e in r["errors"]:
                    print(f"{'':>12}page error: {e[:100]}")
        b.close()
    print("fps = frames decoded a second, both players (the hidden one cues the next clip); "
          "raf = the frame loop's interval (16.7 = 60 Hz); long/s = main-thread long tasks; "
          "sync = |picture time − schedule| ms, settled")
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"args": vars(a), "runs": out}, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
