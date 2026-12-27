#!/usr/bin/env python3
"""
test_code_update.py – new code under a running setup page (--stay): it starts
again by itself, with the same link, once nobody is at the page; not while
somebody is.

    .venv/bin/python utilities/test_code_update.py      Exit code 0 = all pass.
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
fails = 0


def check(what, ok, detail=""):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{str(detail)[-400:]}]" if not ok else ""))
    fails += not ok


def main() -> int:
    top = tempfile.mkdtemp(prefix="pytv-code-")
    app, movies, log = os.path.join(top, "app"), os.path.join(top, "movies"), os.path.join(top, "log")
    os.makedirs(movies)
    shutil.copytree(ROOT, app, ignore=shutil.ignore_patterns(".venv", ".git", "movies", "test_movies", "test_audio*", "*.log", "__pycache__", ".setup-run"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with open(log, "w") as f:
        p = subprocess.Popen([sys.executable, "-u", "configure.py", "--stay", "--movies", movies, "--port", str(port)], cwd=app, stdout=f, stderr=f,
                             env={**os.environ, "HOME": top, "PYTV_CODE_WATCH": "1 3"})
    text = lambda: open(log).read()             # noqa: E731

    def at_page():
        t = re.search(r"[?&]t=([\w-]+)", text())
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/?t={t[1]}", timeout=5) as r:
            return r.status

    def until(f, sec):
        end = time.monotonic() + sec
        while time.monotonic() < end:
            try:
                if f():
                    return True
            except (OSError, TypeError):
                pass
            time.sleep(.2)
        return False
    try:
        check("it runs", until(at_page, 15), text())
        time.sleep(4)
        check("no new code: it stays as it is", "Restarting" not in text())
        at_page()
        with open(os.path.join(app, "people.py"), "a") as f:
            f.write("\n# new\n")
        for _ in range(8):                      # somebody at the page
            time.sleep(.5)
            at_page()
        check("new code, somebody there: not now", "Restarting" not in text())
        check("nobody there: it starts again", until(lambda: "Restarting" in text(), 12), text())
        check("same process, same link", until(at_page, 15) and p.poll() is None, text())
        time.sleep(4.5)
        check("once", text().count("Restarting") == 1, text())
    finally:
        p.terminate()
        p.wait()
        shutil.rmtree(top, ignore_errors=True)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
