#!/usr/bin/env python3
"""
color_test.py – a page to see which colour tag a browser shows as the local
player does: utilities/testpages/colortest.html, with its clips and
pictures next to it.  The website doesn't serve the test pages; --serve does.

Apple's browsers (Safari, Chrome on macOS, iOS) colour-manage video: a clip
tagged with the BT.709 transfer curve – as cameras, editors and PyTV's web
copies tag it – is shown lighter and washed out (the "gamma shift"), while
the local player (display.py: YCbCr → RGB, no colour management), Linux and
Windows show its values as they are.  The page shows each test picture as
the local player draws it (a PNG, worked out with display.py's own matrix)
next to the same clip with four transfer tags: BT.709 (as now), sRGB, gamma
2.2 and unspecified – the one that looks like the PNG on a device is the
tag for the copies.  Only the tag differs: the pictures are the same bytes.
A second row per picture plays it as Safari and iPhones get the copies –
fragmented, as HLS (hls.py) – with the transfer tag in the H.264 stream
and in the MP4 header's colr box set apart: old, now, both sRGB, neither.

    python3 utilities/color_test.py                   # colour bars + a grey ramp
    python3 utilities/color_test.py --video FILE --at 12   # + a frame of a real video
    python3 utilities/color_test.py --serve [--host ADDR] [--port 8099]
                    # shows the pages there are (nothing made again): this one and
                    # hlstest.html (the timecode clip, movies/.web-test)
    python3 utilities/color_test.py --remove

The files are generated (not in git: .gitignore).
"""
from __future__ import annotations

import argparse
import glob
import html
import io
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PAGES = os.path.join(ROOT, "utilities", "testpages")
W, H = 960, 540
TAGS = [("709", 1, "BT.709 – as the copies are now"), ("srgb", 13, "sRGB"),
        ("g22", 4, "gamma 2.2 (BT.470M)"), ("unspec", 2, "unspecified"),
        ("p3", 13, "sRGB, colours tagged Display P3 – no conversion on a P3 screen")]
P3 = 12                     # colour primaries: SMPTE EG 432-1, Display P3 (D65)


def ff(*args, out=None):
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True)
    if r.returncode:
        sys.exit(f"ffmpeg: {r.stderr.decode()[-400:]}")
    return r.stdout


# the HLS row (Safari and iPhones play the copies as HLS, hls.py): the copy's
# layout, the transfer tag in the H.264 stream and, separately, in the MP4
# header's colr box – the copies now: stream sRGB, box BT.709
HLS_TAGS = [("old", 1, 1, "stream BT.709, header BT.709 – the copies before"),
            ("now", 13, 1, "stream sRGB, header BT.709 – the copies now"),
            ("both", 13, 13, "stream sRGB, header sRGB"),
            ("none", 2, 2, "stream unspecified, header unspecified"),
            ("p3", 13, 13, "sRGB, colours tagged Display P3 (stream and header)")]
FRAG = "+frag_keyframe+delay_moov+default_base_moof+global_sidx"


def set_colr(fp: str, trc: int, prim: int | None = None) -> None:
    """The MP4 header's colr (nclx) transfer field – and primaries, if given – in place."""
    with open(fp, "r+b") as f:
        b = f.read(1 << 16)
        i = b.find(b"colrnclx")
        if i < 0:
            sys.exit(f"{fp}: no colr box")
        f.seek(i + 10)
        f.write(trc.to_bytes(2, "big"))
        if prim is not None:
            f.seek(i + 8)
            f.write(prim.to_bytes(2, "big"))


def make_hls(name: str) -> None:
    import hls
    base = os.path.join(PAGES, f"colortest-{name}-709.mp4")
    for tag, sps, box, _ in HLS_TAGS:
        mp4 = os.path.join(PAGES, f"colortest-{name}-hls-{tag}.mp4")
        ff("-i", base, "-c", "copy", "-bsf:v", f"h264_metadata=transfer_characteristics={sps}"
           + (f":colour_primaries={P3}" if tag == "p3" else ""), "-movflags", FRAG, mp4)
        set_colr(mp4, box, P3 if tag == "p3" else None)
        with open(mp4[:-4] + ".m3u8", "wb") as f:
            f.write(hls.playlist(mp4, os.path.basename(mp4)))


def make_clip(name: str, src: list[str]) -> None:
    """A 2 s clip of *src* (ffmpeg input args), BT.709 / TV range, then the
    same stream with each transfer tag (h264_metadata: no re-encode)."""
    base = os.path.join(PAGES, f"colortest-{name}-709.mp4")
    ff(*src, "-t", "2", "-vf",
       f"scale={W}:{H}:force_original_aspect_ratio=decrease:out_color_matrix=bt709:out_range=tv,"
       f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
       "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709,format=yuv420p",
       "-an", "-c:v", "libx264", "-crf", "12", "-g", "25", "-colorspace", "bt709", "-color_primaries", "bt709",
       "-color_trc", "bt709", "-color_range", "tv", "-movflags", "+faststart", base)
    for tag, n, _ in TAGS[1:]:
        prim = P3 if tag == "p3" else None
        ff("-i", base, "-c", "copy", "-bsf:v", f"h264_metadata=transfer_characteristics={n}"
           + (f":colour_primaries={P3}" if prim else ""),
           "-movflags", "+faststart", os.path.join(PAGES, f"colortest-{name}-{tag}.mp4"))
        set_colr(os.path.join(PAGES, f"colortest-{name}-{tag}.mp4"), n, prim)   # the header's tag too
    # the local player's picture of its frame at 1 s: display.py's matrix on the decoded YCbCr
    import display as D
    from PIL import Image
    raw = ff("-ss", "1", "-i", base, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "yuv444p", "-")
    yuv = np.frombuffer(raw, np.uint8).reshape(3, H, W).astype("f4") / 255
    mat, off = D._yuv_matrix(*D._BT709, False)
    M = np.array(mat, "f4").reshape(3, 3).T
    rgb = np.einsum("ij,jhw->hwi", M, yuv - np.array(off, "f4")[:, None, None])
    img = Image.fromarray((np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB")
    buf = io.BytesIO()
    img.save(buf, "PNG")                 # untagged: shown as sRGB, its values as they are
    with open(os.path.join(PAGES, f"colortest-{name}-local.png"), "wb") as f:
        f.write(buf.getvalue())


MEASURE = r"""<h2>Measured on this device</h2>
<p id=mres>measuring… (keep this page open a few seconds)</p>
<script>
// each colour-bars clip drawn into a canvas, its pixels read back and set
// against the still picture's (the local player's) at the same points: the
// browser's own numbers, sent to the server (client-debug.log)
(async () => {
  const W = 960, H = 540, pts = [];
  for (let i = 0; i < 16; i++) pts.push([Math.round(20 + i * 920 / 15), 405]);           // the grey ramp
  for (let i = 0; i < 9; i++) pts.push([Math.round(53 + i * 106.7), 60]);               // the bars
  const cv = document.createElement('canvas'); cv.width = W; cv.height = H;
  const cx = cv.getContext('2d', {willReadFrequently: true});
  const read = (el) => { cx.clearRect(0, 0, W, H); cx.drawImage(el, 0, 0, W, H);
    return pts.map(([x, y]) => Array.from(cx.getImageData(x, y, 1, 1).data.slice(0, 3))); };
  const img = document.querySelector('img[src="colortest-bars-local.png"]');
  await img.decode();
  const ref = read(img), out = [navigator.userAgent];
  const rows = [];
  for (const v of document.querySelectorAll('video')) {
    const src = v.getAttribute('src') || '';
    if (!src || v.dataset.skip || !src.startsWith('colortest-bars')) continue;
    const name = v.parentNode.querySelector('figcaption').textContent.split(' (')[0];
    if (v.readyState < 2) await new Promise((r) => { v.addEventListener('loadeddata', r, {once: true}); setTimeout(r, 6000); });
    let got;
    try { got = read(v); } catch (e) { rows.push(`${name}: not readable (${e.name})`); out.push(`${src} unreadable ${e.name}`); continue; }
    if (got.every((p) => p[0] + p[1] + p[2] === 0)) { rows.push(`${name}: blank in a canvas`); out.push(`${src} blank`); continue; }
    let d = 0, lg = 0, n = 0;
    got.forEach((p, i) => { for (let c = 0; c < 3; c++) d += Math.abs(p[c] - ref[i][c]); });
    for (let i = 2; i < 15; i++) { const a = ref[i][1] / 255, b = got[i][1] / 255; if (a > .03 && b > .03 && a < .97) { lg += Math.log(b) / Math.log(a); n++; } }
    const diff = d / (got.length * 3), g = n ? lg / n : NaN;
    rows.push(`${name}: off by ${diff.toFixed(1)} on average; greys as the local player's to the power ${g.toFixed(3)}`);
    out.push(`${src} diff ${diff.toFixed(2)} pow ${g.toFixed(4)} ref ${JSON.stringify(ref.slice(0, 16).map((p) => p[1]))} got ${JSON.stringify(got.map((p) => p.join('/')))}`);
  }
  document.getElementById('mres').innerHTML = rows.map((r) => r.replace(/&/g, '&amp;').replace(/</g, '&lt;')).join('<br>') + '<br>(sent to the server – nothing more to do)';
  fetch('/api/log?s=colortest&l=' + encodeURIComponent(out.join('\n')));
})();
</script>
"""


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PyTV colour test</title>
<style>
 body {{ background: #222; color: #eee; font: 15px/1.4 system-ui, sans-serif; margin: 1em; }}
 h2 {{ font-size: 1.05em; margin: 1.2em 0 .4em; }}
 .row {{ display: flex; flex-wrap: wrap; gap: 10px; }}
 figure {{ margin: 0; width: min(46vw, 480px); }}
 figure img, figure video {{ width: 100%; display: block; background: #000; }}
 figcaption {{ font-size: .9em; padding: .2em 0; }}
 .ref figcaption {{ font-weight: bold; }}
 p {{ max-width: 46em; }}
</style></head><body>
<h1 style="font-size:1.3em">Which clip looks like the local player?</h1>
<p>The first picture of each row is what the local player shows (its own colour
conversion). The clips after it are the same picture with only the colour tag
changed. On this device, which clip looks like the first picture &ndash; not
lighter, not darker? Compare the grey steps and the black.</p>
{rows}
<p style="opacity:.7">{ua}</p>
<script>
document.querySelector('p:last-of-type').textContent = navigator.userAgent;
if (!document.createElement('video').canPlayType('application/vnd.apple.mpegurl'))
  for (const v of document.querySelectorAll('video.hls'))
    {{ v.parentNode.querySelector('figcaption').textContent += ' (this browser has no HLS: not shown)';
      v.removeAttribute('src'); v.dataset.skip = '1'; v.load(); }}
</script>
{measure}</body></html>
"""


def serve(host: str, port: int, movies: str) -> int:
    """The test pages, their clips and the timecode clip, until Ctrl-C."""
    import http.server
    import time
    import urllib.parse
    import web_player as wp

    class Pages(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_HEAD(self):
            self.do_GET(head=True)

        def do_GET(self, head: bool = False):
            u = urllib.parse.urlparse(self.path)
            name = os.path.basename(urllib.parse.unquote(u.path))
            stem, ext = os.path.splitext(name)
            if u.path == "/api/time":
                wp._json(self, {"t": time.time()}, head)
            elif u.path == "/api/log":               # what the page measured on that device
                print("\n".join(urllib.parse.parse_qs(u.query).get("l", [""])).encode(
                    "ascii", "backslashreplace").decode(), flush=True)
                wp._json(self, {}, head)
            elif u.path.startswith("/hls-test/") and stem.isdigit() and ext in (".mp4", ".m3u8"):
                fp = os.path.join(movies, ".web-test", f"timecode [{stem}p].mp4")
                if ext == ".mp4":
                    wp._file(self, fp, head)
                else:
                    wp._playlist(self, fp, f"/hls-test/{stem}.mp4", head)
            elif u.path == f"/{name}" and name in os.listdir(PAGES):
                wp._file(self, os.path.join(PAGES, name), head)
            else:
                self.send_error(404, "Not found")

        def log_message(self, *_):
            pass

    with http.server.ThreadingHTTPServer((host, port), Pages) as srv:
        for page in sorted(f for f in os.listdir(PAGES) if f.endswith(".html")):
            print(f"http://{host}:{srv.server_address[1]}/{page}", flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", help="also a frame of this video")
    ap.add_argument("--at", type=float, default=10.0, help="its time, s (default 10)")
    ap.add_argument("--remove", action="store_true", help="remove the page and its files")
    ap.add_argument("--serve", action="store_true", help="show the pages made before, until Ctrl-C")
    ap.add_argument("--host", default="127.0.0.1", help="with --serve: the address to listen on (default: this machine only)")
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--movies", default=os.path.join(ROOT, "movies"), help="with --serve: where .web-test is")
    a = ap.parse_args()
    if a.serve:
        return serve(a.host, a.port, a.movies)
    for fp in glob.glob(os.path.join(PAGES, "colortest*")):
        os.remove(fp)
    if a.remove:
        print("removed utilities/testpages/colortest*")
        return 0
    contents = [("bars", "colour bars and a grey ramp", [
        "-f", "lavfi", "-i", f"smptehdbars=size={W}x{H // 2}:rate=25",
        "-f", "lavfi", "-i", f"color=c=black:size={W}x{H // 2}:rate=25",
        "-filter_complex", "[1:v]geq=lum='X/W*255':cb=128:cr=128[r];[0:v][r]vstack"])]
    if a.video:                                        # one frame of it, held (a still: easy to compare)
        contents.append(("picture", os.path.basename(a.video),
                         ["-ss", str(a.at), "-i", a.video,
                          "-filter_complex", "[0:v]trim=end_frame=1,loop=loop=60:size=1:start=0,setpts=N/25/TB"]))
    rows = []
    for name, label, src in contents:
        if "-filter_complex" in src:                   # stacked inputs: render to a plain clip first
            i = src.index("-filter_complex")
            tmp = os.path.join(PAGES, f"colortest-{name}-src.mkv")
            ff(*src[:i], "-filter_complex", src[i + 1], "-t", "2", "-r", "25", "-an", "-c:v", "ffv1", tmp)
            make_clip(name, ["-i", tmp])
            os.remove(tmp)
        else:
            make_clip(name, src)
        figs = [f'<figure class="ref"><img src="colortest-{name}-local.png" alt="">'
                f'<figcaption>the local player</figcaption></figure>']
        for k, (tag, n, what) in enumerate(TAGS, 1):
            figs.append(f'<figure><video src="colortest-{name}-{tag}.mp4" muted playsinline autoplay loop>'
                        f'</video><figcaption>{k}. {html.escape(what)}</figcaption></figure>')
        rows.append(f"<h2>{html.escape(label)}</h2><div class=row>{''.join(figs)}</div>")
        make_hls(name)
        figs = [f'<figure class="ref"><img src="colortest-{name}-local.png" alt="">'
                f'<figcaption>the local player</figcaption></figure>']
        for k, (tag, _, _, what) in enumerate(HLS_TAGS, 1):
            figs.append(f'<figure><video class=hls src="colortest-{name}-hls-{tag}.m3u8" muted playsinline '
                        f'autoplay loop></video><figcaption>H{k}. {html.escape(what)}</figcaption></figure>')
        rows.append(f"<h2>{html.escape(label)} – as the player plays it in Safari / iPhone (HLS)</h2>"
                    f"<div class=row>{''.join(figs)}</div>")
    with open(os.path.join(PAGES, "colortest.html"), "w", encoding="utf-8") as f:
        f.write(PAGE.format(rows="\n".join(rows), ua="", measure=MEASURE))
    print("wrote utilities/testpages/colortest.html (to see it: --serve) and its clips:")
    for fp in sorted(glob.glob(os.path.join(PAGES, "colortest*"))):
        print(f"  {os.path.basename(fp):34} {os.path.getsize(fp) / 1024:7.0f} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
