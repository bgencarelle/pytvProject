"""
local_guide.py – the Guide and Today channels in the local player.

What they show comes from guide_model.py (the port of web/guide_model.js
that utilities/test_guide_conformance.py holds to the browser's); this
draws it as web/player.js (drawGuide, drawToday) and web/player.css do:
the same sizes, colours, words, fitting, box, pages and roll.

Each part of the screen – the title, the box, the times, a channel's row,
an hour of the day – is described as a list of drawing steps.  A part is
drawn with Pillow only when its list changes (a new row in the box, a
video coming on, the clock's minute), on a thread of its own, and kept as
a texture; while it is drawn the old one stays on screen.  So each frame
only moves textures – the roll stays smooth on a Pi.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import guide_model as gm

# the browser's defaults (web/player.js GUIDE_LOOK)
GUIDE_LOOK = {"title": "Guide", "size": 100, "spotlight": True, "font": None, "bg": "#0b1630",
              "fg": "#e8eefc", "accent": "#ffd34d", "bar": "#1d3a78", "now_bar": "#2f5fc4",
              "bar_text": "#e8eefc"}
EM = 16.0          # the page's own font size (#guide inherits 16 px): the fixed paddings
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
_DEJAVU = [("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
           ("/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
           ("/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf", "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf")]


# ── colours ──────────────────────────────────────────────────────────────
def _rgb(c: str) -> tuple:
    n = int(c[1:], 16)
    return (n >> 16 & 255, n >> 8 & 255, n & 255)


def mix(a, b, p: float) -> tuple:
    """color-mix(in srgb, a p, b)."""
    return tuple(round(x * p + y * (1 - p)) for x, y in zip(a, b))


def hhmm(t: float) -> str:
    return time.strftime("%H:%M", time.localtime(t))


# ── fonts and words ──────────────────────────────────────────────────────
class Fonts:
    """The guide's font (movies/fonts, else DejaVu Sans), any size, plain,
    bold or italic.  Bold and italic are the family's own files from the
    same folder (captions.font_faces, as the browser is sent them); one the
    folder hasn't is made up as the browser does it (thicker strokes, a
    slant).  One set per thread: FreeType faces are not to be shared."""

    def __init__(self, fp: str | None):
        pair = next((p for p in _DEJAVU if os.path.isfile(p[0])), (None, None))
        self.italic = self.bold_italic = None
        if fp and os.path.isfile(fp):
            import captions
            faces = captions.font_faces(fp)
            self.reg, self.bold = fp, faces.get("bold", fp)
            self.fake_bold = "bold" not in faces
            self.italic, self.bold_italic = faces.get("italic"), faces.get("bold_italic")
            self.fallback = pair if pair[0] else None   # what it has no glyph for (◂ ▸): DejaVu's, as the browser
        else:
            self.reg, self.bold = pair
            self.fake_bold, self.fallback = not pair[0], None
        self._local = threading.local()
        self._widths: dict = {}
        self._has: dict = {}
        self._lock = threading.Lock()

    def has(self, ch: str) -> bool:
        """Has the font a glyph for *ch* (not its "missing" box)?"""
        if not self.fallback or ch.isspace() or ord(ch) < 128:
            return True
        with self._lock:
            got = self._has.get(ch)
            if got is None:
                from PIL import ImageFont
                f = ImageFont.truetype(self.reg, 40, layout_engine=ImageFont.Layout.BASIC)
                none = f.getmask("\U0010fffd")
                m = f.getmask(ch)
                got = self._has[ch] = not (m.size == none.size and bytes(m) == bytes(none))
            return got

    def runs(self, text: str) -> list:
        """*text* in pieces, each (words, from the fallback font)."""
        out = []
        for ch in text:
            fb = not self.has(ch)
            if out and out[-1][1] == fb:
                out[-1][0] += ch
            else:
                out.append([ch, fb])
        return out

    def has_italic(self, bold: bool) -> bool:
        return bool(self.bold_italic if bold else self.italic)

    def get(self, px: float, bold: bool = False, fallback: bool = False, italic: bool = False):
        from PIL import ImageFont
        cache = self._local.__dict__.setdefault("c", {})
        italic = italic and not fallback and self.has_italic(bold)
        k = (round(px * 64) / 64, bold, fallback, italic)   # FreeType sizes are in 1/64 px
        f = cache.get(k)
        if f is None:
            fp = (self.fallback[1 if bold else 0] if fallback and self.fallback
                  else (self.bold_italic if bold else self.italic) if italic
                  else self.bold if bold else self.reg)
            try:
                # BASIC: hinted advances, whole pixels – what Chrome measures
                # and lays out with (its canvas and its page text agree with it
                # to the pixel; raqm's unhinted ones are up to 3 % wider or narrower)
                f = (ImageFont.truetype(fp, max(1.0, k[0]), layout_engine=ImageFont.Layout.BASIC) if fp
                     else ImageFont.load_default(max(1.0, k[0])))
            except OSError:
                f = ImageFont.load_default(max(1.0, k[0]))
            cache[k] = f
        return f

    def width(self, text: str, px: float, bold: bool = False) -> float:
        """Its width (the browser's canvas measureText), main thread only."""
        k = (text, px, bold)
        w = self._widths.get(k)
        if w is None:
            if len(self._widths) > 20000:
                self._widths.clear()
            w = self._widths[k] = sum(self.get(px, bold, fb).getlength(s) for s, fb in self.runs(text)) if text else 0.0
        return w

    def metrics(self, px: float, bold: bool = False) -> tuple:
        """(ascent, descent) at *px*, not rounded to whole pixels."""
        k = ("m", bold)
        m = self._widths.get(k)
        if m is None:
            a, d = self.get(100, bold).getmetrics()
            m = self._widths[k] = (a / 100, d / 100)
        return m[0] * px, m[1] * px

    def ellipsis(self, text: str, px: float, bold: bool, room: float) -> str:
        """*text*, cut with "…" to fit *room* (text-overflow: ellipsis)."""
        if self.width(text, px, bold) <= room:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            m = (lo + hi + 1) // 2
            if self.width(text[:m].rstrip() + "…", px, bold) <= room:
                lo = m
            else:
                hi = m - 1
        return text[:lo].rstrip() + "…" if lo else ""

    def wrap(self, text: str, px: float, bold: bool, room: float, most: int) -> list[str]:
        """Lines as CSS wraps them (at spaces), at most *most*, the last
        cut with "…" if there is more (-webkit-line-clamp)."""
        lines, cur = [], ""
        for w in text.split(" "):
            t = f"{cur} {w}" if cur else w
            if cur and self.width(t, px, bold) > room:
                lines.append(cur)
                cur = w
            else:
                cur = t
        lines.append(cur)
        if len(lines) > most:
            last = lines[most - 1]
            lines = lines[:most - 1] + [self.ellipsis(last + "…", px, bold, room)
                                        if self.width(last + "…", px, bold) > room else last + "…"]
        return [self.ellipsis(x, px, bold, room) for x in lines]


# ── drawing steps → a Pillow image ───────────────────────────────────────
#   ("rect", x0, y0, x1, y1, rgb)          a filled box
#   ("ring", x0, y0, x1, y1, rgb, w)       an inset outline (box-shadow: inset)
#   ("text", x, baseline, text, px, bold, italic, rgb, spacing)
def render(fonts: Fonts, size: tuple, ops: list):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (max(1, size[0]), max(1, size[1])), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for op in ops:
        kind = op[0]
        if kind == "rect":
            _, x0, y0, x1, y1, c = op
            if x1 > x0 and y1 > y0:
                d.rectangle([round(x0), round(y0), round(x1) - 1, round(y1) - 1], fill=c + (255,))
        elif kind == "ring":
            _, x0, y0, x1, y1, c, w = op
            x0, y0, x1, y1 = round(x0), round(y0), round(x1), round(y1)
            for r in ((x0, y0, x1, y0 + w), (x0, y1 - w, x1, y1), (x0, y0, x0 + w, y1), (x1 - w, y0, x1, y1)):
                if r[2] > r[0] and r[3] > r[1]:
                    d.rectangle([r[0], r[1], r[2] - 1, r[3] - 1], fill=c + (255,))
        elif kind == "text":
            _, x, base, text, px, bold, italic, c, sp = op
            if not text:
                continue
            for s, fb in fonts.runs(text):
                real = italic and not fb and fonts.has_italic(bold)
                font = fonts.get(px, bold, fb, real)
                # a font with no bold: thicker, as Chrome does it (Skia: 1/24 of
                # the size at 9 px … 1/32 at 36 px, half of it each side)
                stroke = (px * (1 / 24 + (1 / 32 - 1 / 24) * min(1, max(0, (px - 9) / 27))) / 2
                          if bold and not fb and fonts.fake_bold else 0)
                if italic and not real:      # the browser slants a font with no italic
                    _italic(img, font, x, base, s, c, stroke, sp)
                else:
                    _text(d, font, x, base, s, c, stroke, sp)
                x += font.getlength(s) + len(s) * (sp)
    return img


def _text(d, font, x, base, text, c, stroke, sp):
    kw = {"stroke_width": stroke, "stroke_fill": c + (255,)} if stroke else {}
    if not sp:
        d.text((x, base), text, font=font, fill=c + (255,), anchor="ls", **kw)
        return
    for ch in text:                          # letter-spacing
        d.text((x, base), ch, font=font, fill=c + (255,), anchor="ls", **kw)
        x += font.getlength(ch) + sp


def _italic(img, font, x, base, text, c, stroke, sp):
    from PIL import Image, ImageDraw
    a, de = font.getmetrics()
    w = int(font.getlength(text) + len(text) * sp + a * 0.3 + 4)
    h = a + de + 2
    layer = Image.new("RGBA", (max(1, w), max(1, h)), (0, 0, 0, 0))
    _text(ImageDraw.Draw(layer), font, 2, a + 1, text, c, stroke, sp)
    k = 0.2                                  # 11°, as Chrome's synthetic oblique
    layer = layer.transform(layer.size, Image.AFFINE, (1, k, -k * (a + 1), 0, 1, 0), Image.BICUBIC)
    img.alpha_composite(layer, (max(0, round(x) - 2), max(0, round(base) - a - 1)))


class Parts:
    """The screen's parts as textures: drawn on a thread when their steps
    change; the one before stays up meanwhile."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="guide")
        self.done: OrderedDict = OrderedDict()     # key → Pillow image
        self.busy: dict = {}                       # key → future
        self.shown: dict = {}                      # slot → key on screen
        self.lock = threading.Lock()

    def key(self, fonts, size, ops) -> str:
        return "lg:" + hashlib.sha1(repr((fonts.reg, size, ops)).encode()).hexdigest()

    def want(self, display, slot, fonts, size, ops, now: bool = False):
        """The key to draw for *slot* now (None: nothing yet)."""
        key = self.key(fonts, size, ops)
        if display.has(key) or key in self.done:
            self.shown[slot] = key
            return key
        if now:                                    # tuning in: no old one to show
            self._store(key, render(fonts, size, ops))
            self.shown[slot] = key
            return key
        if key not in self.busy:
            self.busy[key] = self.pool.submit(self._make, key, fonts, size, ops)
        old = self.shown.get(slot)
        return old if old and (display.has(old) or old in self.done) else None

    def _make(self, key, fonts, size, ops):
        try:
            self._store(key, render(fonts, size, ops))
        finally:
            self.busy.pop(key, None)

    def _store(self, key, img):
        with self.lock:
            self.done[key] = img
            self.done.move_to_end(key)
            while len(self.done) > 96:
                self.done.popitem(last=False)

    def draw(self, display, key, x, y, alpha=1.0):
        if key:
            with self.lock:
                img = self.done.get(key)
            if img is not None or display.has(key):
                display.draw_image(key, lambda: img, round(x), round(y), alpha)


# ── lines in a box, as flex columns centre them ─────────────────────────
def _lines_ops(fonts, items, x, y0, y1, gap=0.0):
    """*items*: [(lines, px, bold, italic, rgb, line_height ×, spacing, margin_top)];
    centred between y0 and y1, from x."""
    total = sum(len(ls) * px * lh + mt for ls, px, _b, _i, _c, lh, _s, mt in items) + gap * max(0, len(items) - 1)
    y = y0 + (y1 - y0 - total) / 2
    ops = []
    for ls, px, bold, it, c, lh, sp, mt in items:
        y += mt
        a, d = fonts.metrics(px, bold)
        for t in ls:
            ops.append(("text", round(x, 2), round(y + (px * lh - a - d) / 2 + a, 2), t, px, bold, it, c, sp))
            y += px * lh
        y += gap
    return ops


# ── the guides ───────────────────────────────────────────────────────────
class LocalGuide:
    """Draws a guide channel (*day*: Today) each frame into *display*."""

    def __init__(self):
        self.parts = Parts()
        self.fonts: dict = {}
        self.g_key = None
        self.g = None              # the Guide as last worked out
        self.d_key = None
        self.d = None
        self.enter = None          # Today: tuned in (channel, t, top, day)
        self.last = 0.0

    def prepare(self, size: tuple, *args) -> None:
        """While the static plays: work out what *draw* will show and draw
        its parts on the thread, so it is up when the static ends (args:
        as draw's, after the display)."""
        self.draw(_Unseen(size), *args)

    def tuned(self) -> None:
        """Tuned in afresh (Today's roll starts again from what is on now)."""
        self.enter = None
        self.g_key = self.d_key = None

    # the guide's look and font
    def _look(self, g: dict, root: str) -> tuple:
        L = dict(GUIDE_LOOK)
        L.update({"title": g.get("title") or g.get("name") or "Guide", "size": g.get("size", 100),
                  "spotlight": g.get("spotlight", True), "font": g.get("font")})
        for k in ("bg", "fg", "accent", "bar", "now_bar", "bar_text"):
            if g.get(k):
                L[k] = g[k]
        fp = os.path.join(root, "fonts", L["font"]) if L["font"] else None
        fonts = self.fonts.get(fp)
        if fonts is None:
            fonts = self.fonts[fp] = Fonts(fp)
        return L, fonts

    def draw(self, display, g: dict, day: bool, rows: list, t: float, ref: float, root: str,
             badge_pos: str = "tr", ch=None) -> None:
        W, H = display.size
        L, fonts = self._look(g, root)
        C = {k: _rgb(L[k]) for k in ("bg", "fg", "accent", "bar", "now_bar", "bar_text")}
        display.draw_image(("lg-bg", L["bg"], W, H), lambda: _solid(C["bg"], W, H), 0, 0)
        if day:
            self._today(display, L, C, fonts, rows, t, ref, W, H, badge_pos, ch)
        else:
            self._guide(display, L, C, fonts, rows, t, ref, W, H, badge_pos, g.get("span", 0), ch)

    # ── the Guide (player.js drawGuide) ─────────────────────────────────
    def _guide(self, display, L, C, fonts, rows, t, ref, W, H, bp, span_min, ch):
        n = len(rows)
        k = gm.scale(L["size"], H)
        sp = gm.span(span_min, rows)
        cols = gm.columns(sp, t)
        pick0 = gm.pick(t, n)
        key = (cols["ws"], cols["span"], pick0, W, H, repr(L), n, ch, int(t // 5))
        first = self.g is None and not isinstance(display, _Unseen)
        if key != self.g_key:
            self.g_key = key
            self.g = self._guide_parts(L, C, fonts, rows, t, ref, W, H, bp, k, cols, pick0)
        G = self.g
        P = G["parts"]
        # the grid, rolled; the now line on each row; then the top over it
        y0 = G["gridTop"]
        roll = round(gm.roll_y(t, G["rowH"], n)) if G["roll"] else 0
        count = n * 2 if G["roll"] else n
        for i in range(count):
            y = y0 + i * G["rowH"] - roll
            if y + G["rowH"] < y0 or y > H:
                continue
            kk = self.parts.want(display, ("row", i % n), fonts, G["rowSize"], P["rows"][i % n], first)
            self.parts.draw(display, kk, G["pad"], round(y))
            if G["nowX"] is not None:
                lh = max(1, round(G["rowH"] - 2))
                display.draw_image(("lg-now", L["accent"], lh), lambda: _solid(C["accent"], 2, lh),
                                   round(G["nowX"]), round(y), 0.7)
        for name in ("head", "info", "times"):
            if P.get(name):
                size, ops, y = P[name]
                self.parts.draw(display, self.parts.want(display, name, fonts, size, ops, first), 0, y)

    def _guide_parts(self, L, C, fonts, rows, t, ref, W, H, bp, k, cols, pick):
        n = len(rows)
        lay = gm.guide_layout(H, k, n, L["spotlight"])
        pad, head_max, head_h, time_h = lay["pad"], lay["headMax"], lay["headH"], lay["timeH"]
        info_h, row_h, fs = lay["infoH"], lay["rowH"], lay["fs"]
        min_fs = max(9 if H < 480 else 7, H * 0.02)
        slot, span, ws, we = cols["slot"], cols["span"], cols["ws"], cols["we"]
        room = W * (0.56 if bp == "tc" else 0.78) if bp[0] == "t" else W
        title_fs = min(head_max, (room - pad * 2) / (fonts.width(L["title"], 100, True) or 1) * 100 * 0.97)
        col_px = min(W * 0.26, max(W * 0.1, max([max(fonts.width(r["num"], fs * 1.2), fonts.width(r["name"], fs * 0.85))
                                                  for r in rows] + [fonts.width(hhmm(t), time_h * 0.55)]) + fs * 1.2))
        track_px = W - col_px - pad * 2
        Wi = W - pad * 2
        tx, tw = col_px + 2, Wi - col_px - 2           # the track, inside a row
        fit = _Fitter(fonts, min_fs)
        bar_bg = {"cell": C["bar"], "now": C["now_bar"], "top": mix(C["bar"], C["fg"], 0.75),
                  "topnow": mix(C["now_bar"], C["fg"], 0.8)}
        parts: dict = {"rows": []}
        for ri, r in enumerate(rows):
            parts["rows"].append(self._row_ops(fonts, fit, C, bar_bg, r, ri == pick, ws, we, span, t, ref,
                                               row_h, fs, col_px, track_px, tx, tw))
        y = 0
        # the title
        hh = pad + head_h
        ops = [("rect", 0, 0, W, hh, C["bg"])]
        title = fonts.ellipsis(L["title"], title_fs, True, Wi)
        ops += _lines_ops(fonts, [([title], title_fs, True, False, C["accent"], _normal(fonts, True), 0, 0)], pad, pad, hh)
        parts["head"] = ((W, _ceil(hh)), ops, 0)
        y = hh
        # the box: one channel's video now, and next
        if info_h:
            parts["info"] = ((W, _ceil(info_h) + 1), self._info_ops(fonts, C, rows[pick], t, ref, W, H, k, pad, col_px, info_h),
                             round(y))
            y += info_h
        # the times along the top
        th = time_h - 2
        ops = [("rect", 0, 0, W, time_h + 1, C["bg"]),
               ("rect", pad, 0, pad + col_px, th, mix(C["accent"], C["bar"], 0.18)),
               ("rect", pad + tx, 0, pad + tx + tw, th, mix(C["bar"], C["bg"], 0.55))]
        cpx = time_h * 0.55
        ops += _lines_ops(fonts, [([hhmm(t)], cpx, True, False, C["accent"], 1.1, 0, 0)],
                          pad + 0.55 * time_h * 0.45, 0, th)
        tpx = time_h * 0.45
        x = ws
        while x < we - 1:
            x0 = pad + tx + tw * (x - ws) / span
            ops.append(("rect", x0, 0, x0 + 2, th, C["bg"]))
            room_t = pad + tx + tw - (x0 + 2 + 0.5 * tpx)
            label = fonts.ellipsis(hhmm(x), tpx, True, max(0, room_t))
            ops += _lines_ops(fonts, [([label], tpx, True, False, C["fg"], _normal(fonts, True), 0, 0)], x0 + 2 + 0.5 * tpx, 0, th)
            x += slot
        parts["times"] = ((W, _ceil(time_h) + 1), ops, round(y))
        y += time_h
        now_x = pad + tx + tw * (t - ws) / span - 1 if ws <= t < we else None
        return {"parts": parts, "gridTop": round(y), "rowH": row_h, "roll": lay["roll"], "pad": pad,
                "rowSize": (round(Wi), _ceil(row_h)), "nowX": now_x}

    def _row_ops(self, fonts, fit, C, bar_bg, r, sel, ws, we, span, t, ref, row_h, fs, col_px, track_px, tx, tw):
        """One channel's row (player.js rowHtml)."""
        rc = gm.row_cells(r["chan"], ws, we, t, ref)
        shared, tops, cells = rc["shared"], rc["tops"], rc["cells"]
        inner = row_h - 4
        px = lambda x: (x - ws) / span * track_px
        cs = []
        if shared >= 0:
            top_h, low_h = inner * 0.42, inner * 0.58
            for c in tops:
                fw = (px(c["e"]) - px(c["l"]) - fs * 1.1) * 0.96
                cs.append({"text": c["text"], "fit": fit(c["text"], fw, top_h, fs, True, True), "tier": "gtop",
                           "now": c["now"], "sel": False, "l": c["l"], "w": c["e"] - c["l"], "fw": fw})
            for c in cells:
                cs.append({"text": c["text"], "fit": fit(c["text"], (c["w"] / span * track_px - fs * 1.1) * 0.96,
                                                         inner if c["full"] else low_h, fs),
                           "tier": "gfull" if c["full"] else "glow", "now": c["now"], "sel": c["now"] and sel,
                           "l": c["l"], "w": c["w"]})
        else:
            for c in cells:
                w_px = (c["w"] / span * track_px - fs * 1.1) * 0.96
                base = {"tier": "gfull", "now": c["now"], "sel": c["now"] and sel, "l": c["l"], "w": c["w"]}
                if "name" in c:
                    f0 = fit(c["name"], w_px, inner * 0.55, fs, False, True)
                    f1 = f0 and fit(c["sub"], w_px, inner - f0["fs"] * (f0["lines"] * 1.1 + 0.15), fs * 0.85)
                    cs.append(dict(base, html=(c["name"], f0, c["sub"], f1)))
                else:
                    cs.append(dict(base, text=c["text"], fit=fit(c["text"], w_px, inner, fs)))
        if shared >= 0:                    # mostly too narrow: only the shared lines, said once
            lows = [c for c in cs if c["tier"] != "gtop"]
            if len([c for c in lows if (c["html"][1] if "html" in c else c["fit"])]) < len(lows) / 2:
                cs = [dict(c, tier="gfull", bold=True, sel=c["now"] and sel,
                           fit=fit(c["text"], c["fw"], inner, fs * 1.15, False, True))
                      for c in cs if c["tier"] == "gtop"]
        for tier in ("gtop", "glow", "gfull"):    # one size along a tier, where it fits
            mine = [c for c in cs if c.get("fit") and c["tier"] == tier]
            sz = sorted(c["fit"]["fs"] for c in mine)
            for c in mine:
                c["fit"] = dict(c["fit"], fs=min(c["fit"]["fs"], sz[len(sz) >> 1]))
        # draw: the channel, then the cells in order
        h = row_h - 2
        ops = []
        chbg = mix(C["accent"], C["bar"], 0.12)
        fade = (lambda c: mix(c, C["bg"], 0.85)) if r.get("hidden") else (lambda c: c)
        ops.append(("rect", 0, 0, col_px, h, fade(chbg)))
        room = col_px - 1.1 * fs
        ops += _lines_ops(fonts, [([fonts.ellipsis(r["num"], fs * 1.2, True, room)], fs * 1.2, True, bool(r.get("hidden")),
                                   fade(C["accent"]), 1.1, 0, 0),
                                  ([fonts.ellipsis(r["name"], fs * 0.85, False, room)], fs * 0.85, False, bool(r.get("hidden")),
                                   fade(C["fg"]), 1.1, 0, 0)], 0.55 * fs, 0, h)
        if sel:
            ops.append(("ring", 0, 0, col_px, h, C["accent"], 2))
        for c in cs:
            x0 = tx + tw * (c["l"] - ws) / span
            x1 = x0 + tw * c["w"] / span
            if c["tier"] == "gtop":
                y0, y1 = 0, h * 0.42 - 1
                bg = bar_bg["topnow" if c["now"] else "top"]
            elif c["tier"] == "glow":
                y0, y1 = h * 0.42, h
                bg = bar_bg["now" if c["now"] else "cell"]
            else:
                y0, y1 = 0, h
                bg = bar_bg["now" if c["now"] else "cell"]
            x1 = min(x1, tx + tw)
            ops.append(("rect", x0, y0, x1, y1, bg))
            ops.append(("rect", x0, y0, x0 + 2, y1, C["bg"]))
            bold = c["tier"] == "gtop" or c.get("bold", False)
            if "html" in c:
                name, f0, sub, f1 = c["html"]
                pe = 0.45 * fs
                room = x1 - x0 - 2 - 2 * pe
                items = []
                if f0:
                    items.append((self._clamp(fonts, name, f0, True, room), f0["fs"], True, False, C["bar_text"],
                                  1.1 if f0["two"] else 1.15, 0, 0))
                    if f1:
                        items.append((self._clamp(fonts, sub, f1, False, room), f1["fs"], False, False,
                                      mix(C["bar_text"], bg, 0.85), 1.1 if f1["two"] else 1.15, 0, 0))
                ops += _lines_ops(fonts, items, x0 + 2 + pe, y0, y1)
            elif c["fit"]:
                f = c["fit"]
                pe = 0.45 * f["fs"]
                room = x1 - x0 - 2 - 2 * pe
                ops += _lines_ops(fonts, [(self._clamp(fonts, c["text"], f, bold, room), f["fs"], bold, False,
                                           C["bar_text"], 1.1 if f["two"] else 1.15, 0, 0)], x0 + 2 + pe, y0, y1)
            if c["sel"]:
                ops.append(("ring", x0 + 2, y0, x1, y1, C["accent"], 2))
        return ops

    @staticmethod
    def _clamp(fonts, text, f, bold, room):
        if not f["two"]:
            return [fonts.ellipsis(text, f["fs"], bold, room)]
        return fonts.wrap(text, f["fs"], bold, room, max(2, f["lines"]))

    def _info_ops(self, fonts, C, r, t, ref, W, H, k, pad, col_px, info_h):
        """The box (player.js: info)."""
        nn = gm.now_next(r["chan"], t, ref)
        now, nxt = nn["now"], nn["next"]
        big = min(info_h * 0.2, H * 0.06 * k)
        mid = big * 0.75
        left_w = max(col_px, W * 0.22)
        room2 = (W - pad * 2 - left_w - big) * 0.96
        fit_line = lambda x, mx, bold=False: min(mx, room2 / (fonts.width(x, 100, bold) or 1) * 100)
        w0 = gm.words(r["chan"], now["i"]) if now else []
        w1 = gm.words(r["chan"], nxt["i"]) if nxt else []
        h = info_h - H * 0.012
        ops = [("rect", 0, 0, W, _ceil(info_h) + 1, C["bg"]),
               ("rect", pad, 0, pad + left_w, h, mix(C["accent"], C["bar"], 0.18))]
        hid = bool(r.get("hidden"))
        lroom = left_w - 1.4 * big
        ops += _lines_ops(fonts, [([fonts.ellipsis(r["num"], big * 1.2, True, lroom)], big * 1.2, True, False, C["accent"], 1.1, 0, 0),
                                  ([fonts.ellipsis(r["name"], big * 0.55, False, lroom)], big * 0.55, False, False, C["fg"], 1.1, 0, 0)],
                          pad + 0.7 * big, 0, h)
        mx0 = pad + left_w + 2
        box = mix(C["bar"], C["bg"], 0.7)
        ops.append(("rect", mx0, 0, W - pad, h, box))
        room = W - pad - mx0 - 2 * 0.7 * EM
        items = []
        if now:
            when = f"NOW · {hhmm(now['s'])} – {hhmm(now['e'])} · {max(1, -int(-(now['e'] - t) // 60))} min left"
            px = mid * 0.62
            items.append(([self._spaced_cut(fonts, when, px, False, room, 0.06 * px)], px, False, False, C["accent"],
                          1.15, 0.06 * px, 0))
            if w0 and w0[0]:
                px = fit_line(w0[0], big, True)
                items.append(([fonts.ellipsis(w0[0], px, True, room)], px, True, False, C["fg"], 1.15, 0, 0))
            if len(w0) > 1 and w0[1]:
                px = fit_line(w0[1], mid)
                items.append(([fonts.ellipsis(w0[1], px, False, room)], px, False, True, mix(C["fg"], box, 0.9), 1.15, 0, 0))
        nxt_ops = []
        if nxt and w1:
            px = mid * 0.7
            items.append(([""], px, False, False, C["fg"], 1.15, 0, 0.3 * px))
        ops_text = _lines_ops(fonts, items, mx0 + 0.7 * EM, 0, h, gap=0.15 * EM)
        if nxt and w1:                         # NEXT hh:mm, then its words, on the last line
            line = ops_text.pop()
            px = mid * 0.7
            x, base = line[1], line[2]
            lab = f"NEXT {hhmm(nxt['s'])}"
            sp = 0.06 * px
            lw = fonts.width(lab, px) + len(lab) * sp + 0.4 * px + fonts.width(" ", px)
            nxt_ops = [("text", x, base, lab, px, False, False, mix(C["accent"], box, 0.8), sp),
                       ("text", x + lw, base, fonts.ellipsis(" – ".join(w1), px, False, max(0, room - lw)), px, False, False,
                        mix(C["fg"], box, 0.8), 0)]
        return ops + ops_text + nxt_ops

    @staticmethod
    def _spaced_cut(fonts, text, px, bold, room, sp):
        while text and fonts.width(text, px, bold) + len(text) * sp > room:
            text = text[:-2] + "…" if len(text) > 2 else ""
        return text

    # ── Today (player.js drawToday) ─────────────────────────────────────
    def _today(self, display, L, C, fonts, rows, t, ref, W, H, bp, ch):
        n = len(rows)
        b = gm.day_bounds(t)
        if self.enter is None or self.enter["ch"] != ch or self.enter["ds"] != b["ds"]:
            self.enter = {"ch": ch, "t": t, "top": None, "ds": b["ds"]}
        k = gm.scale(L["size"], H)
        per = gm.day_per(W, H, k, n) if n else 1
        pages = max(1, -(-n // per))
        page = gm.day_page(t, pages)
        key = (int(t // 30), b["ds"], page, W, H, repr(L), n, ch)
        first = self.d is None and not isinstance(display, _Unseen)
        if key != self.d_key:
            self.d_key = key
            self.d = self._today_parts(L, C, fonts, rows, t, ref, W, H, bp, k, b, per, page, pages)
        D = self.d
        if self.enter["top"] is None:
            self.enter["top"] = D["nowTop"]
        body_y = D["bodyTop"]
        if D["roll"]:
            p = gm.day_roll_at(t, self.enter["t"], self.enter["top"], D["entH"], D["h"])
            hs, tops = D["hs"], D["tops"]
            a = len(tops) - 1
            while a > 0 and tops[a] > p:
                a -= 1
            off = round(p - tops[a])
            y, i = 0.0, a
            while y - off < D["bodyH"] + 2:
                yy = body_y + round(y) - off
                kk = self.parts.want(display, ("hour", i), fonts, D["sizes"][i], D["rows"][i], first)
                self.parts.draw(display, kk, D["pad"], yy)
                y += hs[i]
                i = (i + 1) % len(hs)
        else:
            y = 0.0
            for i, ops in enumerate(D["rows"]):
                kk = self.parts.want(display, ("hour", i), fonts, D["sizes"][i], ops, first)
                self.parts.draw(display, kk, D["pad"], body_y + round(y))
                y += D["hs"][i]
        for name in ("head", "cols"):
            size, ops, yy = D[name]
            self.parts.draw(display, self.parts.want(display, name, fonts, size, ops, first), 0, yy)

    def _today_parts(self, L, C, fonts, rows, t, ref, W, H, bp, k, b, per, page, pages):
        ds, de = b["ds"], b["de"]
        hours = gm.day_hours(ds, de)
        table = gm.day_table(rows, hours, ds, de, ref)
        D = gm.day_layout(H, k, hours, table, t)
        pad, fs, head_h, col_h, body_h = D["pad"], D["fs"], D["headH"], D["colH"], D["bodyH"]
        ent_h, ent_h1 = D["entH"], D["entH1"]
        h_of = lambda e: ent_h if e["sub"] else ent_h1
        Wi = W - pad * 2
        time_w = fonts.width("00:00", fs * 1.15, True) + fs * 1.4
        shown = list(range(page * per, min(len(rows), page * per + per)))
        ns = max(1, len(shown))
        cw = (Wi - time_w - 2 * ns) / ns
        colx = [time_w + 2 + j * (cw + 2) for j in range(len(shown))]
        out_rows, sizes = [], []
        for hi, hr in enumerate(hours):
            h = D["hs"][hi]
            past, cur = hr["e"] <= t, hr["s"] <= t < hr["e"]
            dim = (lambda c: mix(c, C["bg"], 0.5)) if past else (lambda c: c)
            ops = [("rect", 0, 0, time_w, h - 2, dim(mix(C["accent"], C["bar"], 0.12)))]
            a, _d = fonts.metrics(fs, True)
            lh = _normal(fonts, True) * fs
            ops.append(("text", 0.5 * fs, 0.3 * fs + (lh - a - _d) / 2 + a, hhmm(hr["s"]), fs, True, False,
                        dim(C["accent"] if cur else C["fg"]), 0))
            if cur:
                ops.append(("ring", 0, 0, time_w, h - 2, C["accent"], 2))
            for j, ri in enumerate(shown):
                y = 0.0
                for e in table[hi][ri]:
                    eh = h_of(e) - 2
                    on, gone = e["s"] <= t < e["e"], e["e"] <= t
                    # one opacity, not both: the past hour's rule is the stronger (player.css)
                    al = 0.5 if past and not on else 0.7 if gone else 1.0
                    f = (lambda c, al=al: mix(c, C["bg"], al))
                    ebg = C["now_bar"] if on else C["bar"]
                    x0, x1 = colx[j], colx[j] + cw
                    ops.append(("rect", x0, y, x1, y + eh, f(ebg)))
                    room = cw - fs
                    tm = ("◂ " if e["s"] < hr["s"] else "") + hhmm(e["s"])
                    tmw = fonts.width(tm, fs, True) + 0.2 * fs + fonts.width(" ", fs, True)
                    items = [([""], fs, True, False, C["bar_text"], 1.2, 0, 0)]
                    if e["sub"]:
                        items.append(([fonts.ellipsis(e["sub"], fs * 0.85, False, room)], fs * 0.85, False, False,
                                      f(mix(C["bar_text"], ebg, 0.85)), 1.2, 0, 0))
                    lo = _lines_ops(fonts, items, x0 + 0.5 * fs, y, y + eh)
                    top_line = lo.pop(0)
                    bx, base = top_line[1], top_line[2]
                    if tmw > room:
                        ops.append(("text", bx, base, fonts.ellipsis(tm, fs, True, room), fs, True, False, f(C["accent"]), 0))
                    else:
                        ops.append(("text", bx, base, tm, fs, True, False, f(C["accent"]), 0))
                        ops.append(("text", bx + tmw, base, fonts.ellipsis(e["top"], fs, True, room - tmw), fs, True, False,
                                    f(C["bar_text"]), 0))
                    ops += lo
                    if on:
                        ops.append(("ring", x0, y, x1, y + eh, C["accent"], 2))
                    y += h_of(e)
            out_rows.append(ops)
            sizes.append((round(Wi), _ceil(h)))
        # the title and the day
        dt = time.localtime(t)
        date = f"{DAYS[dt.tm_wday]} {dt.tm_mday} {MONTHS[dt.tm_mon - 1]}" + (f" · {page + 1}/{pages}" if pages > 1 else "")
        room = W * (0.56 if bp == "tc" else 0.78) if bp[0] == "t" else W
        title_fs = min(head_h * 0.62, (room - pad * 2) * 0.6 / (fonts.width(L["title"], 100, True) or 1) * 100)
        hh = pad + head_h + 0.2 * EM            # its padding-top is on top of its height
        ops = [("rect", 0, 0, W, _ceil(hh), C["bg"])]
        lh_t = _normal(fonts, True) * title_fs
        a, d = fonts.metrics(title_fs, True)
        base = pad + 0.2 * EM + (lh_t - a - d) / 2 + a
        hw = room - pad * 2
        dpx = title_fs * 0.55
        # too long for both: each gives up room in proportion to its width (flex-shrink)
        tw, dw = fonts.width(L["title"], title_fs, True), fonts.width(date, dpx)
        over = tw + dw + 0.8 * EM - hw
        if over > 0 and tw + dw:
            tw, dw = tw - over * tw / (tw + dw), dw - over * dw / (tw + dw)
        title = fonts.ellipsis(L["title"], title_fs, True, tw + 0.01)
        ops.append(("text", pad, base, title, title_fs, True, False, C["accent"], 0))
        dx = pad + tw + 0.8 * EM
        ops.append(("text", dx, base, fonts.ellipsis(date, dpx, False, dw + 0.01), dpx, False, False,
                    mix(C["fg"], C["bg"], 0.85), 0))
        head = ((W, _ceil(hh)), ops, 0)
        # the channels across
        cfs = col_h * 0.34
        ch_ = col_h - 2
        cbg = mix(C["accent"], C["bar"], 0.18)
        ops = [("rect", 0, 0, W, _ceil(col_h) + 1, C["bg"]), ("rect", pad, 0, pad + time_w, ch_, cbg)]
        ops += _lines_ops(fonts, [([hhmm(t)], cfs * 1.25, True, False, C["accent"], 1.1, 0, 0)],
                          pad + 0.55 * cfs * 1.25, 0, ch_)
        for j, ri in enumerate(shown):
            r = rows[ri]
            x0 = pad + colx[j]
            ops.append(("rect", x0, 0, x0 + cw, ch_, cbg))
            room = cw - 1.1 * cfs
            hid = bool(r.get("hidden"))
            ops += _lines_ops(fonts, [([fonts.ellipsis(r["num"], cfs * 1.2, True, room)], cfs * 1.2, True, hid, C["accent"], 1.1, 0, 0),
                                      ([fonts.ellipsis(r["name"], cfs * 0.85, False, room)], cfs * 0.85, False, hid, C["fg"], 1.1, 0, 0)],
                              x0 + 0.55 * cfs, 0, ch_)
        if not rows:
            ops += _lines_ops(fonts, [(["No channels yet."], EM, False, False, mix(C["fg"], C["bg"], 0.7), 1.2, 0, 0)],
                              pad + 2 * EM, col_h + 2 * EM, col_h + 4 * EM)
        cols = ((W, _ceil(col_h) + 1 + (int(5 * EM) if not rows else 0)), ops, round(hh))
        return {"rows": out_rows, "sizes": sizes, "hs": D["hs"], "tops": D["tops"], "h": D["h"], "roll": D["roll"],
                "nowTop": D["nowTop"], "entH": ent_h, "bodyTop": round(hh + col_h), "bodyH": body_h, "pad": pad,
                "head": head, "cols": cols}


class _Unseen:
    """A display that shows nothing (prepare): every part is drawn on the thread."""

    def __init__(self, size):
        self.size = size

    def has(self, key) -> bool:
        return False

    def draw_image(self, key, make, x, y, alpha=1.0):
        return (0, 0)


class _Fitter:
    """player.js fitText: the biggest size (≤ max) at which words fit w×h, on one to three lines."""

    def __init__(self, fonts: Fonts, min_fs: float):
        self.fonts, self.min_fs = fonts, min_fs

    def __call__(self, text, w, h, mx, one_line=False, bold=False):
        if not text or w < mx * 0.6:
            return None
        w100 = self.fonts.width(text, 100, bold) or 1
        one = min(mx, h / 1.25, w / w100 * 100)
        least = min(mx, max(self.min_fs, mx * 0.3))
        if one >= mx * 0.75 or one_line:
            return {"fs": max(one, least), "two": False, "lines": 1}
        word100 = max((self.fonts.width(x, 100, bold) or 1) for x in text.split())
        best_fs, best_lines = one, 1
        for k in (2, 3):
            fs = min(mx, h / (k * 1.1 + 0.2), w * k * 0.88 / w100 * 100, w / word100 * 100)
            if fs > best_fs * 1.05:
                best_fs, best_lines = fs, k
        if best_fs >= least:
            return {"fs": best_fs, "two": best_lines > 1, "lines": best_lines}
        if h < least * 1.15:
            return None
        lines = max(1, min(3, int((h / least - 0.2) / 1.1)))
        return {"fs": least, "two": lines > 1, "lines": lines}


def _normal(fonts: Fonts, bold: bool) -> float:
    """line-height: normal, as a multiple of the size."""
    a, d = fonts.metrics(100, bold)
    return (a + d) / 100


def _ceil(x: float) -> int:
    return max(1, int(-(-x // 1)))


def _solid(rgb, w, h):
    from PIL import Image
    return Image.new("RGBA", (max(1, w), max(1, h)), tuple(rgb) + (255,))


def guide_rows(ch_mgr, sentinel: str, extra: list | None = None) -> list[dict]:
    """The guides' rows, as the browser's (guideRows): every numbered
    channel, then the hidden ones named in config.GUIDE_HIDDEN."""
    rows = []
    for n in sorted(ch_mgr.channels):
        c = ch_mgr.channels[n]
        rows.append({"chan": gm.chan_view(c, sentinel), "num": f"{n:02d}", "name": c.name or ""})
    for name in extra or []:
        found = ch_mgr.find_hidden(name)
        if found and not any(r.get("label") == found[0] for r in rows):
            label, c = found
            rows.append({"chan": gm.chan_view(c, sentinel), "num": "", "name": c.name or label,
                         "hidden": True, "label": label})
    return rows
