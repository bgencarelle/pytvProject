# =========  legacy_gl.py  =========
"""
The part of ModernGL that display.py draws with, for old graphics: OpenGL
ES 2.0 (a Raspberry Pi 3 and older) and desktop OpenGL 2.1.  ModernGL itself
needs OpenGL 3.3 / ES 3.0.  display.py asks for those first; only where no
such window opens does it take this, so nothing changes elsewhere.

The same names and arguments as ModernGL's, only what display.py uses:
Context.program / buffer / vertex_array / texture / screen, one float
attribute per program, 1 or 4 components a texture.  GL's functions come
through ctypes from GLFW – no other package.

The change-over's static is not drawn live here: the player plays
static_video.mp4, made beforehand (app.py).
"""
from __future__ import annotations

import ctypes as C
import re

import numpy as np

_FLOAT, _UBYTE, _FALSE = 0x1406, 0x1401, 0
_TEX2D, _TEX0, _RGBA, _LUMINANCE = 0x0DE1, 0x84C0, 0x1908, 0x1909
_ARRAY, _STATIC_DRAW = 0x8892, 0x88E4
_VERTEX, _FRAGMENT, _COMPILED, _LINKED = 0x8B31, 0x8B30, 0x8B81, 0x8B82
_BLEND = 0x0BE2
_INFO = {"GL_VENDOR": 0x1F00, "GL_RENDERER": 0x1F01, "GL_VERSION": 0x1F02}

_u, _i, _f, _p = C.c_uint, C.c_int, C.c_float, C.c_void_p
_SIGNATURES = {                         # name: (result, arguments)
    "GetString": (C.c_char_p, _u), "GetIntegerv": (None, _u, _p), "GetError": (_u,),
    "CreateShader": (_u, _u), "ShaderSource": (None, _u, _i, _p, _p), "CompileShader": (None, _u),
    "GetShaderiv": (None, _u, _u, _p), "GetShaderInfoLog": (None, _u, _i, _p, _p), "DeleteShader": (None, _u),
    "CreateProgram": (_u,), "AttachShader": (None, _u, _u), "LinkProgram": (None, _u),
    "GetProgramiv": (None, _u, _u, _p), "GetProgramInfoLog": (None, _u, _i, _p, _p), "UseProgram": (None, _u),
    "GetUniformLocation": (_i, _u, C.c_char_p), "GetAttribLocation": (_i, _u, C.c_char_p),
    "Uniform1i": (None, _i, _i), "Uniform1f": (None, _i, _f), "Uniform2f": (None, _i, _f, _f),
    "Uniform3f": (None, _i, _f, _f, _f), "Uniform4f": (None, _i, _f, _f, _f, _f),
    "UniformMatrix3fv": (None, _i, _i, C.c_ubyte, _p),
    "GenBuffers": (None, _i, _p), "BindBuffer": (None, _u, _u), "BufferData": (None, _u, C.c_ssize_t, _p, _u),
    "VertexAttribPointer": (None, _u, _i, _u, C.c_ubyte, _i, _p), "EnableVertexAttribArray": (None, _u),
    "DrawArrays": (None, _u, _i, _i),
    "GenTextures": (None, _i, _p), "DeleteTextures": (None, _i, _p), "BindTexture": (None, _u, _u),
    "ActiveTexture": (None, _u), "TexParameteri": (None, _u, _u, _i), "PixelStorei": (None, _u, _i),
    "TexImage2D": (None, _u, _i, _i, _i, _i, _i, _u, _u, _p),
    "TexSubImage2D": (None, _u, _i, _i, _i, _i, _i, _u, _u, _p),
    "Viewport": (None, _i, _i, _i, _i), "ClearColor": (None, _f, _f, _f, _f), "Clear": (None, _u),
    "Enable": (None, _u), "Disable": (None, _u), "BlendFunc": (None, _u, _u), "Finish": (None,),
    "ReadPixels": (None, _i, _i, _i, _i, _u, _u, _p),
}


def old_glsl(src: str, vertex: bool, es: bool) -> str:
    """A shader of display.py (written for GLSL 3.30 / ES 3.00, without its
    #version line) in the oldest GLSL: 1.00 for ES 2, 1.20 for GL 2.1."""
    src = re.sub(r"(?m)^in ", "attribute " if vertex else "varying ", src)
    src = re.sub(r"(?m)^out vec4 f_color;.*$", "", src)
    src = re.sub(r"(?m)^out ", "varying ", src)
    src = re.sub(r"\btexture\(", "texture2D(", src)
    src = re.sub(r"\bf_color\b", "gl_FragColor", src)
    if not es:
        return "#version 120\n" + src
    return "#version 100\n" + ("" if vertex else
        "#ifdef GL_FRAGMENT_PRECISION_HIGH\nprecision highp float;\n#else\nprecision mediump float;\n#endif\n") + src


class _Uniform:
    def __init__(self, prog, name):
        self._prog, self._gl = prog, prog._ctx.gl
        self._loc = self._gl.GetUniformLocation(prog.id, name.encode())
        if self._loc < 0:
            raise KeyError(name)

    @property
    def value(self):
        raise AttributeError("write only")

    @value.setter
    def value(self, v):
        gl = self._gl
        gl.UseProgram(self._prog.id)
        if isinstance(v, int):              # a sampler: its texture unit
            gl.Uniform1i(self._loc, v)
        elif isinstance(v, float):
            gl.Uniform1f(self._loc, v)
        elif len(v) == 9:
            gl.UniformMatrix3fv(self._loc, 1, _FALSE, (C.c_float * 9)(*v))
        else:
            getattr(gl, f"Uniform{len(v)}f")(self._loc, *map(float, v))


class Program:
    def __init__(self, ctx, vertex_shader, fragment_shader):
        self._ctx, gl = ctx, ctx.gl
        self._uniforms: dict[str, _Uniform] = {}
        self.id = gl.CreateProgram()
        for kind, src in ((_VERTEX, vertex_shader), (_FRAGMENT, fragment_shader)):
            sh = gl.CreateShader(kind)
            gl.ShaderSource(sh, 1, C.byref(C.c_char_p(src.encode("ascii", "replace"))), None)
            gl.CompileShader(sh)
            self._check(gl.GetShaderiv, gl.GetShaderInfoLog, sh, _COMPILED)
            gl.AttachShader(self.id, sh)
            gl.DeleteShader(sh)             # (goes with the program)
        gl.LinkProgram(self.id)
        self._check(gl.GetProgramiv, gl.GetProgramInfoLog, self.id, _LINKED)

    @staticmethod
    def _check(get, log, obj, what):
        ok = C.c_int()
        get(obj, what, C.byref(ok))
        if not ok.value:
            text = C.create_string_buffer(2000)
            log(obj, 2000, None, text)
            raise RuntimeError("shader: " + text.value.decode(errors="replace"))

    def __getitem__(self, name):
        u = self._uniforms.get(name)
        if u is None:
            u = self._uniforms[name] = _Uniform(self, name)
        return u

    def __setitem__(self, name, value):
        self[name].value = value


class Buffer:
    def __init__(self, ctx, data: bytes):
        gl, n = ctx.gl, C.c_uint()
        gl.GenBuffers(1, C.byref(n))
        self.id, self.size = n.value, len(data)
        gl.BindBuffer(_ARRAY, self.id)
        gl.BufferData(_ARRAY, len(data), data, _STATIC_DRAW)


class VertexArray:
    """One buffer of 2 floats a corner, bound anew for each drawing (these
    versions have no vertex arrays of their own)."""

    def __init__(self, ctx, program, content):
        (self._buf, fmt, name), = content
        if fmt != "2f":
            raise ValueError(fmt)
        self._ctx, self._prog = ctx, program
        self._loc = ctx.gl.GetAttribLocation(program.id, name.encode())

    def render(self, mode):
        gl = self._ctx.gl
        gl.UseProgram(self._prog.id)
        gl.BindBuffer(_ARRAY, self._buf.id)
        gl.EnableVertexAttribArray(self._loc)
        gl.VertexAttribPointer(self._loc, 2, _FLOAT, _FALSE, 0, None)
        gl.DrawArrays(mode, 0, self._buf.size // 8)


class Texture:
    """1 component (a plane of the video: read as .r) or 4 (RGBA).  Bigger
    than the chip takes (2048 on a Pi 3): every 2nd, 3rd … pixel of it."""

    def __init__(self, ctx, size, components, data=None):
        self._ctx, self.size, self.components = ctx, tuple(size), components
        self._fmt = {1: _LUMINANCE, 4: _RGBA}[components]
        w, h = self.size
        self._step = max(1, -(-max(w, h) // ctx.max_texture))
        self._real = (-(-w // self._step), -(-h // self._step))
        n = C.c_uint()
        ctx.gl.GenTextures(1, C.byref(n))
        self.id = n.value
        self._bind()
        ctx.gl.TexImage2D(_TEX2D, 0, self._fmt, *self._real, 0, self._fmt, _UBYTE, None)
        for what, how in ((0x2802, 0x812F), (0x2803, 0x812F)):      # clamped: any size works then
            ctx.gl.TexParameteri(_TEX2D, what, how)
        self.filter = (0x2601, 0x2601)
        self.repeat_x = self.repeat_y = False
        if data is not None:
            self.write(data)

    def _bind(self, unit=0):
        self._ctx.gl.ActiveTexture(_TEX0 + unit)
        self._ctx.gl.BindTexture(_TEX2D, self.id)

    @property
    def filter(self):
        return self._filter

    @filter.setter
    def filter(self, f):
        self._filter = f
        self._bind()
        self._ctx.gl.TexParameteri(_TEX2D, 0x2801, f[0])
        self._ctx.gl.TexParameteri(_TEX2D, 0x2800, f[1])

    def write(self, data):
        a = np.frombuffer(data, np.uint8)
        if self._step > 1:
            w, h = self.size
            a = np.ascontiguousarray(a.reshape(h, w, self.components)[::self._step, ::self._step])
        self._bind()
        self._ctx.gl.TexSubImage2D(_TEX2D, 0, 0, 0, *self._real, self._fmt, _UBYTE, a.ctypes.data)

    def use(self, unit=0):
        self._bind(unit)

    def release(self):
        if self.id:
            self._ctx.gl.DeleteTextures(1, C.byref(C.c_uint(self.id)))
            self.id = 0


class Screen:
    """The window."""

    def __init__(self, ctx):
        self._ctx = ctx

    def use(self):
        pass                                # (nothing else is ever drawn into)

    def clear(self, r=0.0, g=0.0, b=0.0, a=0.0):
        self._ctx.gl.ClearColor(r, g, b, a)
        self._ctx.gl.Clear(0x4000)

    def read(self, viewport, components=4):
        x, y, w, h = viewport
        out = C.create_string_buffer(w * h * 4)
        self._ctx.gl.ReadPixels(x, y, w, h, _RGBA, _UBYTE, out)
        return out.raw


class _Functions:
    def __init__(self, address):
        for name, (res, *args) in _SIGNATURES.items():
            a = address("gl" + name)
            a = C.cast(a, C.c_void_p).value if a else None
            if not a:
                raise RuntimeError(f"gl{name} is missing")
            setattr(self, name, C.CFUNCTYPE(res, *args)(a))


class Context:
    """*address*: a GL function's address by its name (glfw.get_proc_address);
    the window's context must be the current one."""

    def __init__(self, address):
        gl = self.gl = _Functions(address)
        self.info = {k: (gl.GetString(v) or b"").decode(errors="replace") for k, v in _INFO.items()}
        n = C.c_int()
        gl.GetIntegerv(0x0D33, C.byref(n))
        self.max_texture = n.value or 2048
        gl.PixelStorei(0x0CF5, 1)           # rows of any length
        gl.PixelStorei(0x0D05, 1)
        self.screen = Screen(self)
        self._blend = None

    def program(self, vertex_shader, fragment_shader):
        return Program(self, vertex_shader, fragment_shader)

    def buffer(self, data):
        return Buffer(self, data)

    def vertex_array(self, program, content):
        return VertexArray(self, program, content)

    def texture(self, size, components, data=None, alignment=1):
        return Texture(self, size, components, data)

    def enable(self, _blend):               # (blending: the only thing display.py turns on)
        self.gl.Enable(_BLEND)

    def disable(self, _blend):
        self.gl.Disable(_BLEND)

    @property
    def blend_func(self):
        return self._blend

    @blend_func.setter
    def blend_func(self, f):
        self._blend = f
        self.gl.BlendFunc(*f)

    @property
    def viewport(self):
        return self._viewport

    @viewport.setter
    def viewport(self, v):
        self._viewport = tuple(v)
        self.gl.Viewport(*v)

    def finish(self):
        self.gl.Finish()
