#!/usr/bin/env python3
"""
test_static_gl.py – the GPU static (static_gl.py) against the reference
renderer static_video.mp4 is made with (utilities/make_static.py's
StaticRenderer, numpy), look by look: brightness level and spread, the
histogram, the grain (neighbour correlation across and down), the
afterglow (frame-to-frame correlation), colour; the screen pass's
scan-lines and vignette; and that the one shader body compiles and draws
noise as GLSL ES 1.00 (WebGL 1, as a GLES 2 GPU) and ES 3.00 (WebGL 2) in
headless Chromium.

    python3 utilities/test_static_gl.py           # all
    python3 utilities/test_static_gl.py --no-webgl

Needs an OpenGL context (EGL; Mesa's llvmpipe will do) and, for the WebGL
part, playwright with Chromium.  Exit code 0 = all pass.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "utilities"))
fails = 0

LOOKS = {
    "default": {},
    "pal": {"standard": "pal"},
    "ntsc colour": {"standard": "ntsc", "chroma": 0.7},
    "afterglow": {"persist": 0.6},
    "coarse block": {"block": 8},
    "heavy blur": {"blur": 15, "standard": "pal"},
    "jitter + tear": {"jitter": 40, "tear": 0.3, "tear_shift": 200},
    "tinted, dim": {"tint": "#80ff60", "gain": 0.6, "flicker": [0.5, 1.5]},
    "all": {"standard": "pal", "blur": 9, "jitter": 20, "tear": 0.2, "tear_shift": 120,
            "persist": 0.4, "chroma": 0.5, "tint": "#ffe0c0", "gain": 1.2},
}
N = 24          # frames compared per look (after 6 to settle the afterglow)


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    fails += 0 if ok else 1
    print(f"  {'ok  ' if ok else 'FAIL'} {what}" + (f"  ({detail})" if detail else ""))


def stats(lum: list[np.ndarray], rgb: list[np.ndarray]) -> dict:
    L = np.stack(lum).astype(np.float64)
    C = np.stack(rgb).astype(np.float64)

    def corr(a, b):
        # per frame (each frame's own flicker level apart), averaged
        if a.ndim == 3:
            return float(np.mean([corr(x, y) for x, y in zip(a, b)]))
        a, b = a - a.mean(), b - b.mean()
        return float((a * b).sum() / np.sqrt((a * a).sum() * (b * b).sum()))
    hist = np.histogram(L, bins=32, range=(0, 256))[0] / L.size
    return {
        "mean": L.mean(), "std": L.std(), "hist": hist,
        "across": corr(L[:, :, :-1], L[:, :, 1:]),
        "down": corr(L[:, :-1, :], L[:, 1:, :]),
        "frames": float(np.mean([np.corrcoef(x.ravel(), y.ravel())[0, 1] for x, y in zip(L[:-1], L[1:])])),
        "rgb": C.reshape(-1, 3).mean(0),
        "colour": float(np.abs(C[..., 0] - C[..., 1]).mean() + np.abs(C[..., 2] - C[..., 1]).mean()),
    }


def compare(name: str, g, look: dict, screen=(640, 480)) -> None:
    lo, hi = look["flicker"]
    n = N if hi - lo < 0.3 else 8 * N         # a wide flicker: more frames for the averages
    import static_gl
    from make_static import StaticRenderer
    print(name)
    g.start(look, 0.0)
    fbo = g.ctx.simple_framebuffer(screen)
    lum, rgb = [], []
    for i in range(n + 6):
        g.draw(fbo, screen, i * 1.0)                 # a new frame each time
        if i >= 6:
            px = g.snow_pixels()
            lum.append(px[..., 3].astype(np.float32))
            rgb.append(px[..., :3].astype(np.float32))
    w, h = static_gl.raster(look, screen)
    ref_look = dict(look, scanlines=0.0, vignette=0.0)   # the raster only (screen pass apart)
    r = StaticRenderer(w, h, ref_look, seed=1)
    rl, rr = [], []
    for i in range(n + 6):
        c = r.frame()
        if i >= 6:
            rl.append(r.prev.copy())
            rr.append(np.clip(c, 0, 255))
    a, b = stats(lum, rgb), stats(rl, rr)
    check(f"raster {w}x{h}", lum[0].shape == (h, w))
    # each frame's flicker is random: the averages of n frames differ by chance
    # (both sides), by about this much
    spread_f = (hi - lo) / np.sqrt(12) / ((hi + lo) / 2) * np.sqrt(2 / n)
    check("brightness level", abs(a["mean"] - b["mean"]) < max(2.0, (0.02 + 3 * spread_f) * b["mean"]),
          f"{a['mean']:.1f} vs {b['mean']:.1f}")
    check("brightness spread", abs(a["std"] - b["std"]) < max(2.0, 0.03 * b["std"]),
          f"{a['std']:.1f} vs {b['std']:.1f}")
    hd = float(np.abs(a["hist"] - b["hist"]).sum())
    check("histogram", hd < 0.06, f"L1 {hd:.3f}")
    for k, what in (("across", "grain across"), ("down", "grain down"), ("frames", "afterglow")):
        check(what, abs(a[k] - b[k]) < 0.03, f"corr {a[k]:.3f} vs {b[k]:.3f}")
    d = np.abs(a["rgb"] - b["rgb"]).max()
    check("colour level (R, G, B)", d < max(2.5, 0.025 * b["rgb"].max()),
          f"{np.round(a['rgb'], 1).tolist()} vs {np.round(b['rgb'], 1).tolist()}")
    check("colour speckle", abs(a["colour"] - b["colour"]) < max(1.0, 0.05 * b["colour"]),
          f"{a['colour']:.1f} vs {b['colour']:.1f}")
    fbo.release()


def screen_pass(g) -> None:
    from channel_manager import normalize_transition
    print("screen pass (1920x1080: scan-lines 0.5, vignette 0.6)")
    look = normalize_transition({"scanlines": 0.5, "vignette": 0.6, "persist": 0, "jitter": 0, "tear": 0})
    W, H = 1920, 1080
    fbo = g.ctx.simple_framebuffer((W, H))
    g.start(look, 0.0)
    acc = np.zeros((H, W), np.float64)
    for i in range(8):
        g.draw(fbo, (W, H), float(i))
        acc += np.frombuffer(fbo.read(components=3), np.uint8).reshape(H, W, 3).mean(2)
    img = acc[::-1] / 8                               # top row first
    mid = img[H // 2 - 100:H // 2 + 100, W // 2 - 100:W // 2 + 100]
    ratio = mid[1::2].mean() / mid[0::2].mean()       # rows from the top: odd ones dark
    check("every other row darker by the scan-line amount", abs(ratio - 0.5) < 0.03, f"{ratio:.3f}")
    corner = img[:60, :60].mean() / mid.mean()
    check("corners darker by the vignette", abs(corner - 0.4) < 0.05, f"{corner:.3f} (0.4 wanted)")
    fbo.release()


WEBGL = """async ({vert, frag, screen, gl2}) => {
  const c = document.createElement('canvas');
  const gl = c.getContext(gl2 ? 'webgl2' : 'webgl');
  if (!gl) return {error: 'no ' + (gl2 ? 'WebGL 2' : 'WebGL')};
  const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o);
    return gl.getShaderParameter(o, gl.COMPILE_STATUS) ? [o, ''] : [null, gl.getShaderInfoLog(o)]; };
  const out = {};
  for (const [name, f] of [['snow', frag], ['screen', screen]]) {
    const [v, ve] = sh(gl.VERTEX_SHADER, vert), [fs, fe] = sh(gl.FRAGMENT_SHADER, f);
    if (!v || !fs) { out[name] = 'compile: ' + (ve || fe); continue; }
    const p = gl.createProgram(); gl.attachShader(p, v); gl.attachShader(p, fs); gl.linkProgram(p);
    out[name] = gl.getProgramParameter(p, gl.LINK_STATUS) ? 'ok' : 'link: ' + gl.getProgramInfoLog(p);
    if (name !== 'snow' || out[name] !== 'ok') continue;
    // draw a 384x288 raster of plain noise, read it back
    const W = 384, H = 288;
    const tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, W, H, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    const fb = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
    gl.viewport(0, 0, W, H); gl.useProgram(p);
    const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 1, 0, 0, 1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(p, 'in_pos'); gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    const U = (n) => gl.getUniformLocation(p, n);
    gl.uniform2f(U('u_size'), W, H); gl.uniform3f(U('u_seed'), 123.4, 56.7, 89.1);
    gl.uniform1f(U('u_f'), 1.0); gl.uniform1f(U('u_jit'), 0); gl.uniform3f(U('u_band'), -1, 0, 0);
    gl.uniform1f(U('u_ntap'), 0); gl.uniform1f(U('u_persist'), 0); gl.uniform3f(U('u_tint'), 1, 1, 1);
    gl.uniform1f(U('u_kc'), 0); gl.uniform1i(U('u_prev'), 0);
    gl.bindTexture(gl.TEXTURE_2D, null);   // not read while drawn into
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    const px = new Uint8Array(W * H * 4); gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, px);
    let s = 0, s2 = 0, ac = 0; const n = W * H;
    for (let i = 0; i < n; i++) { const v = px[i * 4 + 3]; s += v; s2 += v * v; }
    const m = s / n, sd = Math.sqrt(s2 / n - m * m);
    for (let i = 0; i < n - 1; i++) ac += (px[i * 4 + 3] - m) * (px[i * 4 + 7] - m);
    out.noise = {mean: m, std: sd, across: ac / (n - 1) / (sd * sd),
                 precision: gl.getShaderPrecisionFormat(gl.FRAGMENT_SHADER, gl.HIGH_FLOAT).precision};
  }
  return out;
}"""


def webgl() -> None:
    import static_gl
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        page = b.new_page()
        for gl2, dialect, what in ((False, "es100", "GLSL ES 1.00 (WebGL 1 = a GLES 2 GPU)"),
                                   (True, "es300", "GLSL ES 3.00 (WebGL 2)")):
            vh, fh = static_gl.HEADERS[dialect]
            r = page.evaluate(WEBGL, {"vert": vh + static_gl.VERT, "frag": fh + static_gl.SNOW,
                                      "screen": fh + static_gl.SCREEN, "gl2": gl2})
            print(what)
            if "error" in r:
                check("a context", False, r["error"])
                continue
            check("snow shader compiles and links", r.get("snow") == "ok", r.get("snow", "")[:200])
            check("screen shader compiles and links", r.get("screen") == "ok", r.get("screen", "")[:200])
            n = r.get("noise")
            if n:
                # uniform bytes 0..255: mean 127.5, spread 73.9, no grain
                check("draws plain noise", abs(n["mean"] - 127.5) < 1.5 and abs(n["std"] - 73.9) < 1.5
                      and abs(n["across"]) < 0.02,
                      f"mean {n['mean']:.1f}, spread {n['std']:.1f}, corr {n['across']:.3f}; "
                      f"highp {n['precision']} bits")
        b.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-webgl", action="store_true")
    a = ap.parse_args()
    import moderngl
    import static_gl
    from channel_manager import normalize_transition
    import random
    random.seed(1)                                   # the shader's frame seeds: the same each run
    ctx = moderngl.create_standalone_context(backend="egl")
    print(f"GL: {ctx.info['GL_RENDERER']}")
    g = static_gl.GpuStatic.create(ctx)
    check("the GPU static is created (GL 3.3 shaders)", g is not None)
    if g is None:
        return 1
    for name, over in LOOKS.items():
        compare(name, g, normalize_transition(over))
    screen_pass(g)
    if not a.no_webgl:
        webgl()
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
