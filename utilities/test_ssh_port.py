#!/usr/bin/env python3
"""
test_ssh_port.py – setup_server.sh's firewall part, with stand-ins for ufw and
sshd (nothing on this machine is changed): which SSH port is opened, and that
ufw is never turned on when that could close the port sshd listens on.

    python3 utilities/test_ssh_port.py      Exit code 0 = all pass.
"""
import os
import pty
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SH = open(os.path.join(ROOT, "setup_server.sh"), encoding="utf-8").read()
ASK = SH[SH.index("valid_port() {"):SH.index("# The web limits: connections")]
WALL = SH[SH.index('if [ "$UFW_SETUP" = true ]; then\n    log_step'):SH.index("# 4. fail2ban (SSH)")]


def firewall(answer=None, sshd="22", given="", nginx="true", active=False, rules="", dry="false",
             listening=""):
    """(ports opened, ufw turned on?, output)"""
    script = f"""set -uo pipefail
for n in step info success warning error; do eval "log_$n() {{ echo \\"$n: \\$*\\"; }}"; done
UFW_SETUP=true UFW_ENABLE=true DRY_RUN={dry} USE_NGINX={nginx} PORT=8180 SSH_PORT='{given}'
run() {{ if [ "$DRY_RUN" = true ]; then echo "would run: $*"; else "$@"; fi; }}
ufw() {{ case "$1" in status) echo "Status: {'active' if active else 'inactive'}" ;;
  show) printf '%s\\n' '{rules}' ;; app) ;; *) echo "UFW $*" >> /dev/fd/3 ;; esac; }}
sshd() {{ for p in {sshd}; do echo "port $p"; done; }}
ss() {{ for a in {listening}; do echo "LISTEN 0 128 $a 0.0.0.0:* users:((\\"sshd\\",pid=1,fd=3))"; done; }}
{ASK}
{WALL}"""
    r, w = os.pipe()
    master = slave = None
    if answer is not None:
        master, slave = pty.openpty()
        os.write(master, answer.encode())
    p = subprocess.run(["bash", "-c", f"exec 3>&{w}\n" + script], pass_fds=(w,), timeout=20,
                       stdin=subprocess.DEVNULL if slave is None else slave,
                       capture_output=True, text=True)
    os.close(w)
    with os.fdopen(r) as f:
        calls = f.read()
    for fd in (master, slave):
        if fd is not None:
            os.close(fd)
    opened = re.findall(r"^UFW allow (.*)$", calls, re.M)
    return opened, "UFW --force enable" in calls, p.stdout + p.stderr


def main() -> int:
    bad = 0
    web = ["Nginx Full", "2323/tcp"]
    for what, kw, ssh, on in (
            ("Enter takes what sshd uses", dict(answer="\n", sshd="2222"), ["2222/tcp"], True),
            ("two ports", dict(answer="\n", sshd="22 2222"), ["22/tcp", "2222/tcp"], True),
            ("one of two", dict(answer="2222\n", sshd="22 2222"), ["2222/tcp"], True),
            ("another port than sshd's", dict(answer="2200\n"), ["2200/tcp"], False),
            ("nonsense is asked again", dict(answer="abc\n70000\n22\n"), ["22/tcp"], True),
            ("none, but sshd runs", dict(answer="none\n"), [], False),
            ("none, and no sshd", dict(answer="none\n", sshd=""), [], True),
            ("no sshd found, port typed", dict(answer="\n2222\n", sshd=""), ["2222/tcp"], True),
            ("nobody to ask", dict(sshd="2222"), ["2222/tcp"], True),
            ("nobody to ask, no sshd: 22 is not guessed", dict(sshd=""), [], False),
            ("a login's tunnels are not SSH ports",
             dict(answer="\n", sshd="2222", listening="0.0.0.0:2222 127.0.0.1:40001 0.0.0.0:50001"),
             ["2222/tcp"], True),
            ("no config to read: what is listening for others",
             dict(answer="\n", sshd="", listening="0.0.0.0:2222 '[::]:2222' 127.0.0.1:40001 '[::1]:40001'"),
             ["2222/tcp"], True),
            ("--ssh-port", dict(given="22"), ["22/tcp"], True),
            ("--ssh-port, not sshd's", dict(given="2200"), ["2200/tcp"], False)):
        opened, turned_on, out = firewall(**kw)
        ok = opened == ssh + web and turned_on == on
        bad += not ok
        print(("ok  " if ok else "FAIL"), what, "" if ok else f"{opened} on={turned_on}\n{out}")

    for what, ok in (
            ("PyTV's port opens without nginx", "8180/tcp" in firewall(nginx="false")[0]),
            ("dry run changes nothing", firewall(dry="true")[:2] == ([], False)),
            ("old rules are named, not removed",
             (lambda r: "ufw delete allow 1978/tcp" in r[2] and "allow 8180/tcp" in r[2]
              and not r[1])(firewall(active=True, rules="ufw allow 1978/tcp\nufw allow 8180/tcp")))):
        bad += not ok
        print("ok  " if ok else "FAIL", what)
    print("all pass" if not bad else f"{bad} failed")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
