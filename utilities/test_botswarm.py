#!/usr/bin/env python3
"""
test_botswarm.py – setup_server.sh's Fail2Ban part calls setup_fail2ban.sh and
gives SSH bans a program that is installed.  In a temporary folder, with
stand-ins for root, apt and Fail2Ban: nothing on this machine is changed.

    python3 utilities/test_botswarm.py      Exit code 0 = all pass.
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SH = open(os.path.join(ROOT, "setup_server.sh"), encoding="utf-8").read()
PART = SH[SH.index('if [ "$HARDEN" = true ]; then'):SH.index("        # unattended-upgrades: turn on")] + "    fi\nfi\n"


def harden(nft=False, nginx="true", dry="false", mine=""):
    """({file: text} in the Fail2Ban folder, output)"""
    with tempfile.TemporaryDirectory() as t:
        b, f2b = os.path.join(t, "bin"), os.path.join(t, "f2b")
        for d in (b, f2b + "/filter.d", f2b + "/jail.d"):
            os.makedirs(d)
        for name, body in {"id": "echo 0", "iptables": "true", "apt-get": "true", "dpkg": "true", "systemctl": "true",
                           "fail2ban-client": "true", **({"nft": "true"} if nft else {})}.items():
            with open(os.path.join(b, name), "w") as f:
                f.write(f"#!/bin/sh\n{body}\n")
            os.chmod(os.path.join(b, name), 0o755)
        open(os.path.join(t, "access.log"), "w").close()
        if mine:
            with open(f2b + "/jail.d/botswarm.local", "w") as f:
                f.write(mine)
        script = f"""set -uo pipefail
for n in step info success warning error; do eval "log_$n() {{ echo \\"$n: \\$*\\"; }}"; done
run() {{ [ "$DRY_RUN" = true ] || "$@"; }}
put_file() {{ if [ "$DRY_RUN" = true ]; then cat >/dev/null; else cat > "$1"; fi; }}
setup_web_jail() {{ :; }}
command() {{ if [ "$*" = "-v nft" ]; then {'true' if nft else 'false'}; else builtin command "$@"; fi; }}
HARDEN=true HAVE_SYSTEMD=true DRY_RUN={dry} USE_NGINX={nginx} PROJECT_DIR='{ROOT}'
IGNORE_IPS=(--ignore-ip 203.0.113.9)
{PART.replace('/etc/fail2ban', f2b)}"""
        p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                           env={**os.environ, "PATH": b + ":" + os.environ["PATH"], "FAIL2BAN_DIR": f2b,
                                "NGINX_LOG": os.path.join(t, "access.log")})
        files = {}
        for d, _, names in os.walk(f2b):
            for n in names:
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    files[n] = f.read()
        return files, p.stdout + p.stderr


def main() -> int:
    bad = 0

    def check(what, ok, detail=""):
        nonlocal bad
        bad += not ok
        print(("  ok    " if ok else "  FAIL  ") + what + ("" if ok else f"\n{detail}"))

    files, out = harden()
    check("both jails and filters are written", {"botswarm.local", "botswarm-bots.conf", "botswarm-scanners.conf"} <= set(files), out)
    check("--ignore-ip is passed on", files.get("botswarm.local", "").count(" 203.0.113.9\n") == 2, out)
    check("no nft: SSH bans with iptables", "::1\nbanaction = iptables-multiport\n" in files.get("pytv.local", ""), files)
    check("nft there: Fail2Ban's own way", "banaction" not in harden(nft=True)[0]["pytv.local"])
    check("without nginx: no web jails", "botswarm.local" not in harden(nginx="false")[0])
    check("dry run: nothing written", harden(dry="true")[0] == {})
    files, out = harden(mine="mine")
    check("a botswarm that is there is left alone", files["botswarm.local"] == "mine" and "botswarm-bots.conf" not in files, out)
    print("PASS" if not bad else f"{bad} failed")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
