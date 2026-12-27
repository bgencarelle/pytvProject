"""
display.py – GLFW window + ModernGL drawing (no pygame).

The same display stack as videoInterleaving: GLFW opens the window and
handles the keyboard, ModernGL draws.  Video frames arrive from GStreamer at
their native size, usually as I420 (the decoder's own output, so no CPU
colour conversion), are uploaded as three small textures and converted to
RGB and scaled / letter-boxed by the GPU.  Text (overlays, pause card) is
drawn with Pillow into small cached textures.

Context: desktop OpenGL 3.3 core first (macOS, PCs), then OpenGL ES 3.x over
EGL (Raspberry Pi 4/5 and other Mesa boards); where neither opens, OpenGL ES
2.0 or OpenGL 2.1 (a Raspberry Pi 3, old PCs), drawn through legacy_gl.py.

Headless (config.HEADLESS): an off-screen ModernGL context (EGL) with a
framebuffer of WINDOWED_SIZE, so servers / CI run the real drawing code.
If no GL is available at all it falls back to a display that draws nothing.
"""
from __future__ import annotations
import re

import os
import sys
import time
from collections import OrderedDict, deque

import numpy as np

import config
import legacy_gl

try:
    import glfw
except ImportError:                     # headless servers may lack it
    glfw = None
import moderngl

import gi
gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo


# ── shaders ───────────────────────────────────────────────────────────────
_VERT = """
in vec2 in_pos;                 // unit quad, 0..1, y down
uniform vec4 u_rect;            // x0, y0, x1, y1 in NDC
out vec2 v_uv;
void main() {
    v_uv = in_pos;
    gl_Position = vec4(mix(u_rect.xy, u_rect.zw, in_pos), 0.0, 1.0);
}
"""

_FRAG_RGBA = """
in vec2 v_uv;
uniform sampler2D u_tex;
uniform float u_xscale;         // width / row length (texture padding)
uniform float u_alpha;
out vec4 f_color;
void main() {
    vec4 c = texture(u_tex, vec2(v_uv.x * u_xscale, v_uv.y));
    f_color = vec4(c.rgb, c.a * u_alpha);
}
"""

_FRAG_YUV = """
in vec2 v_uv;
uniform sampler2D u_y;
uniform sampler2D u_u;
uniform sampler2D u_v;
uniform vec3 u_xscale;          // per plane: width / row length
uniform mat3 u_mat;             // YCbCr -> RGB (column-major)
uniform vec3 u_off;             // subtracted before u_mat (range offsets)
// a receiver tuning in (tuning_model.py): roll (of the height), colour 0..1,
// gain, tear 0..1, and the tear's phase – (0, 1, 1, 0, 0): as it is
uniform vec4 u_tune;
uniform float u_tphase;
out vec4 f_color;
void main() {
    vec2 uv = v_uv;
    float bar = 1.0;
    if (u_tune.x != 0.0) {                       // rolling: the field's blanking shows as a bar
        float y = fract(uv.y + u_tune.x);
        uv.y = y;
        bar = smoothstep(0.0, 0.012, y) * (1.0 - smoothstep(0.918, 0.93, y));   // 7 %: blanking
    }
    if (u_tune.w > 0.0)                          // line sync lost: the lines slide, bend
        uv.x = fract(uv.x + u_tune.w * (0.18 * sin(6.2832 * (uv.y * 1.5 + u_tphase))
                                        + 0.35 * fract(uv.y * 3.0 + u_tphase)));
    vec3 yuv = vec3(texture(u_y, vec2(uv.x * u_xscale.x, uv.y)).r,
                    texture(u_u, vec2(uv.x * u_xscale.y, uv.y)).r,
                    texture(u_v, vec2(uv.x * u_xscale.z, uv.y)).r);
    vec3 c = clamp(u_mat * (yuv - u_off), 0.0, 1.0);
    float l = dot(c, vec3(0.299, 0.587, 0.114));
    c = mix(vec3(l), c, u_tune.y) * u_tune.z * bar;  // the colour killer, the AGC
    f_color = vec4(clamp(c, 0.0, 1.0), 1.0);
}
"""


def _yuv_matrix(kr: float, kb: float, full_range: bool):
    """YCbCr→RGB matrix (column-major for GLSL) and offsets."""
    kg = 1.0 - kr - kb
    if full_range:
        ys, cs, off = 1.0, 1.0, (0.0, 128 / 255, 128 / 255)
    else:
        ys, cs, off = 255 / 219, 255 / 224, (16 / 255, 128 / 255, 128 / 255)
    m = np.array([
        [ys, 0.0,                         2 * (1 - kr) * cs],
        [ys, -2 * kb * (1 - kb) / kg * cs, -2 * kr * (1 - kr) / kg * cs],
        [ys, 2 * (1 - kb) * cs,           0.0],
    ], dtype="f4")
    return tuple(m.T.flatten()), off


_BT709 = (0.2126, 0.0722)
_BT601 = (0.299, 0.114)


# Desktop GL 3.3 core first, then GLES 3.1 / 3.0 (Raspberry Pi 4/5, Mesa boards)
_CONTEXT_ATTEMPTS = [("gl", 3, 3), ("es", 3, 1), ("es", 3, 0)]
# … and then the old ones (legacy_gl.py).  PYTV_OLD_GL=es or gl: only that
# one, to try it on a machine that has better
_OLD_ATTEMPTS = [("es", 2, 0), ("gl", 2, 1)]


# ── font lookup (Pillow) ──────────────────────────────────────────────────
_FONT_CANDIDATES = [
    "/System/Library/Fonts/Menlo.ttc",                         # macOS
    "/System/Library/Fonts/Monaco.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",     # Debian / Pi OS
    "/usr/share/fonts/TTF/DejaVuSansMono.ttf",                 # Arch
    "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono.ttf",  # Fedora
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeMono.ttf",
    "C:/Windows/Fonts/consola.ttf",
]
_font_path: str | None | bool = False
_fonts: dict[int, object] = {}


def get_font(size: int):
    """A monospace Pillow font of *size* px (cached)."""
    global _font_path
    from PIL import ImageFont
    f = _fonts.get(size)
    if f is not None:
        return f
    if _font_path is False:
        _font_path = None
        import os, shutil, subprocess
        for p in _FONT_CANDIDATES:
            if os.path.exists(p):
                _font_path = p
                break
        if _font_path is None and shutil.which("fc-match"):
            try:
                out = subprocess.run(["fc-match", "-f", "%{file}", "monospace"],
                                     capture_output=True, text=True, timeout=5)
                if out.returncode == 0 and os.path.exists(out.stdout.strip()):
                    _font_path = out.stdout.strip()
            except Exception:
                pass
    try:
        f = ImageFont.truetype(_font_path, size) if _font_path \
            else ImageFont.load_default(size)
    except Exception:
        f = ImageFont.load_default()
    _fonts[size] = f
    return f


def line_height(font) -> int:
    a, d = font.getmetrics()
    return a + d


def text_image(lines, font, color, bg=(0, 0, 0, 180), pad=(0, 0),
               line_gap: int = 0, width: int | None = None, center=False):
    """Render *lines* (str or list) to an RGBA Pillow image."""
    from PIL import Image, ImageDraw
    if isinstance(lines, str):
        lines = [lines]
    lh = line_height(font) + line_gap
    widths = [int(font.getlength(t)) for t in lines]
    w = width if width is not None else (max(widths, default=0) + 2 * pad[0])
    h = len(lines) * lh + 2 * pad[1]
    img = Image.new("RGBA", (max(1, w), max(1, h)), bg)
    d = ImageDraw.Draw(img)
    y = pad[1]
    for t, tw in zip(lines, widths):
        x = (w - tw) // 2 if center else pad[0]
        d.text((x, y), t, font=font, fill=color)
        y += lh
    return img


# ── display ───────────────────────────────────────────────────────────────
class Display:
    """
    begin()                       start a frame (clears to black)
    draw_video(sample)            the current frame, letter-boxed
    draw_image(key, make, x, y)   a cached RGBA image at pixel (x, y)
    present()                     show it
    size                          drawable size in pixels
    keys()                        key names pressed since last call
    """

    def __init__(self, fullscreen: bool, windowed_size, headless: bool = False):
        self.window = None
        self.headless = headless
        self.fullscreen = fullscreen
        self.windowed_size = tuple(windowed_size)
        self._keys: list[str] = []
        self.closed = False
        self._fbo = None
        self.aspect = None              # the screen's shape (W/H); None: the whole window
        self.fit = "contain"            # the video in it: "contain" | "cover"
        self._images: "OrderedDict[object, tuple]" = OrderedDict()

        if headless:
            self.ctx = self._offscreen_context()
        else:
            self.ctx = self._window_context()
        self.legacy = isinstance(self.ctx, legacy_gl.Context)   # old graphics: the static comes from its video
        self.gles = self.ctx is not None and "OpenGL ES" in self.ctx.info.get("GL_VERSION", "")
        if self.ctx is not None:
            self._init_gl()
        self._resize()

    # ── context creation ─────────────────────────────────────────────
    def _offscreen_context(self):
        w, h = self.windowed_size
        if not getattr(config, "HEADLESS_GL", True):
            return None                     # nothing drawn (cheapest)
        for kw in ({"backend": "egl"}, {}):
            try:
                ctx = moderngl.create_standalone_context(**kw)
                self._fbo = ctx.simple_framebuffer((w, h))
                self._fbo.use()
                return ctx
            except Exception:
                continue
        print("Display: no OpenGL available; headless frames are not drawn.")
        return None

    def _window_context(self):
        if glfw is None:
            raise RuntimeError("the 'glfw' module is missing (pip install glfw)")
        if not glfw.init():
            raise RuntimeError("GLFW could not initialise (no display?)")
        macos = sys.platform == "darwin"
        win = None
        only = os.environ.get("PYTV_OLD_GL", "")
        attempts = [a for a in _OLD_ATTEMPTS if a[0] == only] or _CONTEXT_ATTEMPTS + _OLD_ATTEMPTS
        for api, major, minor in attempts:
            glfw.default_window_hints()
            glfw.window_hint(glfw.AUTO_ICONIFY, glfw.FALSE)
            if api == "gl":
                glfw.window_hint(glfw.CLIENT_API, glfw.OPENGL_API)
                if major >= 3:
                    glfw.window_hint(glfw.OPENGL_PROFILE, glfw.OPENGL_CORE_PROFILE)
                if macos and major >= 3:
                    glfw.window_hint(glfw.OPENGL_FORWARD_COMPAT, glfw.TRUE)
            else:
                if macos:
                    continue
                glfw.window_hint(glfw.CLIENT_API, glfw.OPENGL_ES_API)
                glfw.window_hint(glfw.CONTEXT_CREATION_API, glfw.EGL_CONTEXT_API)
            glfw.window_hint(glfw.CONTEXT_VERSION_MAJOR, major)
            glfw.window_hint(glfw.CONTEXT_VERSION_MINOR, minor)
            win = self._create_window()
            if win:
                break
        if not win:
            glfw.terminate()
            raise RuntimeError("could not create an OpenGL window (3.3, ES 3, ES 2 or 2.1)")
        self.window = win
        glfw.make_context_current(win)
        glfw.swap_interval(1 if getattr(config, "VSYNC", True) else 0)
        glfw.set_input_mode(win, glfw.CURSOR, glfw.CURSOR_HIDDEN)
        glfw.set_key_callback(win, self._on_key)
        glfw.set_window_close_callback(win, lambda _w: self._keys.append("quit"))
        if major < 3:
            print(f"Display: old graphics (OpenGL {'ES ' if api == 'es' else ''}{major}.{minor})", flush=True)
            return legacy_gl.Context(glfw.get_proc_address)
        return moderngl.create_context(require=330 if api == "gl" else 300)

    def _create_window(self):
        if self.fullscreen:
            mon = glfw.get_primary_monitor()
            mode = glfw.get_video_mode(mon) if mon else None
            if mon and mode:
                # the monitor's current mode: never changes the resolution
                return glfw.create_window(mode.size.width, mode.size.height,
                                          "PyTV", mon, None)
        w, h = self.windowed_size
        return glfw.create_window(w, h, "PyTV", None, None)

    def toggle_fullscreen(self) -> None:
        if not self.window:
            return
        self.fullscreen = not self.fullscreen
        if self.fullscreen:
            mon = glfw.get_primary_monitor()
            mode = glfw.get_video_mode(mon)
            glfw.set_window_monitor(self.window, mon, 0, 0, mode.size.width,
                                    mode.size.height, mode.refresh_rate)
        else:
            w, h = self.windowed_size
            glfw.set_window_monitor(self.window, None, 100, 100, w, h, 0)
        glfw.set_input_mode(self.window, glfw.CURSOR, glfw.CURSOR_HIDDEN)
        self._resize()

    # ── input ────────────────────────────────────────────────────────
    _KEYNAMES = None

    def _on_key(self, _win, key, _scancode, action, _mods):
        if action != glfw.PRESS:
            return
        if Display._KEYNAMES is None:
            Display._KEYNAMES = {
                glfw.KEY_ESCAPE: "escape", glfw.KEY_SPACE: "space",
                glfw.KEY_LEFT: "left", glfw.KEY_RIGHT: "right",
                glfw.KEY_UP: "up", glfw.KEY_DOWN: "down",
                glfw.KEY_EQUAL: "equal", glfw.KEY_KP_ADD: "plus",
                glfw.KEY_MINUS: "minus", glfw.KEY_KP_SUBTRACT: "minus",
            }
        name = Display._KEYNAMES.get(key)
        if name is None and (glfw.KEY_A <= key <= glfw.KEY_Z):
            name = chr(ord("a") + key - glfw.KEY_A)
        if name is None and (glfw.KEY_0 <= key <= glfw.KEY_9):
            name = chr(ord("0") + key - glfw.KEY_0)
        if name:
            self._keys.append(name)

    def keys(self) -> list[str]:
        if self.window:
            glfw.poll_events()
            self._resize_if_changed()
        k, self._keys = self._keys, []
        return k

    # ── GL setup ─────────────────────────────────────────────────────
    def _program(self, frag):
        if self.legacy:
            return self.ctx.program(vertex_shader=legacy_gl.old_glsl(_VERT, True, self.gles),
                                    fragment_shader=legacy_gl.old_glsl(frag, False, self.gles))
        head = ("#version 300 es\nprecision mediump float;\n" if self.gles
                else "#version 330 core\n")
        return self.ctx.program(vertex_shader=head + _VERT,
                                fragment_shader=head + frag)

    def _init_gl(self):
        ctx = self.ctx
        quad = np.array([0, 0, 1, 0, 0, 1, 1, 1], dtype="f4")
        self._vbo = ctx.buffer(quad.tobytes())
        self._p_rgba = self._program(_FRAG_RGBA)
        self._p_yuv = self._program(_FRAG_YUV)
        self._p_yuv["u_y"] = 0
        self._p_yuv["u_u"] = 1
        self._p_yuv["u_v"] = 2
        self._vao_rgba = ctx.vertex_array(self._p_rgba, [(self._vbo, "2f", "in_pos")])
        self._vao_yuv = ctx.vertex_array(self._p_yuv, [(self._vbo, "2f", "in_pos")])
        self.set_tune()
        self._vtex: dict[str, moderngl.Texture] = {}
        self._vfmt = None                 # the uploaded frame: (sample, info, format)
        self._vkey = None
        ctx.enable(moderngl.BLEND)
        ctx.blend_func = moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA

    def _resize(self):
        if self.window:
            self.full = tuple(glfw.get_framebuffer_size(self.window))
        else:
            self.full = tuple(self.windowed_size)
        fw, fh = self.full
        w, h = fw, fh
        if self.aspect and fw > 0 and fh > 0:      # as the browser's #screen.shaped
            w = min(fw, round(fh * self.aspect))
            h = min(fh, round(fw / self.aspect))
        self.size = (max(1, w), max(1, h))
        # GL's origin is bottom-left; the screen centred, black around it
        self.view = ((fw - self.size[0]) // 2, (fh - self.size[1]) // 2, *self.size)
        if self.ctx is not None:
            self.framebuffer().use()
            self.ctx.viewport = self.view

    def set_shape(self, screen: dict) -> None:
        """The site's screen shape (channel_manager.normalize_screen): every
        thing is drawn inside it, black around it, as the browser player."""
        m = re.match(r"^\s*([\d.]+)\s*[:/x]\s*([\d.]+)\s*$", str((screen or {}).get("aspect", "")))
        a = float(m.group(1)) / float(m.group(2)) if m and float(m.group(2)) > 0 else None
        fit = "cover" if (screen or {}).get("fit") == "cover" else "contain"
        if (a, fit) != (self.aspect, self.fit):
            self.aspect, self.fit = a, fit
            self._resize()

    def _resize_if_changed(self):
        if tuple(glfw.get_framebuffer_size(self.window)) != self.full:
            self._resize()

    # ── drawing ──────────────────────────────────────────────────────
    def _rect(self, x, y, w, h):
        """Pixel rect (top-left origin) → NDC x0, y0, x1, y1."""
        sw, sh = self.size
        return (2 * x / sw - 1, 1 - 2 * y / sh,
                2 * (x + w) / sw - 1, 1 - 2 * (y + h) / sh)

    def begin(self) -> None:
        if self.ctx is None:
            return
        fbo = self.framebuffer()
        fbo.use()
        self.ctx.viewport = self.view
        fbo.clear(0.0, 0.0, 0.0, 1.0)         # the whole window, around the screen too

    def set_tune(self, roll: float = 0.0, chroma: float = 1.0, gain: float = 1.0,
                 tear: float = 0.0, phase: float = 0.0) -> None:
        """The video as a receiver tuning in shows it (tuning_model.py);
        no arguments: as it is."""
        if self.ctx is None:
            return
        self._p_yuv["u_tune"].value = (float(roll), float(chroma), float(gain), float(tear))
        self._p_yuv["u_tphase"].value = float(phase)

    def framebuffer(self):
        """What is drawn into: the window, or the headless frame buffer."""
        return self._fbo or self.ctx.screen

    def fill(self) -> None:
        """Black screen (alias of begin, for readability)."""
        self.begin()

    def draw_video(self, sample) -> None:
        """Upload GStreamer *sample* (I420 or RGBA) and draw it letter-boxed."""
        if self.ctx is None or sample is None:
            self._vfmt = None             # don't hold a closed player's frame
            return
        if self._vfmt and self._vfmt[0] is sample:   # still in the textures: no copy again
            _, info, fmt = self._vfmt
            w, h = info.width, info.height
        else:
            info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
            if info is None:
                return
            w, h = info.width, info.height
            fmt = info.finfo.format
            buf = sample.get_buffer()
            ok, mi = buf.map(Gst.MapFlags.READ)
            if not ok:
                return
            self._vfmt = None
            try:
                data = memoryview(mi.data)
                if fmt == GstVideo.VideoFormat.I420:
                    self._upload_i420(info, data, w, h)
                else:
                    self._upload_rgba(info, data, w, h)
            finally:
                buf.unmap(mi)
            self._vfmt = (sample, info, fmt)

        # display aspect ratio (honours non-square pixels, e.g. 4:3 SD)
        dar = (w * info.par_n) / (h * info.par_d) if info.par_d else w / h
        sw, sh = self.size
        if (sw / sh > dar) != (self.fit == "cover"):   # cover: fills it, edges cut
            dh = sh
            dw = round(sh * dar)
        else:
            dw = sw
            dh = round(sw / dar)
        rect = self._rect((sw - dw) // 2, (sh - dh) // 2, dw, dh)
        if fmt == GstVideo.VideoFormat.I420:
            self._p_yuv["u_rect"].value = rect
            for i, n in enumerate("yuv"):
                self._vtex[n].use(i)
            self._vao_yuv.render(moderngl.TRIANGLE_STRIP)
        else:
            p = self._p_rgba
            p["u_rect"].value = rect
            p["u_xscale"].value = self._rgba_xscale
            p["u_alpha"].value = 1.0
            self._vtex["rgba"].use(0)
            self._vao_rgba.render(moderngl.TRIANGLE_STRIP)

    def _tex(self, name, size, comps):
        t = self._vtex.get(name)
        if t is None or t.size != size or t.components != comps:
            if t is not None:
                t.release()
            t = self._vtex[name] = self.ctx.texture(size, comps, alignment=1)
            t.filter = (moderngl.LINEAR, moderngl.LINEAR)
            t.repeat_x = t.repeat_y = False
        return t

    def _upload_i420(self, info, data, w, h):
        cw, ch = (w + 1) // 2, (h + 1) // 2
        planes = (("y", w, h), ("u", cw, ch), ("v", cw, ch))
        scales = []
        for i, (n, pw, ph) in enumerate(planes):
            stride, off = info.stride[i], info.offset[i]
            t = self._tex(n, (stride, ph), 1)
            t.write(data[off:off + stride * ph])
            scales.append(pw / stride)
        self._p_yuv["u_xscale"].value = tuple(scales)
        key = (info.colorimetry.matrix, info.colorimetry.range)
        if key != self._vkey:
            self._vkey = key
            M = GstVideo.VideoColorMatrix
            kr, kb = _BT601 if info.colorimetry.matrix in (M.BT601, M.SMPTE240M) \
                else _BT709
            full = int(info.colorimetry.range) == 1     # GST_VIDEO_COLOR_RANGE_0_255
            mat, off = _yuv_matrix(kr, kb, full)
            self._p_yuv["u_mat"].value = mat
            self._p_yuv["u_off"].value = off

    def _upload_rgba(self, info, data, w, h):
        stride = info.stride[0]
        t = self._tex("rgba", (stride // 4, h), 4)
        t.write(data[:stride * h])
        self._rgba_xscale = w / (stride // 4)

    def _image(self, key, make):
        """(texture or None, (w, h)) for *key*, building it with *make()*."""
        ent = self._images.get(key)
        if ent is not None:
            self._images.move_to_end(key)
            return ent
        img = make()
        tex = None
        if self.ctx is not None:
            tex = self.ctx.texture(img.size, 4, img.tobytes("raw", "RGBA"))
            tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
        ent = self._images[key] = (tex, img.size)
        while len(self._images) > 64:          # keep recently used ones
            _, (old, _) = self._images.popitem(last=False)
            if old is not None:
                old.release()
        return ent

    def has(self, key) -> bool:
        """Is the image *key* built and kept?"""
        return key in self._images

    def measure(self, key, make):
        """Size (w, h) of the cached image *key* (built if needed)."""
        return self._image(key, make)[1]

    def draw_image(self, key, make, x: int, y: int, alpha: float = 1.0):
        """
        Draw a cached RGBA image at pixel (x, y), top-left origin.  *make()*
        builds the Pillow image the first time *key* is seen.  Returns (w, h).
        """
        tex, (w, h) = self._image(key, make)
        if tex is None:
            return w, h
        p = self._p_rgba
        p["u_rect"].value = self._rect(x, y, w, h)
        p["u_xscale"].value = 1.0
        p["u_alpha"].value = alpha
        tex.use(0)
        self._vao_rgba.render(moderngl.TRIANGLE_STRIP)
        return w, h

    def shade(self, alpha: float) -> None:
        """Black over the whole frame at *alpha* (a fade from black)."""
        if self.ctx is None or alpha <= 0:
            return
        from PIL import Image
        tex, _ = self._image(("shade",), lambda: Image.new("RGBA", (1, 1), (0, 0, 0, 255)))
        if tex is None:
            return
        p = self._p_rgba
        p["u_rect"].value = self._rect(0, 0, *self.size)
        p["u_xscale"].value = 1.0
        p["u_alpha"].value = min(1.0, float(alpha))
        tex.use(0)
        self._vao_rgba.render(moderngl.TRIANGLE_STRIP)

    def present(self) -> None:
        if self.window:
            glfw.swap_buffers(self.window)
        elif self.ctx is not None:
            self.ctx.finish()

    def read_pixels(self):
        """RGBA bytes (bottom row first) of the frame being drawn, and size."""
        if self.ctx is None:
            return None
        fbo = self._fbo or self.ctx.screen
        # RGBA: the one readback format every GL / GLES driver supports
        return fbo.read(viewport=self.view, components=4), self.size

    def close(self) -> None:
        if self.window:
            glfw.destroy_window(self.window)
            glfw.terminate()
            self.window = None
        self.closed = True


class FrameClock:
    """pygame.time.Clock().tick(fps) replacement."""

    def __init__(self):
        self._next = time.monotonic()
        self.start = self._next
        self.late: "deque[float]" = deque(maxlen=250)   # s each pass came after its tick (the "i" panel)

    def tick(self, fps: float) -> None:
        """Wait for the next deadline on a fixed grid (videoInterleaving's
        advance_tick).  A late pass skips the ticks it missed but never
        waits for another, and the grid is kept: the deadline after a late
        one is on time again, not a whole period from the late moment."""
        if not fps:
            return
        period = 1.0 / fps
        self._next += period
        now = time.monotonic()
        late = now - self._next
        self.late.append(max(0.0, late))
        if late > 0.001:
            self._next += int(late // period) * period
        wait = self._next - now
        if wait > 0:
            time.sleep(wait)

    def ms(self) -> int:
        """Milliseconds since start (pygame.time.get_ticks replacement)."""
        return int((time.monotonic() - self.start) * 1000)
