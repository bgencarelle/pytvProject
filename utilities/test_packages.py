#!/usr/bin/env python3
"""
test_packages.py – every program PyTV starts comes with a package that setup
installs (utilities/packages.sh, setup_server.sh); a new one that nobody put
on the list fails here.

    python3 utilities/test_packages.py      Exit code 0 = all pass.
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# program → its package; None: part of every system, or only looked for
OF = {"ffmpeg": "ffmpeg", "ffprobe": "ffmpeg", "rsync": "rsync", "parec": "pulseaudio-utils", "ssh": "openssh-client", "ssh-keygen": "openssh-client", "git": "git", "crontab": "cron", "chronyc": "chrony",
      "fc-match": "fontconfig", "openssl": "openssl", "nginx": "nginx", "certbot": "python3-certbot-nginx", "fail2ban-client": "fail2ban", "ufw": "ufw", "sshd": "openssh-server",
      **dict.fromkeys(("bash", "sh", "nice", "systemctl", "sudo", "apt-get", "dpkg", "dpkg-query", "nft", "iptables", "ss", "deactivate", "conda", "brew",
                       "python3", "python", "open", "xdg-open", "raspi-config", "launchctl", "visudo", "caffeinate", "tar"))}
# the measuring and test tools' own
TOOLS = {"audio_sync_test.py", "audio_drift_sim.py", "bench.py", "color_test.py", "web_bench.py"}
# elements of GStreamer the players ask for by name → package
GST = {"playbin": "gstreamer1.0-plugins-base", "alsasink": "gstreamer1.0-alsa", "pulsesink": "gstreamer1.0-pulseaudio", "autoaudiosink": "gstreamer1.0-plugins-good"}


def main() -> int:
    fails = 0

    def check(what, ok, detail=""):
        nonlocal fails
        print(("  ok    " if ok else "  FAIL  ") + what + (f"  [{detail}]" if not ok else ""))
        fails += not ok
    server = open(os.path.join(ROOT, "setup_server.sh"), encoding="utf-8").read()
    r = subprocess.run(["bash", "-c", '. utilities/packages.sh; printf "%s\\n" "${PYTV_PACKAGES[@]}"; echo --; type packages_missing packages_install >/dev/null && echo fine'],
                       cwd=ROOT, capture_output=True, text=True)
    names, _, fine = r.stdout.partition("--\n")
    names = names.split()
    check("the list reads", len(names) > 15 and len(set(names)) == len(names) and fine.strip() == "fine", r.stderr)
    used: dict = {}
    for d in (ROOT, os.path.join(ROOT, "utilities")):
        for n in sorted(os.listdir(d)):
            if n.startswith("test_") or n in TOOLS:
                continue
            fp = os.path.join(d, n)
            if n.endswith(".py"):
                text = open(fp, encoding="utf-8").read()
                found = re.findall(r"(?:which|run|Popen|check_output|call)\(\s*\[?\s*\"([a-z][a-z0-9_-]+)\"", text) \
                    + re.findall(r"= (?:nice \+ )?\[\"([a-z][a-z0-9-]+)\", \"-", text)
            elif n.endswith(".sh"):
                text = re.sub(r"(?m)^\s*#.*", "", open(fp, encoding="utf-8").read())
                found = re.findall(r"command -v ([a-z][a-z0-9_-]+)", text)
            else:
                continue
            for x in found:
                used.setdefault(x, set()).add(n)
    check("programs found in the code", {"ffmpeg", "crontab", "rsync", "chronyc", "fc-match"} <= set(used), sorted(used))
    for x in sorted(used):
        pkg = OF.get(x, "?")
        check(f"{x}: {pkg or 'there anyway'}", pkg is None or pkg in names or (pkg != "?" and re.search(rf"\b{re.escape(pkg)}\b", server) is not None),
              f"used in {', '.join(sorted(used[x]))}: add its package to utilities/packages.sh and its name here")
    for x, pkg in GST.items():
        check(f"GStreamer's {x}: {pkg}", pkg in names)
    boot = open(os.path.join(ROOT, "bootstrap.sh"), encoding="utf-8").read()
    check("bootstrap.sh installs the list, setup_server.sh what is missing", 'packages_install "${PYTV_PACKAGES[@]}"' in boot and "packages_install $MISSING" in server)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
