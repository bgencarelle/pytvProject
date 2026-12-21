#!/usr/bin/env python3
"""
test_channels_missing.py – `utilities/channels_sync.py missing`: which files
the channels need at a quality, and which of them some plain folders lack.

Makes small test videos (ffmpeg) in a throw-away movies folder – three
1280×720 (with 480p copies, utilities/web_copies.py) and one 640×480 (no
bigger than 480: it plays its original at 480 too) – and runs the real
command on it:  complete / missing, --bundle (an export folder) next to
the movies folder itself, files of the same name and size (ambiguous),
--quality 480 (the copies, and the small original) and source (the
originals), --json, the exit codes 0 / 1 / 2, and that nothing is written
anywhere – the movies folder, the searched folders, the export.

    python3 utilities/test_channels_missing.py

Needs ffmpeg.  Exit code 0 = all pass.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
CLI = [sys.executable, os.path.join(ROOT, "utilities", "channels_sync.py"), "missing"]
fails = 0


def check(what: str, ok: bool, detail: str = "") -> None:
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if detail else ""))
    fails += not ok


def clip(fp: str, size: str, seed: int) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc2=size={size}:rate=25:duration=2", "-f", "lavfi", "-i",
                    f"anoisesrc=seed={seed}:duration=2", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", fp], check=True)


def tree(*tops) -> dict:
    """Every file and folder under *tops*: path → (size, mtime_ns)."""
    out = {}
    for top in tops:
        for dp, dns, fns in os.walk(top):
            for n in dns + fns:
                p = os.path.join(dp, n)
                st = os.lstat(p)
                out[p] = (st.st_size, st.st_mtime_ns)
    return out


def run(*args) -> tuple[int, str]:
    r = subprocess.run(CLI + list(args), capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def js(*args) -> tuple[int, dict | None]:
    code, out = run(*args, "--json")
    try:
        return code, json.loads(out)
    except ValueError:
        return code, None


def names(items) -> set[str]:
    return {os.path.basename(n["want"]) for n in items}


def setup(t: str) -> dict:
    lib = os.path.join(t, "library", "shows")
    movies = os.path.join(t, "movies")
    os.makedirs(lib)
    for d in ("chan_01", "hidden/EMC"):
        os.makedirs(os.path.join(movies, d))
    vids = {"a.mp4": "1280x720", "b.mp4": "1280x720", "c.mp4": "1280x720", "small.mp4": "640x480"}
    for i, (n, size) in enumerate(vids.items()):
        clip(os.path.join(lib, n), size, i + 1)
    for n in ("a.mp4", "b.mp4", "small.mp4"):
        os.symlink(os.path.join(lib, n), os.path.join(movies, "chan_01", n))
    os.symlink(os.path.join(lib, "c.mp4"), os.path.join(movies, "hidden", "EMC", "c.mp4"))
    from playlist_builder import build_all_playlists
    with contextlib.redirect_stdout(io.StringIO()):
        build_all_playlists(movies)
    subprocess.run([sys.executable, os.path.join(ROOT, "utilities", "web_copies.py"), "--movies", movies,
                    "--rungs", "480", "--min-free", "0"], check=True, capture_output=True)
    export = os.path.join(t, "export")
    import channel_bundle as cb
    with contextlib.redirect_stdout(io.StringIO()):
        cb.export_folder(movies, export, videos="480")
    return {"movies": movies, "lib": lib, "export": export}


def main() -> int:
    if not shutil.which("ffmpeg"):
        print("ffmpeg not found")
        return 2
    t = tempfile.mkdtemp()
    try:
        p = setup(t)
        movies, lib, export = p["movies"], p["lib"], p["export"]
        orig_names = {"a.mp4", "b.mp4", "c.mp4", "small.mp4"}

        # plain folders to search: the originals elsewhere, and the 480p copies elsewhere
        usb = os.path.join(t, "usb")
        shutil.copytree(os.path.dirname(lib), os.path.join(usb, "videos"))
        copies_usb = os.path.join(t, "usb-copies")
        shutil.copytree(os.path.join(export, "pytv-copies"), copies_usb)
        before = tree(t)

        print("source: the originals")
        code, r = js(usb, "--movies", movies, "--quality", "source")
        check("complete → exit 0", code == 0 and r and r["complete"], f"exit {code}")
        check("every original found, nothing else asked for",
              r and names(r["found"]) == orig_names and all(n["kind"] == "original" for n in r["found"]))
        check("both channels, the hidden one too", r and set(r["channels"]) == {"chan_01", "hidden/EMC"})
        code, r = js(copies_usb, "--movies", movies, "--quality", "source")
        check("copies don't stand in for originals → exit 1", code == 1 and r and names(r["missing"]) == orig_names,
              f"exit {code}")

        print("480: the copies (and an original no bigger than 480)")
        code, r = js(copies_usb, "--movies", movies, "--quality", "480")
        kinds = {os.path.basename(n["want"]): n["kind"] for n in (r or {}).get("found", []) + (r or {}).get("missing", [])}
        check("the 1280×720 videos need their 480p copy", r and all(
            k == "480p copy" for n, k in kinds.items() if "small" not in n) and len(kinds) == 4, str(kinds))
        check("the 640×480 one needs its original", r and any(
            "small" in n and k == "original" for n, k in kinds.items()))
        check("copies only: the small original missing → exit 1",
              code == 1 and r and names(r["missing"]) == {"small.mp4"}, f"exit {code}")
        code, r = js(copies_usb, usb, "--movies", movies, "--quality", "480")
        check("copies + originals → complete, exit 0", code == 0 and r and r["complete"], f"exit {code}")
        code, r = js(usb, "--movies", movies, "--quality", "480")
        check("originals only: the three copies missing", code == 1 and r and len(r["missing"]) == 3)

        print("--bundle: an export's channels, not the movies folder's")
        code_m, rm = js(copies_usb, usb, "--movies", movies, "--quality", "480")
        code_b, rb = js(copies_usb, usb, "--bundle", export, "--movies", os.path.join(t, "nowhere"), "--quality", "480")
        check("export → complete, exit 0", code_b == 0 and rb and rb["complete"], f"exit {code_b}")
        check("the export needs the same files as the movies folder",
              rm and rb and names(rm["found"]) == names(rb["found"]) and rb["from"] == "export")
        code, r = js(copies_usb, "--bundle", os.path.join(export, "channels.zip"), "--quality", "480")
        check("the zip alone (no copies.json): which copies exist is unknown, so the originals",
              code == 1 and r and names(r["missing"]) == orig_names and all(
                  n["kind"] == "original" for n in r["missing"]), f"exit {code}")

        print("--channels")
        code, r = js(usb, "--movies", movies, "--quality", "source", "--channels", "EMC")
        check("only hidden/EMC → only c.mp4", code == 0 and r and names(r["found"]) == {"c.mp4"}, f"exit {code}")

        print("missing and ambiguous")
        gone = os.path.join(t, "usb-part")
        shutil.copytree(usb, gone)
        os.remove(os.path.join(gone, "videos", "shows", "b.mp4"))
        code, r = js(gone, "--movies", movies, "--quality", "source")
        b = next((n for n in (r or {}).get("missing", []) if n["want"].endswith("b.mp4")), None)
        check("one missing → exit 1, named with size and channel",
              code == 1 and b is not None and b["size"] and b["channels"] == ["chan_01"], f"exit {code}")
        code, text = run(gone, "--movies", movies, "--quality", "source")
        check("the text report names it", "missing" in text and "b.mp4" in text and text.strip().endswith("incomplete"))

        amb = os.path.join(t, "usb-two")
        for sub in ("x", "y"):
            os.makedirs(os.path.join(amb, sub))
            shutil.copy(os.path.join(lib, "a.mp4"), os.path.join(amb, sub, "a.mp4"))
        code, r = js(amb, "--movies", movies, "--quality", "source", "--channels", "1")
        a = next((n for n in (r or {}).get("ambiguous", []) if n["want"].endswith("a.mp4")), None)
        check("two of the same name and size → ambiguous, not found",
              a is not None and len(a["candidates"]) == 2 and "a.mp4" not in names(r["found"]))
        check("ambiguous is not complete → exit 1", code == 1 and r and not r["complete"], f"exit {code}")
        os.makedirs(os.path.join(amb, "library", "shows"))
        shutil.copy(os.path.join(lib, "a.mp4"), os.path.join(amb, "library", "shows", "a.mp4"))
        code, r = js(amb, "--movies", movies, "--quality", "source", "--channels", "1")
        check("a third one with the original's path tail → found, not ambiguous",
              r and "a.mp4" in names(r["found"]) and not any(n["want"].endswith("a.mp4") for n in r["ambiguous"]))
        other = os.path.join(t, "usb-other")
        os.makedirs(other)
        with open(os.path.join(other, "c.mp4"), "wb") as f:
            f.write(b"not the same file")
        code, r = js(other, "--movies", movies, "--quality", "source", "--channels", "EMC")
        c = next((n for n in (r or {}).get("missing", []) if n["want"].endswith("c.mp4")), None)
        check("same name, another size → missing, with the look-alike named",
              c is not None and c["other_size"] == [os.path.join(other, "c.mp4")])

        print("bad input → exit 2")
        check("no folders", run("--movies", movies)[0] == 2)
        check("a folder that isn't there", run(os.path.join(t, "nope"), "--movies", movies)[0] == 2)
        check("no movies folder, no bundle", run(usb, "--movies", os.path.join(t, "nowhere"))[0] == 2)
        junk = os.path.join(t, "junk.zip")
        with open(junk, "wb") as f:
            f.write(b"not a zip")
        check("a bundle that isn't an export", run(usb, "--bundle", junk)[0] == 2)
        check("a channel that isn't there", run(usb, "--movies", movies, "--channels", "9")[0] == 2)
        os.remove(junk)

        print("nothing written")
        after = tree(t)
        changed = sorted(set(before) ^ set(after) | {k for k in before.keys() & after.keys() if before[k] != after[k]})
        made = {os.path.join(t, d) for d in ("usb-part", "usb-two", "usb-other")}
        changed = [c for c in changed if not any(c == m or c.startswith(m + os.sep) for m in made)]
        check("movies folder, searched folders and export untouched", not changed, ", ".join(changed[:5]))

        pl = os.path.join(movies, "chan_01", "playlist.json")
        os.remove(pl)
        before = tree(movies)
        code, r = js(usb, "--movies", movies, "--quality", "source")
        check("a channel without playlist.json: still nothing written",
              not os.path.exists(pl) and tree(movies) == before)
        check("… and its videos still counted", code == 0 and r and names(r["found"]) == orig_names, f"exit {code}")
    finally:
        shutil.rmtree(t)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
