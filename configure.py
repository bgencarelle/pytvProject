#!/usr/bin/env python3
"""
configure.py – choose each channel's videos in a web page, then close it.

    python3 configure.py                         # library = the movies folder
    python3 configure.py --library ~/Videos --library /srv/films

It prints a one-time link.  In the page, browse the library, add files or
whole folders to channels (the same file may be in as many channels as you
like) and press "Finish": the changes are saved, playlists are rebuilt and
the page goes away – the server exits.  To change channels again, run
configure.py again; nothing stays listening in between.

How channels are stored – nothing new for the players to learn:
  each channel is still a chan_<n> folder in the movies folder.  A video you
  add is a *link* (symlink) in that folder pointing at the library file, so
  one file serves many channels without copies.  Links are relative when
  the file is inside the movies folder (so copying the whole folder with
  rsync -a, or to a Pi, keeps them working).  Files really stored in a
  chan_<n> folder are shown but never deleted or moved.

Order within a channel is alphabetical, as before.

Safety:
  * listens on 127.0.0.1 by default.  On a server, reach it through SSH:
        ssh -L 8190:127.0.0.1:8190 you@server
    then open the printed link on your own computer;
  * every request needs the random token in the printed link;
  * only files inside the library folders can be linked;
  * it exits by itself after --idle-minutes (default 30) without use.
"""
from __future__ import annotations

import argparse
import hmac
import http.server
import json
import os
import re
import secrets
import socketserver
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "utilities"))

import config                                       # noqa: E402
from faststart import is_faststart                  # noqa: E402

CHAN_RE = re.compile(r"^chan_(\d+)$", re.IGNORECASE)
VIDEO_RE = re.compile(r"\.(mkv|mp4|mov|avi|webm|flv)$", re.IGNORECASE)
PAGE = os.path.join(HERE, "configure.html")
MAX_CHANNEL = 999


# ── paths ──────────────────────────────────────────────────────────────────
class Library:
    def __init__(self, movies: str, extra: list[str]):
        self.movies = os.path.realpath(movies)
        roots = [self.movies] + [os.path.realpath(p) for p in extra]
        self.roots = list(dict.fromkeys(roots))       # unique, keep order

    @staticmethod
    def _inside(path: str, root: str) -> bool:
        try:
            return os.path.commonpath([path, root]) == root
        except ValueError:
            return False

    def allowed(self, real: str) -> bool:
        return any(self._inside(real, r) for r in self.roots)

    def resolve(self, root: int, rel: str) -> str:
        """Library path → real path, or ValueError if outside the library."""
        if not (0 <= root < len(self.roots)):
            raise ValueError("unknown library folder")
        rel = rel.strip("/")
        if any(p in ("..",) for p in rel.split("/")):
            raise ValueError("bad path")
        real = os.path.realpath(os.path.join(self.roots[root], rel))
        if not self.allowed(real):
            raise ValueError("outside the library")
        return real

    def locate(self, real: str) -> dict | None:
        """Real path → {root, rel} for the page, if inside the library."""
        for i, r in enumerate(self.roots):
            if self._inside(real, r):
                return {"root": i, "rel": os.path.relpath(real, r)}
        return None

    def chan_dirs(self) -> dict[int, str]:
        out = {}
        for ent in os.scandir(self.movies):
            m = CHAN_RE.match(ent.name)
            if m and ent.is_dir(follow_symlinks=False):
                out.setdefault(int(m.group(1)), ent.path)
        return out


def _videos(d: str):
    for name in sorted(os.listdir(d)):
        if VIDEO_RE.search(name) and not name.startswith("."):
            yield name, os.path.join(d, name)


# ── state / listing ────────────────────────────────────────────────────────
def state(lib: Library) -> dict:
    chans = {}
    for ch, d in sorted(lib.chan_dirs().items()):
        items = []
        for name, fp in _videos(d):
            link = os.path.islink(fp)
            real = os.path.realpath(fp)
            ok = os.path.isfile(real)
            items.append({
                "name": name,
                "kind": ("link" if ok else "broken") if link else "file",
                "real": real,
                "src": lib.locate(real),
            })
        chans[str(ch)] = items
    return {
        "movies": lib.movies,
        "roots": [{"id": i, "path": r,
                   "label": "movies" if i == 0 else os.path.basename(r) or r}
                  for i, r in enumerate(lib.roots)],
        "channels": chans,
    }


def listing(lib: Library, root: int, rel: str) -> dict:
    d = lib.resolve(root, rel)
    if not os.path.isdir(d):
        raise ValueError("not a folder")
    dirs, vids = [], []
    for ent in sorted(os.scandir(d), key=lambda e: e.name.lower()):
        if ent.name.startswith("."):
            continue
        real = os.path.realpath(ent.path)
        if not lib.allowed(real):
            continue
        if os.path.isdir(real):
            dirs.append(ent.name)
        elif VIDEO_RE.search(ent.name) and os.path.isfile(real):
            vids.append({"name": ent.name, "real": real,
                         "size": os.path.getsize(real),
                         "faststart": is_faststart(real)})
    rel = os.path.relpath(d, lib.roots[root])
    return {"root": root, "path": "" if rel == "." else rel,
            "dirs": dirs, "videos": vids}


# ── applying a plan ────────────────────────────────────────────────────────
def _link_target(lib: Library, real: str, chan_dir: str) -> str:
    if Library._inside(real, lib.movies):
        return os.path.relpath(real, os.path.realpath(chan_dir))
    return real


def apply(lib: Library, plan: dict) -> list[str]:
    """plan = {"<ch>": [{"keep": name} | {"root": i, "rel": path}, …]}"""
    notes = []
    want: dict[int, list] = {}
    for k, entries in plan.items():
        ch = int(k)
        if not (0 <= ch <= MAX_CHANNEL):
            raise ValueError(f"channel {ch} out of range")
        want[ch] = entries

    dirs = lib.chan_dirs()
    for ch in sorted(set(dirs) | set(want)):
        entries = want.get(ch, [])
        d = dirs.get(ch) or os.path.join(lib.movies, f"chan_{ch:02d}")
        keep = {e["keep"] for e in entries if "keep" in e}
        add = []
        for e in entries:
            if "keep" in e:
                continue
            real = lib.resolve(int(e["root"]), str(e["rel"]))
            if not (os.path.isfile(real) and VIDEO_RE.search(real)):
                raise ValueError(f"not a video: {e['rel']}")
            add.append(real)

        have = {}                                  # real path → name
        if os.path.isdir(d):
            for name, fp in _videos(d):
                real = os.path.realpath(fp)
                if not os.path.islink(fp):
                    have[real] = name
                    if name not in keep:
                        notes.append(f"channel {ch}: {name} is a real file "
                                     "in the folder – left in place")
                elif name in keep or real in add and real not in have:
                    have[real] = name
                else:
                    os.remove(fp)                  # only ever links

        new = [r for r in dict.fromkeys(add) if r not in have]
        if new:
            os.makedirs(d, exist_ok=True)
        for real in new:
            base, ext = os.path.splitext(os.path.basename(real))
            name, n = base + ext, 2
            while os.path.lexists(os.path.join(d, name)):
                name, n = f"{base} ({n}){ext}", n + 1
            os.symlink(_link_target(lib, real, d), os.path.join(d, name))

        if os.path.isdir(d) and not any(True for _ in _videos(d)):
            pl = os.path.join(d, "playlist.json")
            if os.path.isfile(pl):
                os.remove(pl)
            try:
                os.rmdir(d)
                notes.append(f"channel {ch}: removed (empty)")
            except OSError:
                notes.append(f"channel {ch}: no videos left; folder kept "
                             "(it holds other files)")

    from playlist_builder import build_all_playlists
    build_all_playlists(lib.movies)
    return notes


# ── server ────────────────────────────────────────────────────────────────
class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(lib: Library, host: str, port: int, idle_min: float) -> None:
    token = secrets.token_urlsafe(18)
    lock = threading.Lock()
    last = [time.monotonic()]
    local_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if host not in ("", "0.0.0.0", "::"):
        local_hosts.add(f"{host}:{port}")

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "pytv-configure"
        sys_version = ""

        def log_message(self, *a):
            return

        def _ok(self) -> bool:
            # Host check: no DNS-rebinding tricks against a local server
            if host in ("", "127.0.0.1", "localhost", "::1") and \
                    self.headers.get("Host", "") not in local_hosts:
                self._send(403, {"error": "bad host"})
                return False
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            t = self.headers.get("X-Token") or q.get("t", [""])[0]
            if not hmac.compare_digest(t.encode(), token.encode()):
                self._send(403, {"error": "missing or wrong token – use the "
                                          "link configure.py printed"})
                return False
            last[0] = time.monotonic()
            return True

        def _send(self, code: int, obj=None, body: bytes | None = None,
                  ctype: str = "application/json") -> None:
            if body is None:
                body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._ok():
                return
            u = urllib.parse.urlparse(self.path)
            try:
                if u.path == "/":
                    with open(PAGE, "rb") as f:
                        return self._send(200, body=f.read(),
                                          ctype="text/html; charset=utf-8")
                if u.path == "/api/state":
                    return self._send(200, state(lib))
                if u.path == "/api/list":
                    q = urllib.parse.parse_qs(u.query)
                    return self._send(200, listing(
                        lib, int(q.get("root", ["0"])[0]),
                        q.get("path", [""])[0]))
            except (ValueError, OSError) as e:
                return self._send(400, {"error": str(e)})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._ok():
                return
            path = urllib.parse.urlparse(self.path).path
            if path not in ("/api/save", "/api/finish"):
                return self._send(404, {"error": "not found"})
            if self.headers.get("Content-Type", "") != "application/json":
                return self._send(415, {"error": "JSON only"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                plan = json.loads(self.rfile.read(min(n, 4 << 20)) or b"{}")
                with lock:
                    notes = apply(lib, plan.get("channels", {}))
                    st = state(lib)
            except (ValueError, KeyError, TypeError, OSError) as e:
                return self._send(400, {"error": str(e)})
            self._send(200, {"notes": notes, "state": st,
                             "finished": path == "/api/finish"})
            if path == "/api/finish":
                print("Finished – channels saved.  The configuration page "
                      "is closed.")
                threading.Thread(target=httpd.shutdown, daemon=True).start()

    def idle_watch():
        while True:
            time.sleep(30)
            if time.monotonic() - last[0] > idle_min * 60:
                print(f"No use for {idle_min:g} min – closing.")
                httpd.shutdown()
                return

    httpd = _Server((host, port), H)
    shown = host if host not in ("", "0.0.0.0", "::") else "127.0.0.1"
    print(f"Channel setup:  http://{shown}:{port}/?t={token}")
    print(f"  library: {', '.join(lib.roots)}")
    if shown == "127.0.0.1":
        print(f"  on a server, first run on your computer:  "
              f"ssh -L {port}:127.0.0.1:{port} <you>@<server>")
    print("  press Finish in the page when done (Ctrl-C cancels)")
    threading.Thread(target=idle_watch, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nCancelled.")
    finally:
        httpd.server_close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--movies", default=config.MOVIES_PATH,
                    help="folder with the chan_<n> folders")
    ap.add_argument("--library", action="append", default=[],
                    help="another folder to choose videos from (repeatable)")
    ap.add_argument("--host", default="127.0.0.1",
                    help="address to listen on (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8190)
    ap.add_argument("--idle-minutes", type=float, default=30)
    a = ap.parse_args()
    movies = a.movies if os.path.isabs(a.movies) else os.path.join(HERE, a.movies)
    if not os.path.isdir(movies):
        sys.exit(f"Movies folder not found: {movies}")
    for p in a.library:
        if not os.path.isdir(p):
            sys.exit(f"Library folder not found: {p}")
    serve(Library(movies, a.library), a.host, a.port, a.idle_minutes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
