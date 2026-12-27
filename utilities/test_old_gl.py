#!/usr/bin/env python3
"""
test_old_gl.py – the local player on old graphics (legacy_gl.py: OpenGL ES
2.0 as on a Raspberry Pi 3, and OpenGL 2.1) draws what it draws on new ones.

    python3 utilities/test_old_gl.py            # needs Xvfb; about 20 s

The same scenes – a video in both colour matrices, padded rows, an RGBA
frame, tuning in, text half transparent, a fade, a 4:3 screen – are drawn
in a window with each, and compared pixel by pixel.  Then a driver that has
nothing newer (Mesa told to say so): the player must find the old path by
itself.  Last, the whole player there (test_movies/, make_test_media.py): a
channel change plays static_video.mp4, made beforehand, and then the channel.
Says nothing about how fast a Pi draws.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIZE = (640, 400)


def scenes(out: str) -> None:           # in a process of its own, one per context
    sys.path.insert(0, ROOT)
    import numpy as np
    from display import Display, Gst, text_image, get_font
    Gst.init(None)
    d = Display(False, SIZE)
    print("CONTEXT", "old" if d.legacy else "new", d.ctx.info["GL_VERSION"], flush=True)

    def sample(fmt, w, h, colorimetry="bt709"):
        caps = f"video/x-raw,format={fmt},width={w},height={h},framerate=25/1"
        if fmt == "I420":
            caps += f",colorimetry={colorimetry}"
        p = Gst.parse_launch(f"videotestsrc num-buffers=1 pattern=smpte ! {caps} ! appsink name=s sync=false")
        p.set_state(Gst.State.PLAYING)
        s = p.get_by_name("s").emit("pull-sample")
        p.set_state(Gst.State.NULL)
        return s
    words = lambda: text_image(["Channel 7 · Größe", "it is 12:34"], get_font(28), (255, 220, 30, 255), pad=(12, 6))  # noqa: E731
    got = {}

    def shot(name, draw):
        d.begin()
        draw()
        (raw, (w, h)) = d.read_pixels()
        got[name] = np.frombuffer(raw, np.uint8).reshape(h, w, 4)[..., :3]
        d.present()
    hd, sd, odd, rgba = sample("I420", 640, 360), sample("I420", 320, 240, "bt601"), sample("I420", 318, 238), sample("RGBA", 320, 240)
    shot("video", lambda: d.draw_video(hd))
    shot("SD colours", lambda: d.draw_video(sd))
    shot("padded rows", lambda: d.draw_video(odd))
    shot("RGBA", lambda: d.draw_video(rgba))
    shot("text", lambda: (d.draw_video(hd), d.draw_image("w", words, 40, 60), d.draw_image("w", words, 200, 200, 0.5)))
    shot("fade", lambda: (d.draw_video(hd), d.shade(0.4)))
    d.set_tune(0.3, 0.4, 0.8, 0.6, 0.25)
    shot("tuning in", lambda: d.draw_video(hd))
    d.set_tune()
    d.set_shape({"aspect": "4:3", "fit": "cover"})
    shot("4:3, filled", lambda: d.draw_video(hd))
    big = lambda: __import__("PIL.Image").Image.new("RGBA", (5000, 20), (200, 40, 90, 255))  # noqa: E731
    if d.legacy:                        # more than the chip takes: made smaller, not an error
        d.ctx.max_texture = 2048
        shot("very wide", lambda: d.draw_image("b", big, 0, 0))
        assert got["very wide"][-5, 5].tolist() == [200, 40, 90], got["very wide"][-5, 5]
        del got["very wide"]
    err = d.ctx.gl.GetError() if d.legacy else 0
    assert not err, hex(err)
    np.savez(out, **got)
    d.close()


def main() -> int:
    import numpy as np
    r, w = os.pipe()
    xvfb = subprocess.Popen(["Xvfb", "-displayfd", str(w), "-screen", "0", "800x600x24", "-nolisten", "tcp"],
                            pass_fds=(w,), stderr=subprocess.DEVNULL)
    os.close(w)
    bad = 0

    def check(ok, what):
        nonlocal bad
        bad += not ok
        print(("ok   " if ok else "FAIL ") + what, flush=True)
    try:
        show = ":" + os.read(r, 20).decode().strip()
        with tempfile.TemporaryDirectory(prefix="pytv-oldgl-") as t:
            def run(name, **env):
                e = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "PYTV_OLD_GL", "PYTV_HEADLESS")}
                p = subprocess.run([sys.executable, os.path.abspath(__file__), "--scenes", f"{t}/{name}.npz"], text=True,
                                   env={**e, "DISPLAY": show, "XDG_SESSION_TYPE": "x11", **env}, capture_output=True, timeout=60)
                m = re.search(r"^CONTEXT (\w+) (.*)$", p.stdout, re.M)
                if p.returncode or not m:
                    print((p.stdout + p.stderr)[-1500:])
                    return None, "", {}
                return m[1], m[2], dict(np.load(f"{t}/{name}.npz"))
            kind, ver, want = run("new")
            check(kind == "new", f"a machine with new graphics uses them ({ver})")
            for name, what, env in (
                    ("es", "OpenGL ES 2.0", {"PYTV_OLD_GL": "es"}), ("gl", "OpenGL 2.1", {"PYTV_OLD_GL": "gl"}),
                    ("pi3", "a driver with ES 2.0 and GL 2.1 only", {"MESA_GL_VERSION_OVERRIDE": "2.1", "MESA_GLES_VERSION_OVERRIDE": "2.0",
                                                                    "MESA_GLSL_VERSION_OVERRIDE": "120"})):
                kind, ver, got = run(name, **env)
                check(kind == "old", f"{what}: the old path is used ({ver})")
                for k in want if got else ():
                    diff = np.abs(want[k].astype(int) - got[k].astype(int))
                    check(want[k].max() > 60 and (diff > 3).mean() < 0.002,
                          f"  {k}: the same picture (biggest difference {diff.max()}, {(diff > 3).mean() * 100:.2f} % of the values off)")
        if os.path.isfile(os.path.join(ROOT, "test_movies", "static_video.mp4")):
            def player(**env):
                p = subprocess.run([sys.executable, "-W", "ignore", os.path.join(ROOT, "utilities", "test_static_live.py"), "--child", "old-gl"],
                                   env={**os.environ, "DISPLAY": show, "XDG_SESSION_TYPE": "x11", "PYTV_OLD_GL": "es", **env},
                                   capture_output=True, text=True, timeout=60)
                line = next((x for x in p.stdout.splitlines() if x.startswith("JSON")), None)
                check(line is not None and "old graphics" in p.stdout, "the whole player runs on old graphics" + ("" if line else (p.stdout + p.stderr)[-900:]))
                return json.loads(line[4:]) if line else None

            def static_shown(o):
                sw = o["switch_at"]
                snow = [f for f in o["frames"] if f[1] == "static"]
                check(any(n == "static_video.mp4" for t_, n in o["opens"] if t_ >= sw - 0.1), "  a change opens the static made beforehand")
                check(snow and max(f[2] for f in snow) > 20, f"  it is on screen ({len(snow)} frames)")
            o = player()
            if o:
                check(not o["gpu"], "  the static isn't drawn live")
                static_shown(o)
                after = [f for f in o["frames"] if f[1] == "normal" and f[0] > o["switch_at"] + 1]
                check(after and after[-1][2] > 5, "  then the next channel's picture")
                e = sorted(abs(x) for x in o["pos_err"])
                check(e and e[len(e) // 2] < 60, f"  at its place in the schedule (median {e[len(e) // 2] if e else '-'} ms off)")
            with tempfile.TemporaryDirectory(prefix="pytv-oldgl-") as t:       # a machine that has no static of its own
                for n in os.listdir(os.path.join(ROOT, "test_movies")):
                    if not n.startswith("static_video"):
                        os.symlink(os.path.join(ROOT, "test_movies", n), os.path.join(t, n))
                o = player(PYTV_TEST_MOVIES=t)
                if o:
                    print("     (no static_video.mp4 in its movies folder: PyTV's own, media/)")
                    static_shown(o)
        else:
            print("skip the whole player: no test_movies/ (utilities/make_test_media.py)")
    finally:
        xvfb.terminate()
        xvfb.wait()
    print("PASS" if not bad else f"{bad} FAILED")
    return bool(bad)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--scenes"]:
        scenes(sys.argv[2])
    else:
        sys.exit(main())
