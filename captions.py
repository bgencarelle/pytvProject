"""
captions.py – .srt captions and caption fonts, shared by both players.

A video's captions are the .srt file with the same name, next to it or in
a "subs" folder beside it (for a link: beside the file it points to):

    Marker 01/01_haru_H264_Marker 1.mov
    Marker 01/subs/01_haru_H264_Marker 1.srt      ← found
    Marker 01/subs/01_haru_H264_Marker 1.en.srt   ← also found (language tag)

Names are compared loosely (case, spaces/punctuation, codec words such as
H264 ignored) when there is no exact match.

The local player draws captions with Pillow; the browser player gets the
same parsed cues from /api/subs/… – one parser, so both show the same text
at the same times.

Fonts: a channel's caption font is a file in movies/fonts/ (.ttf/.otf –
both players can use those), so every machine and every browser uses the
same font.  configure.py lists those, plus the system's fonts, which it
copies into movies/fonts/ when chosen.
"""
from __future__ import annotations

import bisect
import functools
import os
import re
import subprocess
import sys

SUBS_DIRS = ("", "subs", "Subs", "subtitles", "srt")
FONT_DIR = "fonts"                       # inside the movies folder
FONT_RE = re.compile(r"\.(ttf|otf)$", re.IGNORECASE)
DEFAULT_SIZE = 4.5                       # % of the screen height

_TIME = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})(?:[,.](\d{1,3}))?")
_TAG = re.compile(r"<[^>]*>|\{\\[^}]*\}")
_CODEC = re.compile(r"(h264|h265|hevc|x264|x265|prores|avc|hq|final)", re.I)


# ── finding a video's .srt ────────────────────────────────────────────────
def _norm(stem: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _CODEC.sub("", stem.lower()))


@functools.lru_cache(maxsize=256)
def _srt_index(folder: str, mtime: float) -> dict:
    """{stem, lower stem, normalised stem → path} for one folder."""
    idx: dict = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return idx
    for n in sorted(names):
        if not n.lower().endswith(".srt"):
            continue
        stem = n[:-4]
        fp = os.path.join(folder, n)
        for k in (stem, stem.lower(), "~" + _norm(stem)):
            idx.setdefault(k, fp)
        base, dot, lang = stem.rpartition(".")      # name.en.srt
        if dot and 1 <= len(lang) <= 5 and lang.isalpha():
            for k in (base, base.lower(), "~" + _norm(base)):
                idx.setdefault(k, fp)
    return idx


def find_srt(video: str, real: str | None = None) -> str | None:
    """The .srt for *video* (a path; links are followed), or None.
    *real*: its real path, when the caller has it already."""
    real = real or os.path.realpath(video)
    folder = os.path.dirname(real)
    stem = os.path.splitext(os.path.basename(real))[0]
    for sub in SUBS_DIRS:
        d = os.path.join(folder, sub) if sub else folder
        try:
            idx = _srt_index(d, os.stat(d).st_mtime)
        except OSError:
            continue
        for k in (stem, stem.lower(), "~" + _norm(stem)):
            if k in idx:
                return idx[k]
    # the original (and its folder) deleted: captions kept with its copies
    from ordering import copy_srt
    return copy_srt(video)


# ── parsing ───────────────────────────────────────────────────────────────
def _decode(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def _secs(m: re.Match) -> float:
    h, mi, s, ms = m.groups()
    return int(h) * 3600 + int(mi) * 60 + int(s) + int((ms or "0").ljust(3, "0")) / 1000


def parse_srt(text: str) -> list[tuple[float, float, str]]:
    """[(start s, end s, text)], sorted; tags like <i> and {\\an8} removed."""
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = [ln for ln in block.strip("\n").split("\n")]
        for i, ln in enumerate(lines):
            if "-->" in ln:
                a, _, b = ln.partition("-->")
                ma, mb = _TIME.search(a), _TIME.search(b)
                if ma and mb:
                    body = "\n".join(_TAG.sub("", t).strip() for t in lines[i + 1:])
                    body = body.strip()
                    if body:
                        cues.append((_secs(ma), _secs(mb), body))
                break
    cues.sort(key=lambda c: c[0])
    return cues


@functools.lru_cache(maxsize=64)
def _load(path: str, mtime: float) -> tuple:
    with open(path, "rb") as f:
        return tuple(parse_srt(_decode(f.read())))


def cues_for(video: str) -> tuple:
    """Parsed cues for *video* (cached; re-read when the .srt changes)."""
    fp = find_srt(video)
    if not fp:
        return ()
    try:
        return _load(fp, os.path.getmtime(fp))
    except OSError:
        return ()


def cue_at(cues, t: float) -> str | None:
    """Text showing at *t* seconds, or None (overlapping cues: the latest)."""
    i = bisect.bisect_right([c[0] for c in cues], t) - 1
    while i >= 0 and t - cues[i][0] < 60:
        if t < cues[i][1]:
            return cues[i][2]
        i -= 1
    return None


# ── fonts ─────────────────────────────────────────────────────────────────
def font_name(path: str) -> str:
    """'Family Style' from the font file, else its file name."""
    try:
        from PIL import ImageFont
        fam, style = ImageFont.truetype(path, 12).getname()
        return f"{fam} {style}".strip() if style and style not in ("Regular", "Book") else fam
    except Exception:
        return os.path.splitext(os.path.basename(path))[0]


_FACES: dict = {}


def font_faces(path: str) -> dict:
    """The bold, italic and bold italic of *path*'s family, from its own
    folder ({"bold": path, …}; a style the folder hasn't is left out).
    The family is the one the files name inside, not their file names."""
    from PIL import ImageFont
    folder = os.path.dirname(path) or "."
    try:
        key = (folder, os.stat(folder).st_mtime_ns)
    except OSError:
        return {}
    if key not in _FACES:
        styles = {}
        for f in sorted(os.listdir(folder)):
            if f.lower().endswith((".ttf", ".otf")):
                try:
                    fam, style = ImageFont.truetype(os.path.join(folder, f), 12).getname()
                except Exception:
                    continue
                st = (style or "").lower()
                kind = ("bold_italic" if "bold" in st and ("italic" in st or "oblique" in st)
                        else "bold" if st == "bold" else "italic" if st in ("italic", "oblique")
                        else "regular" if st in ("regular", "book", "roman", "normal", "") else None)
                if kind:
                    styles.setdefault((fam, kind), os.path.join(folder, f))
        _FACES.clear()
        _FACES[key] = styles
    styles = _FACES[key]
    try:
        fam = ImageFont.truetype(path, 12).getname()[0]
    except Exception:
        return {}
    return {k: styles[(fam, k)] for k in ("bold", "italic", "bold_italic")
            if (fam, k) in styles and os.path.abspath(styles[(fam, k)]) != os.path.abspath(path)}


def system_font_dirs() -> list[str]:
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return ["/System/Library/Fonts", "/Library/Fonts", f"{home}/Library/Fonts"]
    return ["/usr/share/fonts", "/usr/local/share/fonts",
            f"{home}/.local/share/fonts", f"{home}/.fonts"]


def scan_fonts(dirs: list[str]) -> list[dict]:
    """[{path, name}] for every .ttf/.otf under *dirs* (recursive)."""
    out, seen = [], set()
    for top in dirs:
        for d, subs, files in os.walk(top):
            subs[:] = [s for s in subs if not s.startswith(".")]
            for n in sorted(files):
                if FONT_RE.search(n) and not n.startswith("."):
                    fp = os.path.realpath(os.path.join(d, n))
                    if fp not in seen:
                        seen.add(fp)
                        out.append({"path": fp, "name": font_name(fp)})
    out.sort(key=lambda f: f["name"].lower())
    return out


# ── the words' default font: Century Schoolbook ───────────────────────────
# Words on the video (captions, a channel's title and its second line, the
# words on cards) use it when nothing else is chosen: URW's C059, a free
# Century Schoolbook (Debian/Ubuntu: fonts-urw-base35).  A copy in
# movies/fonts wins; without either, DejaVu Sans as before.
WORDS_FONT = "C059-Roman.otf"
WORDS_FONT_NAME = "Century Schoolbook"
WORDS_COLOR = "#fbde15"                 # yellow, 251 222 21
WORDS_OUTLINE = 6.0                     # black outline, % of the letters' size
_WORDS_FONT_DIRS = ("/usr/share/fonts/opentype/urw-base35", "/usr/share/fonts/urw-base35",
                    "/usr/local/share/fonts", os.path.expanduser("~/.local/share/fonts"),
                    os.path.expanduser("~/Library/Fonts"), "/Library/Fonts", "/opt/homebrew/share/fonts")


def words_font(movies: str) -> str | None:
    """The file of the words' default font (None: not installed)."""
    for d in (os.path.join(movies, FONT_DIR),) + _WORDS_FONT_DIRS:
        fp = os.path.join(d, WORDS_FONT)
        if os.path.isfile(fp):
            return fp
    return None


# ── drawing (local player) ────────────────────────────────────────────────
_DEFAULT_FONTS =("DejaVuSans.ttf", "Arial.ttf", "Helvetica.ttc", "LiberationSans-Regular.ttf")


@functools.lru_cache(maxsize=16)
def pil_font(path: str | None, px: int):
    from PIL import ImageFont
    if path:
        try:
            return ImageFont.truetype(path, px)
        except OSError:
            pass
    for name in _DEFAULT_FONTS:
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            pass
    try:
        fp = subprocess.run(["fc-match", "-f", "%{file}", "sans"], capture_output=True,
                            text=True, timeout=2).stdout.strip()
        if fp:
            return ImageFont.truetype(fp, px)
    except (OSError, subprocess.SubprocessError):
        pass
    return ImageFont.load_default()


def _wrap(text: str, font, max_w: int) -> list[str]:
    lines = []
    for para in text.split("\n"):
        words, cur = para.split(), ""
        for w in words:
            t = f"{cur} {w}".strip()
            if cur and font.getlength(t) > max_w:
                lines.append(cur)
                cur = w
            else:
                cur = t
        lines.append(cur)
    return lines


def _rgba(hex_: str, a: float = 1.0) -> tuple:
    n = int(hex_[1:], 16)
    return (n >> 16 & 255, n >> 8 & 255, n & 255, int(round(a * 255)))


def text_block(lines: list[str], font, color: str, outline_pct: float,
               outline_color: str, align: float = 0.5, bg=(0, 0, 0, 0), pad=(0, 0)):
    """Lines of text with an outline of *outline_pct* % of the font size, lined up left (0), centred (0.5) or right (1), on *bg*."""
    from PIL import Image, ImageDraw
    asc, desc = font.getmetrics()
    em = getattr(font, "size", asc + desc)          # as the browser's em
    stroke = max(1, round(em * outline_pct / 100)) if outline_pct > 0 else 0
    lh = int((asc + desc) * 1.15)
    widths = [int(font.getlength(t)) for t in lines] or [0]
    iw = max(widths) + 2 * stroke + 2 * pad[0]
    ih = lh * len(lines) + 2 * stroke + 2 * pad[1]
    img = Image.new("RGBA", (max(1, iw), max(1, ih)), bg)
    d = ImageDraw.Draw(img)
    inner = iw - 2 * stroke - 2 * pad[0]
    for i, (t, tw) in enumerate(zip(lines, widths)):
        x = pad[0] + stroke + int((inner - tw) * align)
        d.text((x, pad[1] + stroke + i * lh), t, font=font, fill=_rgba(color),
               stroke_width=stroke, stroke_fill=_rgba(outline_color))
    return img


def caption_image(text: str, font_path: str | None, size_pct: float, w: int, h: int,
                  style: dict | None = None):
    """Captions: centred, wrapped to 90 % of the width, in the site's
    colour and outline (movies/pytv.json "caption_style")."""
    style = style or {"color": WORDS_COLOR, "outline_color": "#000000", "outline": WORDS_OUTLINE}
    px = max(10, round(h * size_pct / 100))
    font = pil_font(font_path, px)
    lines = _wrap(text, font, int(w * 0.9))
    return text_block(lines, font, style["color"], style["outline"], style["outline_color"])
