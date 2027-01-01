#!/bin/bash
#
# setup_server.sh – run the PyTV browser player on a Linux server (VPS),
# gently hardened, behind nginx.  Modelled on videoInterleaving's
# scripts/setup_nginx.sh and its systemd services, and made to live on the
# same machine as videoInterleaving without either needing the other:
#
#   * its own nginx site file (/etc/nginx/sites-available/pytv), never
#     videoInterleaving's, and never "default_server" – give PyTV its own
#     (sub)domain when both share a server;
#   * its own port, 8180 (videoInterleaving uses 8080, 1978, 1980, 2323,
#     2324, 2423, 2424, 8888, 8890);
#   * its own systemd unit (pytv-web) and logrotate file;
#   * pytv-copies.path: after each Save in the setup page, the lighter
#     browser copies of new videos are made by themselves
#     (utilities/web_copies.py --auto, at the lowest priority; log
#     pytv-copies.log).  --no-auto-copies leaves them to be made by hand.
#
# Run bootstrap.sh first (as your normal user), then:
#
#   bash setup_server.sh --domain tv.example.com           # nginx + service
#   bash setup_server.sh --domain tv.example.com --movies /srv/films
#   bash setup_server.sh                                   # no domain: by IP
#   bash setup_server.sh --add-domain tv2.example.org      # one more name
#   bash setup_server.sh --add-domain tv2.example.org --certbot   # …and its certificate
#   bash setup_server.sh --setup-always                    # setup page always on too
#   bash setup_server.sh --no-auto-copies                  # no lighter copies after Save
#   bash setup_server.sh --no-nginx                        # service only
#   bash setup_server.sh --no-hardening                    # skip fail2ban/updates
#   bash setup_server.sh --ignore-ip 203.0.113.7           # never banned by botswarm (else it asks)
#   bash setup_server.sh --limits-only                     # only the web limits below (nginx, fail2ban):
#                                                          # the site file, certificates and services stay
#   bash setup_server.sh --ssh-port 2222                # SSH port to keep open (else it asks)
#   bash setup_server.sh --no-ufw-enable                   # add ufw rules, leave it off
#   bash setup_server.sh --dry-run                         # show, change nothing
#
# Hardening (gentle – nothing that can lock you out):
#   * the player runs as your user, not root, under systemd with
#     NoNewPrivileges / ProtectSystem=full / PrivateTmp and friends;
#   * behind nginx it listens on 127.0.0.1 only; nginx is the public entry,
#     accepts GET/HEAD only and hides its version.  With --no-nginx it
#     listens on all interfaces, on its own port, like videoInterleaving's
#     8080 stream;
#   * remote control (/action) stays off – unless the setup page makes a
#     remote key, and then only for screens opened with ?remote=<name>;
#   * ufw: installed if missing; opens Nginx Full, videoInterleaving's telnet
#     (2323), the SSH port (asked for; --ssh-port N) and, with --no-nginx
#     only, PyTV's port; then turned on – but not if that would close the
#     port sshd listens on.  --no-ufw-enable only adds the rules (as
#     videoInterleaving does), --no-ufw leaves the firewall alone;
#   * fail2ban watches SSH (5 failed logins in 10 min → 1 h ban; a config
#     you already have is left alone);
#   * one address gets at most 100 connections at once (nginx; the player's
#     server takes 1000 in all);
#   * fail2ban also reads nginx's log: an address that asks for 5 things this
#     site never had (/wp-login.php, /.env …) within 10 min is blocked for a
#     day, on ports 80 and 443 only.  Not when nginx serves other sites too:
#     the log doesn't say which site was asked;
#   * the botswarm jails (utilities/setup_fail2ban.sh): known scanning tools
#     and requests for /wp-login.php, /.env … are blocked from the web ports
#     for a day or a week.  Left alone if they are there already;
#   * unattended-upgrades installs security updates automatically (an
#     existing setting is left alone).
#   Not done, because a mistake there can lock you out: SSH password /
#   root-login changes.  Do those yourself once key login works.
# Re-running is safe: certbot's SSL lines in the PyTV site are kept.
# A domain another enabled nginx site has too (videoInterleaving's, on a
# machine set up for it) stops it, nothing changed: nginx would send that
# name to the other site.  Use a name of PyTV's own, or turn that site off.
#
# Domains (as videoInterleaving's setup_nginx.sh): a re-run keeps every
# name the PyTV site already has; --add-domain NAME adds one (repeat it for
# more), --domain / --replace-domain NAME replaces them all (repeat it for
# several).  The script then says which names the certificate does not
# cover yet and prints the one certbot command that brings it up to date
# (the same certificate, all names); --certbot runs it.  No www. names are
# added by themselves – add them like any other if their DNS exists.

# site_has_name FILE NAME: FILE (an nginx site) has NAME in a server_name line
site_has_name() {
    awk -v want="${2,,}" '
        /^[[:space:]]*server_name[[:space:]]/ {
            line = tolower($0)
            sub(/^[[:space:]]*server_name[[:space:]]+/, "", line); sub(/;.*/, "", line)
            n = split(line, names, /[[:space:]]+/)
            for (i = 1; i <= n; i++) if (names[i] == want) found = 1
        }
        END { exit !found }' "$1" 2>/dev/null
}
[ "${1:-}" = "--site-has-name" ] && { site_has_name "$2" "$3"; exit; }   # for the tests

# --- re-run as root (like videoInterleaving's setup_nginx.sh) ---
if [ "$(id -u)" -ne 0 ]; then
    echo "⚠️  Not running as root. Re-running with sudo..."
    exec sudo bash "$(cd "$(dirname "$0")" && pwd)/$(basename "$0")" "$@"
fi

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE="pytv-web"
SITE_AVAILABLE="/etc/nginx/sites-available/pytv"
SITE_ENABLED="/etc/nginx/sites-enabled/pytv"
PORT=8180
MOVIES=""           # --movies; else what the service here plays already, else movies
DOMAINS=()          # --domain / --replace-domain: the whole set
ADD_DOMAINS=()      # --add-domain: kept names plus these
RUN_CERTBOT=false
CERTBOT_DONE=false
UNCOVERED=()        # names the certificate does not cover yet
CERT_EXTRA=()       # names it covers that the site no longer has
USE_NGINX=true
HARDEN=true
UFW_SETUP=true
UFW_ENABLE=true
SSH_PORT=""         # --ssh-port; else asked for
DRY_RUN=false
SETUP_ALWAYS=false
AUTO_COPIES=true
LIMITS_ONLY=false
IGNORE_IPS=()     # --ignore-ip: addresses the botswarm jails never ban
SETUP_SERVICE="pytv-setup"
RUN_USER="${SUDO_USER:-}"

usage() { sed -n '2,/^$/p' "$0" | grep '^#' | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

while [ "$#" -gt 0 ]; do
    case "$1" in
        --domain)    [ "$#" -ge 2 ] || usage 2; DOMAINS+=("$2"); shift 2 ;;
        --domain=*)  DOMAINS+=("${1#*=}"); shift ;;
        --replace-domain) [ "$#" -ge 2 ] || usage 2; DOMAINS+=("$2"); shift 2 ;;
        --replace-domain=*) DOMAINS+=("${1#*=}"); shift ;;
        --add-domain) [ "$#" -ge 2 ] || usage 2; ADD_DOMAINS+=("$2"); shift 2 ;;
        --add-domain=*) ADD_DOMAINS+=("${1#*=}"); shift ;;
        --certbot)   RUN_CERTBOT=true; shift ;;
        --port)      [ "$#" -ge 2 ] || usage 2; PORT="$2"; shift 2 ;;
        --port=*)    PORT="${1#*=}"; shift ;;
        --ssh-port)  [ "$#" -ge 2 ] || usage 2; SSH_PORT="$2"; shift 2 ;;
        --ssh-port=*) SSH_PORT="${1#*=}"; shift ;;
        --ignore-ip) [ "$#" -ge 2 ] || usage 2; IGNORE_IPS+=(--ignore-ip "$2"); shift 2 ;;
        --ignore-ip=*) IGNORE_IPS+=("$1"); shift ;;
        --movies)    [ "$#" -ge 2 ] || usage 2; MOVIES="$2"; shift 2 ;;
        --movies=*)  MOVIES="${1#*=}"; shift ;;
        --user)      [ "$#" -ge 2 ] || usage 2; RUN_USER="$2"; shift 2 ;;
        --no-nginx)  USE_NGINX=false; shift ;;
        --no-hardening) HARDEN=false; shift ;;
        --no-ufw)    UFW_SETUP=false; shift ;;
        --no-ufw-enable) UFW_ENABLE=false; shift ;;
        --dry-run)   DRY_RUN=true; shift ;;
        --setup-always) SETUP_ALWAYS=true; shift ;;
        --no-auto-copies) AUTO_COPIES=false; shift ;;
        --limits-only) LIMITS_ONLY=true; shift ;;
        -h|--help)   usage 0 ;;
        *) echo "❌ Unknown option: $1" >&2; usage 2 ;;
    esac
done

# a re-run without --movies keeps the folder the installed service plays
OLD_UNIT="/etc/systemd/system/$SERVICE.service"
if [ -z "$MOVIES" ] && [ -f "$OLD_UNIT" ]; then
    MOVIES="$(sed -n 's/^ExecStart=.* --movies //p' "$OLD_UNIT" | sed 's/ --build$//' | tail -1)"
fi
MOVIES="${MOVIES:-movies}"

log_step()    { echo ""; echo ">>> $*"; }
log_info()    { echo "ℹ️  $*"; }
log_success() { echo "✅ $*"; }
log_warning() { echo "⚠️  $*"; }
log_error()   { echo "❌ $*" >&2; }

# write FILE from stdin (or show it, in a dry run)
put_file() {
    local dest="$1" content
    content="$(cat)"
    if [ "$DRY_RUN" = true ]; then
        echo "[DRY-RUN] would write $dest:"
        printf '%s\n' "$content" | sed 's/^/[DRY-RUN]   /'
    else
        printf '%s\n' "$content" > "$dest"
    fi
}
run() {
    if [ "$DRY_RUN" = true ]; then echo "[DRY-RUN] would run: $*"; else "$@"; fi
}

# --------------------------------------------------------------------------
# The SSH port the firewall keeps open
# --------------------------------------------------------------------------
valid_port() { [[ "$1" =~ ^[1-9][0-9]{0,4}$ ]] && [ "$1" -le 65535 ]; }

# The port(s) in sshd's config.  Only if that can't be read: what sshd listens
# on for others – not on 127.0.0.1, where a login's tunnels listen too.
detect_ssh_ports() {
    local ports
    ports="$(sshd -T 2>/dev/null | awk '$1=="port"{print $2}' || true)"
    [ -n "$ports" ] || ports="$(ss -Htlnp 2>/dev/null |
        awk '/"sshd"/ && $4 !~ /^(127\.|\[::1\])/ {n=split($4,a,":"); print a[n]}' || true)"
    printf '%s\n' $ports | sort -un | tr '\n' ' ' | sed 's/^ *//; s/ *$//'
}

# Sets SSH_PORTS (to open; may be empty) and SSH_OK (false: turning ufw on
# could cut SSH off).  Where sshd listens is not changed: that is sshd_config.
choose_ssh_ports() {
    local found answer p
    found="$(detect_ssh_ports)"
    SSH_PORTS="$SSH_PORT"
    if [ -z "$SSH_PORTS" ] && [ "$DRY_RUN" != true ] && [ -t 0 ]; then
        while read -r -p "SSH port to keep open ('none' if this machine has no SSH)${found:+ [$found]}: " answer; do
            answer="${answer:-$found}"
            [ "$answer" = none ] && break
            for p in $answer; do
                valid_port "$p" || { log_warning "Not a port number: $p"; continue 2; }
            done
            [ -n "$answer" ] && break
        done
        SSH_PORTS="$answer"
    fi
    SSH_PORTS="${SSH_PORTS:-$found}"      # nobody to ask: what sshd uses now
    SSH_OK=false
    if [ "$SSH_PORTS" = none ]; then
        SSH_PORTS=""
        [ -n "$found" ] || SSH_OK=true
    elif [ -z "$found" ] && [ -n "$SSH_PORTS" ]; then
        SSH_OK=true                       # not found here: the answer counts
    fi
    for p in $SSH_PORTS; do
        case " $found " in *" $p "*) SSH_OK=true ;; esac
    done
    if [ "$SSH_OK" != true ]; then
        if [ -n "$found" ]; then
            log_warning "sshd listens on $found, which was not chosen.  Open that too, or change sshd_config first."
        else
            log_warning "Could not tell which port SSH uses: pass --ssh-port N"
        fi
    fi
}

# --------------------------------------------------------------------------
# The web limits: connections per address (nginx), nonsense URLs (fail2ban)
# --------------------------------------------------------------------------
LIMITS_CONF="/etc/nginx/conf.d/pytv-limits.conf"
WEB_FILTER="/etc/fail2ban/filter.d/pytv-nonsense.conf"
WEB_JAIL="/etc/fail2ban/jail.d/pytv-web.local"

write_limit_zone() {
    put_file "$LIMITS_CONF" <<'EOF'
# Written by pytvProject/setup_server.sh: counts the connections of each
# address; the limit itself is in the PyTV site (limit_conn pytv_addr).
limit_conn_zone $binary_remote_addr zone=pytv_addr:10m;
EOF
}

# the limit into a site file that hasn't got it (after each server_tokens line)
add_limit() {
    grep -q 'limit_conn pytv_addr' "$1" && return 0
    if [ "$DRY_RUN" = true ]; then
        echo "[DRY-RUN] would add to each server block of $1:"
        echo "[DRY-RUN]       limit_conn pytv_addr 100;"
        echo "[DRY-RUN]       limit_conn_status 429;"
        return 0
    fi
    sed -i -E 's/^([[:space:]]*)server_tokens off;/&\n\1limit_conn pytv_addr 100;      # one address: at most this many at once\n\1limit_conn_status 429;/' "$1"
}

nginx_reload() { systemctl reload nginx 2>/dev/null || nginx -s reload; }

# everything this site, a browser by itself or a search engine asks for is let
# be; anything else, 5 times in 10 minutes, is a bot trying addresses
setup_web_jail() {
    local others
    others="$(find -L /etc/nginx/sites-enabled -maxdepth 1 -type f ! -name "$(basename "$SITE_ENABLED")" 2>/dev/null | wc -l)"
    if [ "$others" -gt 0 ]; then
        log_info "nginx serves other sites too – no jail for nonsense URLs (their visitors would be judged by PyTV's addresses)"
        return 0
    fi
    if ! command -v fail2ban-client >/dev/null 2>&1; then
        log_info "fail2ban is not installed – no jail for nonsense URLs"
        return 0
    fi
    local action=nftables-multiport
    { command -v nft >/dev/null 2>&1 && [ -f /etc/fail2ban/action.d/nftables-multiport.conf ]; } || action=iptables-multiport
    put_file "$WEB_FILTER" <<'EOF'
# Written by pytvProject/setup_server.sh: a request for something this site
# never had.  Let be: the player's and the setup page's own addresses, and
# what browsers and search engines ask any site for.  Try it on a log:
#   sudo fail2ban-regex /var/log/nginx/access.log /etc/fail2ban/filter.d/pytv-nonsense.conf --print-all-matched
[Definition]
_api   = api/(?:schedule|time|speed|log|events|on|status|guide|subs/[^ ]*)
_files = (?:media|hls|fonts|sounds)/[^ ]*|web/[\w.~-]*|setup(?:/[^ ]*)?
_pages = index\.html|player|status|action
_usual = favicon[\w.-]*|apple-touch-icon[\w.-]*|robots\.txt|sitemap\.xml|(?:app-)?ads\.txt|humans\.txt|security\.txt|manifest\.json|site\.webmanifest|browserconfig\.xml|\.well-known/[^ ]*
failregex = ^<HOST> - \S+ \[\] "[A-Z]+ (?!/(?:%(_api)s|%(_files)s|%(_pages)s|%(_usual)s)?/?(?:\?[^ ]*)?[ "])[^"]*" \d{3}
            ^<HOST> - \S+ \[\] "[A-Z]+ [^ "?]*/(?:\.|%%2[eE]){2}(?:/|%%2[fF])[^"]*" \d{3}
ignoreregex =
datepattern = %%d/%%b/%%Y:%%H:%%M:%%S %%z
EOF
    put_file "$WEB_JAIL" <<EOF
# Written by pytvProject/setup_server.sh – re-run it to change.
# Unban an address:  sudo fail2ban-client set pytv-nonsense unbanip <IP>
# (100.64.0.0/10: Tailscale)
[pytv-nonsense]
enabled   = true
filter    = pytv-nonsense
logpath   = /var/log/nginx/access.log
backend   = auto
maxretry  = 5
findtime  = 10m
bantime   = 1d
port      = 80,443
protocol  = tcp
banaction = $action
ignoreip  = 127.0.0.1/8 ::1 100.64.0.0/10
EOF
    [ "$DRY_RUN" = true ] && { echo "[DRY-RUN] would reload fail2ban"; return 0; }
    if ! fail2ban-client -t >/dev/null 2>&1; then
        rm -f "$WEB_FILTER" "$WEB_JAIL"
        log_warning "fail2ban would not take the jail for nonsense URLs – left out"
        return 0
    fi
    if fail2ban-client reload >/dev/null 2>&1 || systemctl restart fail2ban; then
        log_success "fail2ban: 5 nonsense URLs in 10 min → blocked for a day (ports 80, 443)"
    else
        log_warning "fail2ban did not reload – see: journalctl -u fail2ban"
    fi
}

log_step "📺 PyTV server setup"
[ "$DRY_RUN" = true ] && log_warning "DRY RUN – nothing will be changed"

if [ "$LIMITS_ONLY" = true ]; then
    log_step "🚦 Limits only"
    if [ ! -f "$SITE_AVAILABLE" ]; then
        log_error "No PyTV site at $SITE_AVAILABLE – run this script without --limits-only first"; exit 1
    fi
    BEFORE=""
    if [ "$DRY_RUN" = false ]; then
        mkdir -p /etc/nginx/pytv-backups
        BEFORE="/etc/nginx/pytv-backups/pytv.conf.$(date +%Y%m%d_%H%M%S)"
        cp "$SITE_AVAILABLE" "$BEFORE"
    fi
    write_limit_zone
    add_limit "$SITE_AVAILABLE"
    if [ "$DRY_RUN" = false ]; then
        if nginx_test="$(nginx -t 2>&1)"; then
            nginx_reload
            log_success "nginx: at most 100 connections at once from one address"
        else
            printf '%s\n' "$nginx_test" | sed 's/^/   /'
            cp "$BEFORE" "$SITE_AVAILABLE"
            rm -f "$LIMITS_CONF"
            log_error "nginx would not take the limit; its files are as they were"
            exit 1
        fi
    fi
    setup_web_jail
    echo ""
    if [ "$DRY_RUN" = true ]; then log_success "Dry run complete – nothing was changed"; else log_success "Limits are on"; fi
    exit 0
fi

# --------------------------------------------------------------------------
# 0. Checks
# --------------------------------------------------------------------------
if [ -n "$SSH_PORT" ] && ! valid_port "$SSH_PORT"; then log_error "--ssh-port must be a port number"; exit 2; fi
case "$PORT" in ''|*[!0-9]*) log_error "--port must be a number"; exit 2 ;; esac
for vi_port in 1978 1980 2323 2324 2423 2424 8080 8888 8890; do
    if [ "$PORT" = "$vi_port" ]; then
        log_error "Port $PORT is one of videoInterleaving's ports; pick another."
        exit 2
    fi
done

if [ -z "$RUN_USER" ] || [ "$RUN_USER" = "root" ]; then
    log_error "Could not tell which user should run PyTV (not root)."
    log_info "Run this script as your normal user, or pass --user NAME."
    exit 2
fi
if ! id "$RUN_USER" >/dev/null 2>&1; then
    log_error "No such user: $RUN_USER"; exit 2
fi

VENV_PY="$PROJECT_DIR/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
    log_error "No virtual environment at $PROJECT_DIR/.venv"
    log_info "Run 'bash bootstrap.sh' first, as $RUN_USER (not with sudo)."
    exit 1
fi

case "$MOVIES" in /*) MOVIES_DIR="$MOVIES" ;; *) MOVIES_DIR="$PROJECT_DIR/$MOVIES" ;; esac
if [ ! -d "$MOVIES_DIR" ]; then
    log_error "Movies folder not found: $MOVIES_DIR"; exit 1
fi
if ! sudo -u "$RUN_USER" test -r "$MOVIES_DIR" -a -x "$MOVIES_DIR"; then
    log_error "$RUN_USER cannot read $MOVIES_DIR"; exit 1
fi

# Same strict check as videoInterleaving: names go straight into nginx.
for d in "${DOMAINS[@]}" "${ADD_DOMAINS[@]}"; do
    if ! echo "$d" | grep -qE '^([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,}$'; then
        log_error "Invalid domain name: $d"; exit 2
    fi
done

port_owner() {   # prints the process listening on $1, if any
    if command -v ss >/dev/null 2>&1; then
        ss -Htlnp "sport = :$1" 2>/dev/null | sed -n 's/.*users:(("\([^"]*\)".*/\1/p' | head -1
    fi
}
owner="$(port_owner "$PORT")"
if [ -n "$owner" ] && ! systemctl is-active --quiet "$SERVICE" 2>/dev/null; then
    log_error "Port $PORT is already used by: $owner"
    log_info "Pick another with --port."
    exit 1
fi

LISTEN_HOST=127.0.0.1
[ "$USE_NGINX" = true ] || LISTEN_HOST=0.0.0.0

HAVE_SYSTEMD=false
[ -d /run/systemd/system ] && HAVE_SYSTEMD=true

log_success "Project: $PROJECT_DIR"
log_success "Runs as: $RUN_USER   port: $LISTEN_HOST:$PORT   movies: $MOVIES_DIR"

# what this version of PyTV uses and an older installation hasn't got
. "$PROJECT_DIR/utilities/packages.sh"
MISSING="$(packages_missing | tr '\n' ' ')"
if [ -n "$MISSING" ] && command -v apt-get >/dev/null 2>&1; then
    log_step "📦 Missing packages: $MISSING"
    run apt-get update -qq || true
    # shellcheck disable=SC2086
    run packages_install $MISSING || log_warning "going on without those"
fi

# --------------------------------------------------------------------------
# 1. systemd service
# --------------------------------------------------------------------------
log_step "⚙️  Service ($SERVICE)"
LOG_FILE="$PROJECT_DIR/$SERVICE.log"
put_file "/etc/systemd/system/$SERVICE.service" <<EOF
# Written by pytvProject/setup_server.sh – re-run it to change.
[Unit]
Description=PyTV browser player (web_player.py)
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User=$RUN_USER
WorkingDirectory=$PROJECT_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV_PY web_player.py --host $LISTEN_HOST --port $PORT --movies $MOVIES_DIR
Restart=always
RestartSec=3
StandardOutput=append:$LOG_FILE
StandardError=append:$LOG_FILE

# gentle sandboxing: no privilege gain, system files read-only
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes

[Install]
WantedBy=multi-user.target
EOF

put_file "/etc/logrotate.d/pytv" <<EOF
$PROJECT_DIR/*.log {
    daily
    rotate 5
    compress
    missingok
    copytruncate
    size 10M
}
EOF

if [ "$HAVE_SYSTEMD" = true ]; then
    run systemctl daemon-reload
    run systemctl enable --quiet "$SERVICE"
    run systemctl restart "$SERVICE"
    if [ "$DRY_RUN" = false ]; then
        ok=false
        for _ in $(seq 1 30); do
            if "$VENV_PY" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/api/time', timeout=2)" 2>/dev/null; then
                ok=true; break
            fi
            sleep 1
        done
        if [ "$ok" = true ]; then
            log_success "$SERVICE is running"
        else
            log_error "$SERVICE did not answer on port $PORT; see $LOG_FILE"
            exit 1
        fi
    fi
else
    log_warning "systemd is not running here; the unit was written but not started."
fi

# --------------------------------------------------------------------------
# 1b. the setup page, always on (--setup-always): configure.py --stay
# --------------------------------------------------------------------------
if [ "$SETUP_ALWAYS" = true ]; then
    log_step "⚙️  Setup page service ($SETUP_SERVICE)"
    SETUP_LOG="$PROJECT_DIR/$SETUP_SERVICE.log"
    put_file "/etc/systemd/system/$SETUP_SERVICE.service" <<EOF
# Written by pytvProject/setup_server.sh --setup-always – re-run it to change.
# The channel setup page (configure.py --stay), next to the player.  The
# link: sudo -u $RUN_USER $VENV_PY $PROJECT_DIR/configure.py --show-link
[Unit]
Description=PyTV setup page (configure.py --stay)
After=network-online.target $SERVICE.service
StartLimitIntervalSec=0

[Service]
User=$RUN_USER
WorkingDirectory=$PROJECT_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV_PY configure.py --stay --movies $MOVIES_DIR
Restart=always
RestartSec=3
StandardOutput=append:$SETUP_LOG
StandardError=append:$SETUP_LOG
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes

[Install]
WantedBy=multi-user.target
EOF
    if [ "$HAVE_SYSTEMD" = true ]; then
        run systemctl daemon-reload
        run systemctl enable --quiet "$SETUP_SERVICE"
        run systemctl restart "$SETUP_SERVICE"
        log_success "$SETUP_SERVICE is on (stop it: sudo systemctl disable --now $SETUP_SERVICE)"
    fi
elif [ -f "/etc/systemd/system/$SETUP_SERVICE.service" ]; then
    log_info "$SETUP_SERVICE (always-on setup page) is installed and left as it is."
fi

# --------------------------------------------------------------------------
# 1c. lighter copies of new videos, made after each Save (web_copies.py --auto)
# --------------------------------------------------------------------------
# A Save in the setup page touches movies/.pytv-changed; the path unit then
# starts one run, which makes every size the setup page's best picture
# allows for the videos that have none.  A run only touches the stamp when
# it made something, so the run that follows it finds nothing and ends.
COPIES_SERVICE="pytv-copies"
if [ "$AUTO_COPIES" = true ]; then
    log_step "🎞️  Lighter copies after each Save ($COPIES_SERVICE)"
    COPIES_LOG="$PROJECT_DIR/$COPIES_SERVICE.log"
    # systemd would create it as root; a run by hand (as $RUN_USER) adds to it too
    run touch "$COPIES_LOG"
    run chown "$RUN_USER:" "$COPIES_LOG"
    put_file "/etc/systemd/system/$COPIES_SERVICE.service" <<EOF
# Written by pytvProject/setup_server.sh – re-run it to change
# (--no-auto-copies removes it).  Started by $COPIES_SERVICE.path.
[Unit]
Description=PyTV lighter browser copies of new videos (web_copies.py --auto)
After=$SERVICE.service

[Service]
Type=oneshot
User=$RUN_USER
WorkingDirectory=$PROJECT_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV_PY utilities/web_copies.py --auto --movies $MOVIES_DIR
# encoding takes long and must not get in the player's way
TimeoutStartSec=infinity
Nice=19
CPUSchedulingPolicy=batch
IOSchedulingClass=idle
# 1: some copies failed, 3: the disk is nearly full – said in the log
SuccessExitStatus=1 3
StandardOutput=append:$COPIES_LOG
StandardError=append:$COPIES_LOG
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
EOF
    put_file "/etc/systemd/system/$COPIES_SERVICE.path" <<EOF
# Written by pytvProject/setup_server.sh – re-run it to change.
# A Save in the setup page (it touches this file) → $COPIES_SERVICE.service.
[Unit]
Description=PyTV: make lighter copies after each Save

[Path]
PathChanged=$MOVIES_DIR/.pytv-changed
Unit=$COPIES_SERVICE.service

[Install]
WantedBy=multi-user.target
EOF
    if [ "$HAVE_SYSTEMD" = true ]; then
        run systemctl daemon-reload
        run systemctl enable --now --quiet "$COPIES_SERVICE.path"
        log_success "$COPIES_SERVICE.path is on: copies are made after each Save (log: $COPIES_LOG)"
    fi
elif [ -f "/etc/systemd/system/$COPIES_SERVICE.path" ]; then
    log_step "🎞️  Lighter copies after each Save: off (--no-auto-copies)"
    if [ "$HAVE_SYSTEMD" = true ]; then
        run systemctl disable --now --quiet "$COPIES_SERVICE.path" || true
    fi
    run rm -f "/etc/systemd/system/$COPIES_SERVICE.path" "/etc/systemd/system/$COPIES_SERVICE.service"
    if [ "$HAVE_SYSTEMD" = true ]; then run systemctl daemon-reload; fi
    log_success "removed; make copies by hand: $VENV_PY utilities/web_copies.py --auto"
fi

# --------------------------------------------------------------------------
# 2. nginx
# --------------------------------------------------------------------------
if [ "$USE_NGINX" = true ]; then
    log_step "🌐 nginx site (pytv)"
    if ! command -v nginx >/dev/null 2>&1; then
        if command -v apt-get >/dev/null 2>&1; then
            run apt-get update -qq
            run apt-get install -y nginx python3-certbot-nginx
        else
            log_error "Install nginx (and certbot's nginx plugin) and re-run."
            exit 1
        fi
    fi

    # The names: every one the site has (all server_name lines), unless
    # --domain/--replace-domain gives a new set; plus --add-domain's.
    EXISTING=()
    if [ -f "$SITE_AVAILABLE" ]; then
        while IFS= read -r d; do [ -n "$d" ] && EXISTING+=("$d"); done < <(awk '
            /^[[:space:]]*server_name[[:space:]]/ {
                sub(/^[[:space:]]*server_name[[:space:]]+/, ""); sub(/;.*/, "")
                n = split($0, names, /[[:space:]]+/)
                for (i = 1; i <= n; i++)
                    if (names[i] != "" && names[i] != "_" && !seen[names[i]]++) print names[i]
            }' "$SITE_AVAILABLE")
    fi
    NAMES=()
    add_name() {
        local d="${1,,}" x
        for x in "${NAMES[@]}"; do [ "$x" = "$d" ] && return 0; done
        NAMES+=("$d")
    }
    if [ "${#DOMAINS[@]}" -gt 0 ]; then
        for d in "${DOMAINS[@]}"; do add_name "$d"; done
    else
        for d in "${EXISTING[@]}"; do add_name "$d"; done
    fi
    for d in "${ADD_DOMAINS[@]}"; do add_name "$d"; done
    SERVER_NAME="${NAMES[*]:-}"
    for d in "${NAMES[@]}"; do
        case " ${EXISTING[*]} " in
            *" $d "*) log_info "Domain: $d" ;;
            *)        log_info "Domain: $d  (new)" ;;
        esac
    done
    for d in "${EXISTING[@]}"; do
        case " $SERVER_NAME " in *" $d "*) ;; *) log_info "Domain: $d  (dropped)" ;; esac
    done

    # A name another enabled site has too (videoInterleaving's, say): nginx
    # sends it to one of them – over https to whichever has the certificate –
    # and PyTV's answers 502 or not at all.  Stop before writing anything.
    CLASH=0
    for f in /etc/nginx/sites-enabled/*; do
        [ -e "$f" ] || continue
        [ "$(readlink -f "$f")" = "$(readlink -f "$SITE_AVAILABLE" 2>/dev/null || echo "$SITE_AVAILABLE")" ] && continue
        [ "$(basename "$f")" = pytv ] && continue
        for d in "${NAMES[@]}"; do
            if site_has_name "$f" "$d"; then
                log_error "$d is also in $f – nginx sends it there, not to PyTV."
                CLASH=1
            fi
        done
    done
    if [ "$CLASH" -eq 1 ]; then
        log_error "Give PyTV a name of its own (--domain tv.example.com, its DNS pointing here),"
        log_error "or take the name out of that site – or, if that site isn't used on this"
        log_error "machine, turn it off (the file stays in sites-available):"
        for f in /etc/nginx/sites-enabled/*; do
            [ "$(basename "$f")" = pytv ] && continue
            for d in "${NAMES[@]}"; do
                site_has_name "$f" "$d" && { echo "   sudo rm $f && sudo systemctl reload nginx"; break; }
            done
        done
        log_error "Nothing changed."
        exit 1
    fi

    # Keep certbot's SSL lines from the HTTPS server block, as
    # videoInterleaving's script does.
    SSL_BLOCK=""
    if [ -f "$SITE_AVAILABLE" ] && grep -q "ssl_certificate" "$SITE_AVAILABLE"; then
        SSL_BLOCK="$(awk '
            /^server[[:space:]]*\{/ { n++ }
            n == 1 && /listen.*443|ssl_certificate|include.*letsencrypt|ssl_dhparam/ {
                sub(/^[[:space:]]+/, ""); print "    " $0 }' "$SITE_AVAILABLE")"
        log_info "Keeping the existing SSL (certbot) configuration"
    fi
    # The certificate those lines use, and the names it does not cover yet
    CERT_NAME="$(printf '%s\n' "$SSL_BLOCK" | sed -n 's#.*/etc/letsencrypt/live/\([^/]*\)/.*#\1#p' | head -1)"
    UNCOVERED=()
    if [ -n "$CERT_NAME" ]; then
        CERT_FILE="/etc/letsencrypt/live/$CERT_NAME/fullchain.pem"
        CERT_NAMES=""
        if command -v openssl >/dev/null 2>&1 && [ -r "$CERT_FILE" ]; then
            CERT_NAMES=" $(openssl x509 -in "$CERT_FILE" -noout -ext subjectAltName 2>/dev/null \
                | grep -o 'DNS:[^,[:space:]]*' | sed 's/^DNS://' | tr '\n' ' ')"
        fi
        for d in "${NAMES[@]}"; do
            case "$CERT_NAMES " in *" $d "*) ;; *) UNCOVERED+=("$d") ;; esac
        done
        if [ -n "${CERT_NAMES// /}" ]; then
            log_info "Certificate '$CERT_NAME' covers:$CERT_NAMES"
            # names the site no longer has: renewing fails once their DNS moves away
            for d in $CERT_NAMES; do
                case " $SERVER_NAME " in *" $d "*) ;; *) CERT_EXTRA+=("$d") ;; esac
            done
        fi
    elif [ -n "$SERVER_NAME" ]; then
        UNCOVERED=("${NAMES[@]}")
    fi
    # one command for all names: the same certificate, brought up to date
    CERTBOT_CMD=(certbot --nginx)
    [ -n "$CERT_NAME" ] && CERTBOT_CMD+=(--cert-name "$CERT_NAME")
    for d in "${NAMES[@]}"; do CERTBOT_CMD+=(-d "$d"); done

    if [ -z "$SERVER_NAME" ]; then
        log_warning "No --domain: PyTV answers on port 80 for any name nginx has no other site for."
        if [ -f /etc/nginx/sites-enabled/videointerleaving ]; then
            log_warning "videoInterleaving is on this server and is nginx's default site,"
            log_warning "so PyTV needs its own domain: re-run with --domain tv.your-domain"
        fi
    fi

    # IPv6 listeners only where the kernel has IPv6 (nginx -t fails otherwise)
    LISTEN6=""
    [ -f /proc/net/if_inet6 ] && LISTEN6="
    listen [::]:80;"

    if [ -n "$SSL_BLOCK" ]; then
        LISTEN_80=""
        REDIRECT_BLOCK="
server {
    listen 80;$LISTEN6
    server_name ${SERVER_NAME:-_};
    server_tokens off;
    return 301 https://\$host\$request_uri;
}"
    else
        LISTEN_80="    listen 80;$LISTEN6"
        REDIRECT_BLOCK=""
    fi

    if [ -f "$SITE_AVAILABLE" ] && [ "$DRY_RUN" = false ]; then
        mkdir -p /etc/nginx/pytv-backups
        cp "$SITE_AVAILABLE" "/etc/nginx/pytv-backups/pytv.conf.$(date +%Y%m%d_%H%M%S)"
    fi

    put_file "$SITE_AVAILABLE" <<EOF
# PyTV browser player – written by pytvProject/setup_server.sh.
# Re-run that script to change it (certbot's SSL lines are kept).
# Never default_server, so it can share nginx with videoInterleaving.
server {
    server_name ${SERVER_NAME:-_};
$LISTEN_80
    server_tokens off;
    client_max_body_size 1k;

    add_header X-Content-Type-Options nosniff always;
    add_header Referrer-Policy same-origin always;

    # Channel setup page (configure.py): only there while configure.py runs
    # (or always, with --setup-always), and only with the token in its link.
    location = /setup { return 301 /setup/\$is_args\$args; }
    location /setup/ {
        proxy_pass http://127.0.0.1:8190/;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host \$host;
        client_max_body_size 33m;          # fonts uploaded in the page
        error_page 502 504 = @setup_closed;
    }
    location @setup_closed {
        default_type text/plain;
        return 503 "The setup page is closed.  To open it, run on the server:\n    .venv/bin/python configure.py\n";
    }

    location / {
        # the player only ever reads
        if (\$request_method !~ ^(GET|HEAD)\$) { return 405; }
        proxy_pass http://127.0.0.1:$PORT;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        # unbuffered: /api/events is a live stream, /api/time is timed by
        # the browser, and clips are read with Range requests
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 1h;
        # the player's code compressed (the schedule comes gzipped already;
        # clips, the live stream and /api/time are left as they are)
        gzip on;
        gzip_proxied any;
        gzip_vary on;
        gzip_min_length 1024;
        gzip_types application/javascript text/javascript text/css application/json;
    }
$SSL_BLOCK
}
$REDIRECT_BLOCK
EOF

    # HTTP/2 on the HTTPS side.  Over HTTP/1.1 a browser opens at most 6
    # connections to a site, and the player keeps several open (the live
    # stream, two videos, a speed test, the video it is leaving): past 6 a
    # new video waits for a free one and the channel looks stuck loading.
    # Over HTTP/2 they share one connection.  certbot writes the 443 lines
    # without it; added here, and again after certbot.
    NGINX_VER="$(nginx -v 2>&1 | sed -n 's#.*nginx/\([0-9.]*\).*#\1#p')"
    add_http2() {
        local f="$1"
        if [ "$DRY_RUN" = true ]; then echo "[DRY-RUN] would turn on HTTP/2 in $f"; return 0; fi
        grep -Eq 'listen[^;]*443[^;]*ssl' "$f" || return 0       # no HTTPS yet
        if printf '%s\n%s\n' 1.25.1 "$NGINX_VER" | sort -V -C; then
            # nginx 1.25.1 and later: its own line ("listen ... http2" is old)
            grep -q '^[[:space:]]*http2 on;' "$f" ||
                sed -i '0,/server_tokens off;/s//server_tokens off;\n    http2 on;/' "$f"
        else
            sed -i -E '/listen[^;]*443[^;]*ssl/{/http2/!s/ ssl/ ssl http2/}' "$f"
        fi
    }
    write_limit_zone
    add_limit "$SITE_AVAILABLE"
    add_http2 "$SITE_AVAILABLE"

    run ln -sf "$SITE_AVAILABLE" "$SITE_ENABLED"
    # Debian's stock "default" site claims default_server and would catch
    # requests by IP; videoInterleaving's script removes it too.
    if [ -e /etc/nginx/sites-enabled/default ]; then
        log_info "Disabling nginx's stock 'default' site (as videoInterleaving does)"
        run rm -f /etc/nginx/sites-enabled/default
    fi

    if [ "$DRY_RUN" = false ]; then
        if ! nginx -t >/dev/null 2>&1 && grep -q 'http2' "$SITE_AVAILABLE"; then
            # an nginx without HTTP/2: the site as before, without it
            sed -i -E '/^[[:space:]]*http2 on;/d; s/ ssl http2/ ssl/' "$SITE_AVAILABLE"
            log_warning "nginx would not take HTTP/2 – the site stays on HTTP/1.1"
        fi
        if nginx_test="$(nginx -t 2>&1)"; then
            if [ "$HAVE_SYSTEMD" = true ]; then
                systemctl reload nginx 2>/dev/null || systemctl restart nginx
            else
                nginx -s reload 2>/dev/null || true
            fi
            log_success "nginx site enabled"
        else
            printf '%s\n' "$nginx_test" | sed 's/^/   /'
            log_error "nginx rejected the configuration; PyTV's site was disabled again."
            rm -f "$SITE_ENABLED"
            exit 1
        fi
    fi

    if [ "$RUN_CERTBOT" = true ]; then
        if [ -z "$SERVER_NAME" ]; then
            log_warning "--certbot: no domain to get a certificate for (use --domain or --add-domain)"
        elif [ "${#UNCOVERED[@]}" -eq 0 ] && [ "${#CERT_EXTRA[@]}" -eq 0 ]; then
            log_success "Certificate '$CERT_NAME' already covers every name – certbot not needed"
        else
            what=""
            [ "${#UNCOVERED[@]}" -gt 0 ] && what="adding ${UNCOVERED[*]}"
            [ "${#CERT_EXTRA[@]}" -gt 0 ] && what="${what:+$what, }dropping ${CERT_EXTRA[*]}"
            log_step "🔒 certbot ($what)"
            if ! command -v certbot >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
                run apt-get install -y certbot python3-certbot-nginx
            fi
            if run "${CERTBOT_CMD[@]}"; then
                CERTBOT_DONE=true
                if [ "$DRY_RUN" = false ] && ! grep -Eq 'http2' "$SITE_AVAILABLE"; then
                    cp "$SITE_AVAILABLE" "$SITE_AVAILABLE.pre-http2"
                    add_http2 "$SITE_AVAILABLE"
                    if nginx -t >/dev/null 2>&1; then
                        rm -f "$SITE_AVAILABLE.pre-http2"
                        systemctl reload nginx 2>/dev/null || nginx -s reload 2>/dev/null || true
                        log_success "HTTP/2 on for https"
                    else
                        mv "$SITE_AVAILABLE.pre-http2" "$SITE_AVAILABLE"
                        log_warning "nginx would not take HTTP/2 – left as certbot wrote it"
                    fi
                fi
                [ "$DRY_RUN" = true ] || { UNCOVERED=(); CERT_EXTRA=(); log_success "Certificate up to date: ${NAMES[*]}"; }
            else
                log_warning "certbot did not finish – each name's DNS must point to this server first."
                log_warning "The site still works over http; run it again later:  sudo ${CERTBOT_CMD[*]}"
            fi
        fi
    fi
fi

# --------------------------------------------------------------------------
# 3. Firewall (ufw)
# --------------------------------------------------------------------------
# Visitors come through nginx, so the programs behind it (PyTV's port and
# videoInterleaving's) need no rule.  Unlike videoInterleaving this also
# installs ufw if it is missing and turns it on (--no-ufw-enable: only add the
# rules).  SSH is allowed first, and ufw stays off when the chosen port is not
# one sshd listens on, so your session is not cut off.
if [ "$UFW_SETUP" = true ]; then
    log_step "🔥 Configuring Firewall..."

    if ! command -v ufw >/dev/null 2>&1; then
        if command -v apt-get >/dev/null 2>&1; then
            run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q ufw
        else
            log_warning "ufw is not installed and there is no apt-get: firewall skipped"
        fi
    fi
fi
if [ "$UFW_SETUP" = true ] && command -v ufw >/dev/null 2>&1; then
    if ufw status 2>/dev/null | head -1 | grep -q "Status: active"; then
        UFW_ACTIVE=true
        log_success "UFW firewall is active"
    else
        UFW_ACTIVE=false
        log_warning "UFW firewall is inactive"
    fi

    choose_ssh_ports
    WEB_RULE="Nginx Full"         # ufw profile nginx installs; else the ports
    ufw app info "Nginx Full" >/dev/null 2>&1 || WEB_RULE="80,443/tcp"

    firewall_rules=()
    for p in $SSH_PORTS; do firewall_rules+=("$p/tcp:SSH"); done
    firewall_rules+=(
        "$WEB_RULE:Nginx Full (80/443)"
        "2323/tcp:videoInterleaving ASCII telnet"
    )
    # earlier versions opened these; taking a rule away is left to you
    unneeded=(1978 1980 2324 2423 8888)
    [ ! -e /etc/nginx/sites-enabled/videointerleaving ] || unneeded+=(2424 8080)
    if [ "$USE_NGINX" = true ]; then
        unneeded+=("$PORT")
    else
        firewall_rules+=("$PORT/tcp:PyTV player")
    fi

    added_count=0
    for rule_info in "${firewall_rules[@]}"; do
        rule="${rule_info%%:*}"
        desc="${rule_info#*:}"
        if ufw show added 2>/dev/null | grep -qE "ufw allow '?$rule'?\$"; then
            log_info "  $rule already allowed  # $desc"
        elif [ "$DRY_RUN" = true ]; then
            echo "[DRY-RUN] would run: ufw allow $rule  # $desc"
        elif ufw allow "$rule" >/dev/null 2>&1; then
            added_count=$((added_count + 1))
        else
            log_warning "  could not add: ufw allow $rule  # $desc"
            [ "$desc" = "SSH" ] && SSH_OK=false
        fi
    done
    [ "$DRY_RUN" = true ] || log_success "Added $added_count firewall rule(s); SSH on: ${SSH_PORTS:-no port}"

    if [ "$UFW_ACTIVE" = false ]; then
        if [ "$UFW_ENABLE" != true ]; then
            log_info "Rules added; ufw left off (--no-ufw-enable).  Turn on:  sudo ufw enable"
        elif [ "$SSH_OK" != true ]; then
            log_error "SSH is not sure to stay open – NOT turning ufw on, so you are not locked out"
        else
            run ufw --force enable
            log_success "ufw is on (default: deny incoming, allow outgoing)"
        fi
    fi
    old_rules="$(ufw show added 2>/dev/null || true)"
    for p in "${unneeded[@]}"; do
        if grep -qE "^ufw allow $p(/tcp)?\$" <<< "$old_rules"; then
            log_warning "Port $p is open and need not be.  To close it:  sudo ufw delete allow $p/tcp"
        fi
    done
fi

# --------------------------------------------------------------------------
# 4. fail2ban (SSH) and automatic security updates
# --------------------------------------------------------------------------
if [ "$HARDEN" = true ]; then
    log_step "🛡️  fail2ban and security updates"
    if ! command -v apt-get >/dev/null 2>&1; then
        log_warning "No apt-get: skipping (install fail2ban and automatic updates yourself)"
    else
        NEED_PKGS=()
        command -v fail2ban-client >/dev/null 2>&1 || NEED_PKGS+=(fail2ban)
        # the journal backend (no auth.log, Debian 12+) needs python3-systemd
        if [ ! -f /var/log/auth.log ]; then
            dpkg -s python3-systemd >/dev/null 2>&1 || NEED_PKGS+=(python3-systemd)
        fi
        dpkg -s unattended-upgrades >/dev/null 2>&1 || NEED_PKGS+=(unattended-upgrades)
        if [ "${#NEED_PKGS[@]}" -gt 0 ]; then
            run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q "${NEED_PKGS[@]}"
        fi

        # fail2ban: SSH jail only.  Leave any jail config the user already has.
        JAIL=/etc/fail2ban/jail.d/pytv.local
        if [ -f /etc/fail2ban/jail.local ] && [ ! -f "$JAIL" ]; then
            log_info "/etc/fail2ban/jail.local exists – leaving fail2ban as you set it"
        else
            # Debian 12+/Ubuntu 24.04 log SSH to the journal, not auth.log
            F2B_BACKEND=auto
            [ -f /var/log/auth.log ] || F2B_BACKEND=systemd
            # Debian's Fail2Ban blocks with nft; without it no ban would work
            F2B_ACTION=""
            if ! command -v nft >/dev/null 2>&1 && command -v iptables >/dev/null 2>&1; then
                F2B_ACTION=$'\nbanaction = iptables-multiport'
            fi
            put_file "$JAIL" <<EOF
# Written by pytvProject/setup_server.sh – re-run it to change.
# Unban yourself:  sudo fail2ban-client set sshd unbanip <your IP>
[sshd]
enabled  = true
backend  = $F2B_BACKEND
maxretry = 5
findtime = 10m
bantime  = 1h
ignoreip = 127.0.0.1/8 ::1$F2B_ACTION
EOF
            if [ "$HAVE_SYSTEMD" = true ]; then
                run systemctl enable --now fail2ban >/dev/null 2>&1 || true
                run systemctl restart fail2ban || log_warning "fail2ban did not restart – see: journalctl -u fail2ban"
            fi
            log_success "fail2ban: SSH jail on (5 tries / 10 min → 1 h ban)"
        fi
        if [ "$USE_NGINX" = true ]; then
            setup_web_jail
            BOTSWARM=(${IGNORE_IPS[@]+"${IGNORE_IPS[@]}"})
            [ "$DRY_RUN" = false ] || BOTSWARM+=(--dry-run)
            bash "$PROJECT_DIR/utilities/setup_fail2ban.sh" ${BOTSWARM[@]+"${BOTSWARM[@]}"} ||
                log_warning "The botswarm jails were not set up; the site works without them"
        fi

        # unattended-upgrades: turn on the periodic run unless already set
        AUTO=/etc/apt/apt.conf.d/20auto-upgrades
        if [ -f "$AUTO" ] && grep -q 'Unattended-Upgrade "1"' "$AUTO"; then
            log_success "Automatic security updates: already configured ($AUTO)"
        else
            put_file "$AUTO" <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
            log_success "Automatic security updates: on (security origin only, no reboots)"
        fi
    fi
fi

# --------------------------------------------------------------------------
# Summary
# --------------------------------------------------------------------------
echo ""
echo "================================================================"
if [ "$DRY_RUN" = true ]; then
    log_success "Dry run complete – nothing was changed"
else
    log_success "PyTV server ready"
fi
echo "   service:  sudo systemctl status $SERVICE     log: $LOG_FILE"
if [ "$USE_NGINX" = true ]; then
    if [ -n "${SERVER_NAME:-}" ]; then
        for d in $SERVER_NAME; do
            case " ${UNCOVERED[*]} " in
                *" $d "*) echo "   player:   http://$d/   (no certificate yet)" ;;
                *)        echo "   player:   https://$d/" ;;
            esac
        done
        if [ "${#UNCOVERED[@]}" -gt 0 ] && [ "$CERTBOT_DONE" != true ]; then
            echo ""
            log_info "For HTTPS on ${UNCOVERED[*]}, once their DNS points here:"
            echo "   sudo ${CERTBOT_CMD[*]}"
            echo "   (or re-run this script with --certbot)"
        elif [ "${#CERT_EXTRA[@]}" -gt 0 ] && [ "$CERTBOT_DONE" != true ]; then
            echo ""
            log_info "The certificate still covers ${CERT_EXTRA[*]}, which this site no longer has;"
            log_info "renewing fails once their DNS points elsewhere.  To take them out:"
            echo "   sudo ${CERTBOT_CMD[*]}"
            echo "   (or re-run this script with --certbot)"
        fi
    else
        echo "   player:   http://<this server's IP>/"
    fi
else
    echo "   player:   http://<this server's IP>:$PORT/"
fi
if [ "$SETUP_ALWAYS" = true ]; then
echo "   setup:    always on – the link: .venv/bin/python configure.py --show-link"
else
echo "   channels: .venv/bin/python configure.py  (as $RUN_USER; open the link it prints"
echo "             – https://<your site>/setup/... – and press Finish)"
fi
echo "   clock:    chronyc tracking   (System time should be well under 1 ms)"
echo "================================================================"
