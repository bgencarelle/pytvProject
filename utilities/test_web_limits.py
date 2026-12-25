#!/usr/bin/env python3
"""
test_web_limits.py – setup_server.sh's fail2ban filter for nonsense URLs:
what the player, the setup page, browsers and search engines ask for is let
be, what bots try is caught.  Needs fail2ban (else: skipped).

    python3 utilities/test_web_limits.py      Exit code 0 = all pass.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FINE = """/ /?ch=3 /?ch=gu%C3%A4st&q=480 /index.html /player?ch=2 /action?cmd=next&to=hall&key=k
/web/player.js /web/player.js?v=12 /web/player.css /api/schedule /api/schedule?hidden=a,b /api/schedule?notice /api/time?sync /api/time
/api/speed?x=1 /api/log?s=1&l=a%20b /api/events?id=x&ch=1&device=hall /api/on?id=x&ch=2 /api/subs/1/Film%20one.mp4
/api/status /media/1/Film%20one%20(PAL).mp4?q=480 /media/~guest/a..b.mov /media/12/%C3%BC%2Cb.mp4 /hls/1/x.mp4?q=720&t=12.5
/fonts/A%20b.ttf /sounds/click.wav /setup /setup/ /setup/?t=abc /setup/api/state /setup/preview/1/2 /favicon.ico
/favicon-32x32.png /apple-touch-icon.png /apple-touch-icon-120x120-precomposed.png /robots.txt /sitemap.xml /ads.txt
/.well-known/appspecific/com.chrome.devtools.json /.well-known/security.txt /site.webmanifest /manifest.json""".split()
BOTS = """/wp-login.php /.env /.git/config /wp-admin/setup-config.php /phpmyadmin/index.php /cgi-bin/luci /admin
/vendor/phpunit/phpunit/src/Util/PHP/eval-stdin.php /actuator/health /api/v1/pods /api/.env /api /web/../../etc/passwd
/web/%2e%2e/%2e%2e/etc/passwd /media/../../etc/passwd /player.php /setup.php /setup.cgi?next_file=x /status.php /login
/boaform/admin/formLogin /solr/admin/info /xmlrpc.php?rsd //wp-includes/wlwmanifest.xml /index.php /webfig/ /hudson
/server-status /web/x/y.php http://example.com/ example.com:443 /robots.txt.bak /favicon.ico/../.env""".split()


def main() -> int:
    if not shutil.which("fail2ban-regex"):
        print("SKIP: no fail2ban here")
        return 0
    sh = open(os.path.join(ROOT, "setup_server.sh"), encoding="utf-8").read()
    t = tempfile.mkdtemp()
    flt, log = os.path.join(t, "pytv-nonsense.conf"), os.path.join(t, "access.log")
    with open(flt, "w", encoding="utf-8") as f:
        f.write(re.search(r"put_file \"\$WEB_FILTER\" <<'EOF'\n(.*?)\nEOF\n", sh, re.S)[1] + "\n")

    def caught(urls: list, ip: str) -> set:
        with open(log, "w", encoding="utf-8") as f:
            for u in urls:
                f.write(f'{ip} - - [24/Dec/2026:17:00:00 +0000] "GET {u} HTTP/1.1" 404 153 "-" "Mozilla/5.0"\n')
        r = subprocess.run(["fail2ban-regex", "--print-all-matched", log, flt], capture_output=True, text=True)
        if "Lines:" not in r.stdout:
            sys.exit(f"fail2ban-regex: {(r.stdout + r.stderr)[-600:]}")
        got = r.stdout.split("Matched line(s)")[-1] if "Matched line(s)" in r.stdout else ""
        return {u for u in urls if f'"GET {u} HTTP' in got}

    wrong = sorted(caught(FINE, "198.51.100.7"))
    missed = sorted(set(BOTS) - caught(BOTS, "2001:db8::7"))
    print(f"  {'FAIL' if wrong else 'ok  '}  let be: {len(FINE)} addresses of visits  {wrong or ''}")
    print(f"  {'FAIL' if missed else 'ok  '}  caught: {len(BOTS)} addresses bots try  {missed or ''}")
    print("FAILED" if wrong or missed else "PASS")
    return 1 if wrong or missed else 0


if __name__ == "__main__":
    sys.exit(main())
