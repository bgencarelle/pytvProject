#!/bin/bash
# The botswarm jails for Fail2Ban: block addresses that scan this site.
#   botswarm-bots      1 request by a known scanning tool          1 day
#   botswarm-scanners  2 requests for /wp-login.php, /.env … in 10 min   1 week
# They read nginx's log and block the web ports only, so a wrong ban cannot cut
# off SSH. Files that are there already are left as they are.
#
#   sudo bash setup_fail2ban.sh [--ignore-ip ADDRESS]... [--dry-run]
#
# The website's setup runs this too: setup_nginx.sh in VideoInterleaving,
# setup_server.sh in PyTV. Both projects have this same file; whichever is set
# up first adds the jails.
# Unban:  sudo fail2ban-client set botswarm-bots unbanip <IP>
set -euo pipefail

F2B="${FAIL2BAN_DIR:-/etc/fail2ban}"
LOG="${NGINX_LOG:-/var/log/nginx/access.log}"
DRY_RUN=false
IGNORE=()

valid_address() { [[ "$1" =~ ^[0-9a-fA-F.:]+(/[0-9]+)?$ ]] && [[ "$1" == *[.:]* ]]; }

# The address this SSH login comes from. sudo drops SSH_CONNECTION, so look for
# it in the programs this one was started from.
ssh_login_address() {
    local pid=$$ found
    while [ "${pid:-0}" -gt 1 ]; do
        found=$(tr '\0' '\n' 2>/dev/null < "/proc/$pid/environ" |
                sed -n 's/^SSH_CONNECTION=\([^ ]*\) .*/\1/p' | head -1) || true
        found=${found#::ffff:}
        if [ -n "$found" ]; then
            if valid_address "$found"; then echo "$found"; fi
            return 0
        fi
        pid=$(sed -n 's/^PPid:[[:space:]]*//p' "/proc/$pid/status" 2>/dev/null) || return 0
    done
}

# Fills IGNORE, unless --ignore-ip did or there is nobody to ask. Addresses in
# $1 are safe already.
ask_own_address() {
    local login="" answer
    if [ "${#IGNORE[@]}" -gt 0 ] || [ ! -t 0 ]; then return 0; fi
    login=$(ssh_login_address)
    if [[ "$login" =~ ^(127\.|::1$|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.) && "$#" -eq 0 ]] ||
            [[ -n "$login" && " ${1:-} " == *" $login "* ]]; then
        echo "ℹ️  You are logged in from $login, which is never banned anyway"
    elif [ -n "$login" ]; then
        read -r -p "You are logged in from $login. Never ban this address? [Y/n]: " answer || answer=n
        case "$answer" in
            ""|[Yy]*) IGNORE=("$login"); echo "✅ $login will never be banned" ;;
        esac
    else
        while read -r -p "Your own IP address, never to be banned (Enter for none): " answer && [ -n "$answer" ]; do
            if valid_address "$answer"; then
                IGNORE=("$answer")
                break
            fi
            echo "⚠️  Not an IP address: $answer"
        done
    fi
}

# For jails that are here already: the safe address goes in a file of its own,
# with what each jail excepts now (a jail's ignoreip replaces the general one).
SAFE="$F2B/jail.d/zz-botswarm-safe.local"
add_to_existing() {
    local jail now all="" text="" before=""
    for jail in botswarm-bots botswarm-scanners; do
        now=$(fail2ban-client get "$jail" ignoreip 2>/dev/null | sed -n 's/^[|`]- //p' | tr '\n' ' ') || now=""
        [ -n "$now" ] || { echo "ℹ️  $jail is not running – no safe address added"; return 0; }
        text+="[$jail]"$'\n'"ignoreip = $now@NEW@"$'\n\n'
        all+="$now"
    done
    ask_own_address "$all"
    [ "${#IGNORE[@]}" -gt 0 ] || return 0
    [ ! -f "$SAFE" ] || before=$(cat "$SAFE")
    printf '# Written by setup_fail2ban.sh: addresses the botswarm jails never ban.\n%s' \
        "${text//@NEW@/${IGNORE[*]}}" > "$SAFE"
    if fail2ban-client -t >/dev/null && fail2ban-client reload >/dev/null; then
        echo "✅ Saved in $SAFE"
    else
        if [ -n "$before" ]; then printf '%s\n' "$before" > "$SAFE"; else rm -f "$SAFE"; fi
        echo "❌ Fail2Ban did not accept it – taken back" >&2
        return 1
    fi
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=true; shift ;;
        --ignore-ip) [ "$#" -ge 2 ] || { echo "❌ --ignore-ip requires an address" >&2; exit 2; }
                     IGNORE+=("$2"); shift 2 ;;
        --ignore-ip=*) IGNORE+=("${1#*=}"); shift ;;
        *) echo "❌ Unknown option: $1" >&2; exit 2 ;;
    esac
done
for address in ${IGNORE[@]+"${IGNORE[@]}"}; do
    valid_address "$address" || { echo "❌ Not an IP address: $address" >&2; exit 2; }
done

if [ "$DRY_RUN" = false ] && [ "$(id -u)" -ne 0 ]; then
    echo "❌ Run this with sudo" >&2
    exit 1
fi
PATH="$PATH:/usr/sbin:/sbin"

for file in filter.d/botswarm-bots.conf filter.d/botswarm-scanners.conf jail.d/botswarm.local; do
    if [ -e "$F2B/$file" ]; then
        echo "✅ botswarm is set up here already ($F2B/$file) – left as it is"
        [ "$DRY_RUN" = true ] || add_to_existing
        exit 0
    fi
done
if [ "$DRY_RUN" = true ]; then
    echo "ℹ️  [DRY-RUN] Would install Fail2Ban if missing, and its botswarm jails in $F2B"
    exit 0
fi

if ! command -v fail2ban-client >/dev/null 2>&1; then
    if ! command -v apt-get >/dev/null 2>&1; then
        echo "⚠️  Fail2Ban is not installed and there is no apt-get – skipped"
        exit 0
    fi
    # python3-systemd: the sshd jail reads the journal where there is no auth.log
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q fail2ban python3-systemd
fi
if [ ! -f "$LOG" ]; then
    echo "⚠️  No $LOG yet – run this again once nginx is running"
    exit 0
fi

ask_own_address

# A ban needs the program behind it.
if command -v iptables >/dev/null 2>&1; then ACTION=iptables-multiport
elif command -v nft >/dev/null 2>&1; then ACTION=nftables-multiport
else echo "⚠️  Neither iptables nor nft is installed – Fail2Ban could not block anyone; skipped"; exit 0
fi

cat > "$F2B/filter.d/botswarm-bots.conf" <<'EOT'
# Scanners and scripts, by the name they give themselves.
[Definition]
failregex = ^<HOST> - \S+ \[\] "[^"]*" \d{3} \d+ "[^"]*" "[^"]*(?i:CensysInspect|masscan|zgrab|sqlmap|nikto|nmap|gobuster|dirbuster|ffuf|nuclei|python-requests|go-http-client|libwww-perl|aiohttp|httpx)[^"]*"$
ignoreregex =
datepattern = %%d/%%b/%%Y:%%H:%%M:%%S %%z
EOT
cat > "$F2B/filter.d/botswarm-scanners.conf" <<'EOT'
# Requests for what this site never had.
[Definition]
failregex = ^<HOST> - \S+ \[\] "(?:GET|POST|HEAD|PROPFIND|OPTIONS) /(?:(?:\.env|\.git|wp-admin|wp-login\.php|xmlrpc\.php|phpmyadmin|pma|admin|cgi-bin|boaform|actuator|vendor/phpunit|autodiscover)|\S*\.\./\S*)\b[^"]*" (?:400|401|403|404|405|444) \d+
ignoreregex =
datepattern = %%d/%%b/%%Y:%%H:%%M:%%S %%z
EOT
jail() {   # name, requests, seconds banned
    cat <<EOT
[$1]
enabled   = true
filter    = $1
logpath   = $LOG
backend   = auto
maxretry  = $2
findtime  = 600
bantime   = $3
port      = 80,443
protocol  = tcp
banaction = $ACTION
ignoreip  = 127.0.0.1/8 ::1 100.64.0.0/10${IGNORE[*]+ ${IGNORE[*]}}

EOT
}
{
    echo "# Written by setup_fail2ban.sh (VideoInterleaving, PyTV). Every setting is in"
    echo "# its own jail: under [DEFAULT] it would change the SSH jail too."
    echo "# (100.64.0.0/10: Tailscale)"
    jail botswarm-bots 1 86400
    jail botswarm-scanners 2 604800
} > "$F2B/jail.d/botswarm.local"

if ! fail2ban-client -t >/dev/null; then
    rm -f "$F2B/filter.d/botswarm-bots.conf" "$F2B/filter.d/botswarm-scanners.conf" "$F2B/jail.d/botswarm.local"
    echo "❌ Fail2Ban did not accept the botswarm jails – taken away again" >&2
    exit 1
fi
if fail2ban-client reload >/dev/null 2>&1 || systemctl restart fail2ban; then
    echo "✅ Fail2Ban: botswarm jails are on (web ports only)"
else
    echo "⚠️  Fail2Ban did not reload – see: journalctl -u fail2ban" >&2
fi

# Debian's Fail2Ban blocks with nft, which is not always installed.
if ! command -v nft >/dev/null 2>&1 &&
        fail2ban-client get sshd actions 2>/dev/null | grep -q nftables; then
    echo "⚠️  The SSH jail cannot block anyone: it uses nft, which is not installed."
    echo "   Put  banaction = $ACTION  under [sshd] in $F2B/jail.d/sshd.local, or: sudo apt install nftables"
fi
