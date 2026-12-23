# =========  static_gl.py  =========
"""
The change-over's snow drawn on the GPU, as web/static.js draws it in the
browser and utilities/make_static.py renders it for static_video.mp4: noise
on an SD raster (the standard's lines), vertical blur, rows rolled (jitter),
a torn band, flicker × gain, afterglow, tint, colour speckle; scan-lines and
vignette on the screen.  Nothing to decode or load: a channel change starts
it at once, and every burst is new noise.

One fragment-shader body in the oldest GLSL (ES 1.00 / 1.20: float maths
only, no integer bit operations), with a short header per driver – GL 3.3,
GLES 3 (moderngl, now) and GLES 2 / GL 2.1 (a legacy renderer, later)
compile the same text.  If it doesn't compile here, GpuStatic.create()
returns None and the player plays static_video.mp4 as before.

API
• GpuStatic.create(ctx) → GpuStatic | None
• start(look, now)      a burst in this look (channel_manager.normalize_transition)
• draw(fbo, size, now)  draw the snow full-screen (new noise at the standard's rate)
"""
from __future__ import annotations

import random

import numpy as np

# per TV standard, as web/static.js / make_static.py: raster lines, frames a second
STANDARDS = {"": (240, 30.0), "pal": (288, 25.0), "ntsc": (240, 30000 / 1001)}
MAX_TAPS = 9          # vertical blur taps (15 px at 288 lines is 5)

# ── one body, a header per dialect ─────────────────────────────────────────
# macros: VARYING (in / varying), TEX (texture / texture2D), FRAG (the output)
HEADERS = {
    "gl330": ("#version 330 core\n#define ATTR in\n#define VARYING out\n",
              "#version 330 core\n#define VARYING in\n#define TEX texture\n"
              "out vec4 f_color;\n#define FRAG f_color\n"),
    "es300": ("#version 300 es\n#define ATTR in\n#define VARYING out\n",
              "#version 300 es\nprecision highp float;\n#define VARYING in\n#define TEX texture\n"
              "out vec4 f_color;\n#define FRAG f_color\n"),
    "es100": ("#version 100\n#define ATTR attribute\n#define VARYING varying\n",
              "#version 100\n#ifdef GL_FRAGMENT_PRECISION_HIGH\nprecision highp float;\n#else\n"
              "precision mediump float;\n#endif\n#define VARYING varying\n#define TEX texture2D\n"
              "#define FRAG gl_FragColor\n"),
    "gl120": ("#version 120\n#define ATTR attribute\n#define VARYING varying\n",
              "#version 120\n#define VARYING varying\n#define TEX texture2D\n#define FRAG gl_FragColor\n"),
}

VERT = """
ATTR vec2 in_pos;               // unit quad 0..1
VARYING vec2 v_uv;
void main() {
    v_uv = in_pos;
    gl_Position = vec4(in_pos * 2.0 - 1.0, 0.0, 1.0);
}
"""

# the snow on the raster: one texel a raster pixel; .rgb the colour, .a the
# brightness before tint (for the next frame's afterglow)
SNOW = """
VARYING vec2 v_uv;
uniform vec2 u_size;            // raster w, h
uniform vec3 u_seed;            // this frame's: noise, rows, colour
uniform float u_f;              // flicker x gain
uniform float u_jit;            // row jitter, raster px
uniform vec3 u_band;            // torn band: first row, rows, shift
uniform float u_tap[%(T)d];      // blur: row offsets
uniform float u_wt[%(T)d];       //       and weights
uniform float u_ntap;
uniform float u_persist;
uniform sampler2D u_prev;
uniform vec3 u_tint;            // 0..1
uniform float u_kc;             // colour speckle: chroma * 0.5 / 128

// a hash of a lattice point, 0..1 (float maths only: Dave Hoskins' hash13)
float hash13(vec3 p) {
    p = fract(p * 0.1031);
    p += dot(p, p.zyx + 31.32);
    return fract((p.x + p.y) * p.z);
}
float byte(vec3 p) { return floor(hash13(p) * 256.0); }       // 0..255

void main() {
    float x = floor(gl_FragCoord.x), y = floor(gl_FragCoord.y);
    float w = u_size.x, h = u_size.y;
    // the row rolled: jitter, and the torn band's shift
    float s = 0.0;
    if (u_jit > 0.0) s = floor(hash13(vec3(y, 7.0, u_seed.y)) * (2.0 * u_jit + 1.0)) - u_jit;
    if (y >= u_band.x && y < u_band.x + u_band.y) s += u_band.z;
    float sx = mod(x - s, w);
    // noise, smeared down the rows
    float v = 0.0;
    if (u_ntap < 0.5) {
        v = byte(vec3(sx, y, u_seed.x));
    } else {
        for (int i = 0; i < %(T)d; i++) {
            if (float(i) >= u_ntap) break;
            v += u_wt[i] * byte(vec3(sx, mod(y + u_tap[i], h), u_seed.x));
        }
    }
    v = min(v * u_f, 255.0);
    if (u_persist > 0.0) {
        float p = TEX(u_prev, (vec2(x, y) + 0.5) / u_size).a * 255.0;
        v = v * (1.0 - u_persist) + p * u_persist;
    }
    vec3 rgb = v * u_tint;
    if (u_kc > 0.0) {
        float ci = floor(sx / 4.0);
        float q = v * u_kc;
        float U = (byte(vec3(ci, y, u_seed.z)) - 128.0) * q;
        float V = (byte(vec3(ci, y, u_seed.z + 101.0)) - 128.0) * q;
        rgb = clamp(rgb + vec3(1.14 * V, -0.395 * U - 0.581 * V, 2.032 * U), 0.0, 255.0);
    }
    FRAG = vec4(rgb / 255.0, v / 255.0);
}
""" % {"T": MAX_TAPS}

# the raster on the screen: scaled (linear), scan-lines every other row of a
# 1080-line screen, vignette – as the browser's overlay
SCREEN = """
VARYING vec2 v_uv;
uniform sampler2D u_snow;
uniform vec2 u_screen;          // px
uniform float u_scan;           // darkness of a scan-line 0..1
uniform float u_vig;
uniform float u_mix;            // over what is drawn already: 1 all snow
void main() {
    vec3 c = TEX(u_snow, v_uv).rgb;
    float period = max(2.0, 2.0 * u_screen.y / 1080.0);
    float row = floor((1.0 - v_uv.y) * u_screen.y) + 0.5; // from the top
    if (u_scan > 0.0 && mod(row, period) >= period * 0.5) c *= 1.0 - u_scan;
    if (u_vig > 0.0) {
        vec2 d = v_uv * 2.0 - 1.0;
        c *= 1.0 - u_vig * clamp(length(d), 0.0, 1.0);
    }
    FRAG = vec4(c, u_mix);
}
"""


def blur_taps(blur_px: float, rows: int) -> list[tuple[int, float]]:
    """Fractional vertical box blur in raster rows (make_static.py's)."""
    width = min(float(rows), max(0.0, float(blur_px)) * rows / 1080.0)
    if width <= 1.0:
        return []
    half = width / 2.0
    max_d = int(np.floor(half + 0.5))
    taps, total = [], 0.0
    for d in range(-max_d, max_d + 1):
        ov = min(half, d + 0.5) - max(-half, d - 0.5)
        if ov > 1e-9:
            taps.append((d, ov))
            total += ov
    return [] if len(taps) <= 1 else [(d, wt / total) for d, wt in taps][:MAX_TAPS]


def raster(look: dict, screen: tuple[int, int]) -> tuple[int, int]:
    """The raster web/static.js draws on this screen: the standard's lines
    (fewer for a coarse block), as wide as the screen's shape."""
    sw, sh = max(1, screen[0]), max(1, screen[1])
    rows = min(float(sh), float(STANDARDS.get(look.get("standard", ""), STANDARDS[""])[0]),
               1080.0 / max(1, int(look.get("block", 1))))
    return max(1, round(rows * sw / sh)), max(1, round(rows))


class GpuStatic:
    def __init__(self, ctx, dialect: str):
        import moderngl
        self._mgl = moderngl
        self.ctx = ctx
        vh, fh = HEADERS[dialect]
        self.p_snow = ctx.program(vertex_shader=vh + VERT, fragment_shader=fh + SNOW)
        self.p_screen = ctx.program(vertex_shader=vh + VERT, fragment_shader=fh + SCREEN)
        quad = np.array([0, 0, 1, 0, 0, 1, 1, 1], dtype="f4")
        self._vbo = ctx.buffer(quad.tobytes())
        self._va_snow = ctx.vertex_array(self.p_snow, [(self._vbo, "2f", "in_pos")])
        self._va_screen = ctx.vertex_array(self.p_screen, [(self._vbo, "2f", "in_pos")])
        self.look: dict | None = None
        self._tex: list = []
        self._fbo: list = []
        self._cur = 0
        self._size = (0, 0)
        self._next = 0.0
        self._first = True

    @classmethod
    def create(cls, ctx, gles: bool = False):
        """The GPU static, or None where its shaders don't compile (the
        player then plays static_video.mp4)."""
        if ctx is None:
            return None
        try:
            return cls(ctx, "es300" if gles else "gl330")
        except Exception as e:                  # a driver without what it needs
            print(f"Static: drawn snow unavailable ({str(e).strip()[:200]}); playing the static video")
            return None

    # ── a burst ───────────────────────────────────────────────────────
    def start(self, look: dict, now: float) -> None:
        self.look = look
        self._next = now
        self._first = True
        self._size = (0, 0)                     # sized at the first draw

    def _sync_size(self, screen) -> None:
        size = raster(self.look, screen)
        if size == self._size:
            return
        for t in self._tex + self._fbo:
            t.release()
        self._tex = [self.ctx.texture(size, 4) for _ in range(2)]
        for t in self._tex:
            t.filter = (self._mgl.LINEAR, self._mgl.LINEAR)
            t.repeat_x = t.repeat_y = False
        self._fbo = [self.ctx.framebuffer(color_attachments=[t]) for t in self._tex]
        self._size = size
        self._first = True

    def frame_due(self, now: float) -> bool:
        return self.look is not None and now >= self._next

    def _snow(self, now: float) -> None:
        """One new frame of noise into the next texture."""
        L, (w, h) = self.look, self._size
        fps = STANDARDS.get(L.get("standard", ""), STANDARDS[""])[1]
        self._next = max(self._next + 1.0 / fps, now - 0.5 / fps)
        scale = h / 1080.0
        p = self.p_snow
        p["u_size"].value = (float(w), float(h))
        p["u_seed"].value = tuple(random.uniform(0.0, 500.0) for _ in range(3))
        lo, hi = L["flicker"]
        p["u_f"].value = random.uniform(lo, hi) * float(L["gain"])
        p["u_jit"].value = float(round(L["jitter"] * scale))
        band = int(h * L["tear"]) if L["tear"] > 0 else 0      # as make_static.py
        band = max(1, min(h, band)) if band else 0
        y0 = random.randint(0, h - band) if band else -1
        ts = int(round(L["tear_shift"] * scale))
        p["u_band"].value = (float(y0), float(band), float(random.randint(-ts, ts)) if band and ts else 0.0)
        taps = blur_taps(L["blur"], h)
        p["u_tap"].value = [float(d) for d, _ in taps] + [0.0] * (MAX_TAPS - len(taps))
        p["u_wt"].value = [wt for _, wt in taps] + [0.0] * (MAX_TAPS - len(taps))
        p["u_ntap"].value = float(len(taps))
        p["u_persist"].value = 0.0 if self._first else float(L["persist"])
        n = int(L["tint"][1:], 16)
        p["u_tint"].value = ((n >> 16 & 255) / 255.0, (n >> 8 & 255) / 255.0, (n & 255) / 255.0)
        p["u_kc"].value = float(L.get("chroma", 0.0)) * 0.5 / 128.0
        p["u_prev"].value = 0
        prev, nxt = self._cur, 1 - self._cur
        self._tex[prev].use(0)
        self._fbo[nxt].use()
        self.ctx.disable(self._mgl.BLEND)       # .a is the brightness, not a blend
        self._va_snow.render(self._mgl.TRIANGLE_STRIP)
        self.ctx.enable(self._mgl.BLEND)
        self._cur = nxt
        self._first = False

    def draw(self, fbo, screen: tuple[int, int], now: float, mix: float = 1.0,
             view=None) -> bool:
        """Draw the snow full-screen into *fbo* (the display's); new noise
        when one is due; *mix*: over what is drawn there (a station coming
        through it).  Returns True when the noise changed."""
        if self.look is None:
            return False
        self._sync_size(screen)
        new = self._first or now >= self._next
        if new:
            self._snow(now)
        fbo.use()
        self.ctx.viewport = view or (0, 0, *screen)     # the display's screen in its window
        p = self.p_screen
        p["u_snow"].value = 0
        p["u_screen"].value = (float(screen[0]), float(screen[1]))
        p["u_scan"].value = float(self.look["scanlines"])
        p["u_vig"].value = float(self.look["vignette"])
        p["u_mix"].value = max(0.0, min(1.0, float(mix)))
        self._tex[self._cur].use(0)
        self._va_screen.render(self._mgl.TRIANGLE_STRIP)
        return new

    def snow_pixels(self) -> np.ndarray:
        """The current raster frame, (h, w, 4) uint8 (tests)."""
        w, h = self._size
        return np.frombuffer(self._tex[self._cur].read(), np.uint8).reshape(h, w, 4)

    def stop(self) -> None:
        self.look = None
