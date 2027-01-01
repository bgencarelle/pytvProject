#!/usr/bin/env bash
#
# sync.sh – this machine (a backup web server, or a kiosk) gets its
# channels from the main site.
#
#   bash sync.sh          # asks everything it needs to know
#   bash sync.sh --now    # no questions: get the latest (once it is set up)
#   bash sync.sh --kiosk [--from ADDRESS] [--port N]    # this computer plays (kiosk.sh runs this)
#
# The first time: what this machine is, the main server's address, and one
# login there (yours, with ssh) so it lets this machine's own key in – a key
# that can fetch channel files and nothing else (machines.sh there).  It also
# offers what is still missing here: PyTV itself (bootstrap.sh), programs, the
# web server and its setup page (setup_server.sh); for a kiosk, a second server
# for when the main one is down, and starting by itself (setup_autostart.sh).
# After that: Enter gets the latest.
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
stopped() { printf '\nstopped – nothing more done\n'; exit 2; }
trap stopped INT
. utilities/menu.sh
[ -f utilities/packages.sh ] && . utilities/packages.sh

PY=.venv/bin/python TOOL=utilities/sync_client.py CONF="$HOME/.config/pytv/update.json"
UNITS="${PYTV_UNITS:-/etc/systemd/system}"        # (another folder: the tests)
role=main spare="" bsite="" bport="" auto="" new_kiosk=0
kind="" site="" port="" name="" user="" quality="" night="" go="" out="" movies=()

ok_site() { case "$1" in ""|-*|*[!A-Za-z0-9.:-]*) echo "  ⚠ the address of the main server, e.g. tv.example.org"; return 1 ;; esac; }
ok_port() { case "$1" in ""|*[!0-9]*|??????*) echo "  ⚠ a number, e.g. 22"; return 1 ;; esac; }
ok_name() { case "$1" in ""|-*|*[!A-Za-z0-9_-]*) echo "  ⚠ letters, digits, - and _"; return 1 ;; esac; [ ${#1} -le 31 ] || { echo "  ⚠ up to 31 letters"; return 1; }; }
ok_user() { case "$1" in ""|-*|*[!A-Za-z0-9._-]*) echo "  ⚠ the name you log in with there"; return 1 ;; esac; }

# the movies folder the web player here plays
find_movies() {
    local d
    d="$(sed -n 's/^ExecStart=.* --movies //p' "$UNITS/pytv-web.service" 2>/dev/null | sed 's/ --build$//' | tail -1)"
    movies=(); [ -n "$d" ] && movies=(--movies "$d")
}
tool() { "$PY" "$TOOL" ${movies[@]+"${movies[@]}"} "$@"; }

# what was answered last time: Enter keeps it
before() {
    [ -f "$CONF" ] || return 0
    { IFS= read -r site; IFS= read -r port; IFS= read -r name; IFS= read -r quality; IFS= read -r bsite; IFS= read -r bport; } < <("$PY" -c '
import json, sys
from urllib.parse import urlsplit
d = json.load(open(sys.argv[1]))         # (or of the web download before: its address)
print(d.get("host") or urlsplit((d.get("sites") or [""])[0]).hostname or "", d.get("port") or "",
      d.get("name", ""), d.get("quality", ""),
      (d.get("backup") or {}).get("host", ""), (d.get("backup") or {}).get("port", ""), sep="\n")' "$CONF" 2>/dev/null)
    case "$quality" in "") ;; web) kind=web ;; *) kind=kiosk ;; esac
    case "$(crontab -l 2>/dev/null | grep '# pytv kiosk_update')" in "") ;; '*/'*) night=often ;; *) night=yes ;; esac
    return 0
}

by_itself() {                    # asks; $night: no, yes or often
    menu night "Get the latest by itself?" "${night:-no}" no "no" yes "every night at 04:00" often "every 5 minutes (a second server viewers use too)"
}
by_itself_on() { local at; case "$night" in yes) at=04:00 ;; often) at=5m ;; *) at=off ;; esac; tool --nightly "$at"; }

questions() {
    before
    while true; do
        [ $new_kiosk -eq 1 ] || menu kind "What is this machine?" "${kind:-web}" \
            web "a backup web server" kiosk "a kiosk (plays on its own screen)" || exit 1
        if [ "$kind" = web ]; then quality=web; else
            case "$quality" in 360|480|720|1080|all) ;; *) quality=480 ;; esac
            menu quality "Which picture size should it play?" "$quality" \
                480 "480p – about 7 GB" 720 "720p – about 12 GB" 1080 "1080p" 360 "360p – for slow machines" all "everything, the originals too"
        fi
        typed site "The main server's address" ok_site "${from:-$site}"
        typed port "Its SSH port" ok_port "${from_port:-${port:-22}}"
        if grep -qsF "$site" /etc/nginx/sites-available/pytv; then
            echo "  ⚠ this machine itself answers for $site – is it really not the main server?"
        fi
        [ -n "$name" ] || { [ "$kind" = web ] && name=backup || name=kiosk; }
        typed name "A name for this machine, one of its own" ok_name "$name"
        by_itself
        echo
        echo "  This machine:  $([ "$kind" = web ] && echo "a backup web server" || echo "a kiosk, $quality")"
        echo "  Main server:   $site, port $port   (as \"$name\")"
        echo "  By itself:     $(case "$night" in yes) echo "every night at 04:00" ;; often) echo "every 5 minutes" ;; *) echo "no" ;; esac)"
        echo "  Its channels and looks become the main site's; changes made only here are replaced."
        menu go "Is this right?" yes yes "yes, go on" no "no, ask again" stop "stop"
        case "$go" in yes) return ;; stop) stopped ;; esac
    done
}

# a kiosk's second server, for when the main one is down
second() {
    menu spare "A backup server to use when the main one is down?" "$([ -n "$bsite" ] && echo yes || echo no)" no "no" yes "yes"
    if [ "$spare" = no ]; then [ -z "$bsite" ] || tool --no-backup; return 0; fi
    local main="$site" site port role=backup
    other() { ok_site "$1" || return 1; [ "$1" != "$main" ] || { echo "  ⚠ that is the main server"; return 1; }; }
    typed site "The backup server's address" other "$bsite"
    typed port "Its SSH port" ok_port "${bport:-22}"
    let_in || echo "  Going on without a backup server; bash sync.sh, change the settings, asks again."
}

# a kiosk plays the size that is fetched – by itself once it is switched on, if
# wanted (a Raspberry Pi: yes unless told otherwise, its desktop logs in alone;
# any other computer may be somebody's own: no)
autostart() {
    local q="$quality" is=no login=""
    [ "$q" = all ] && q=source
    "$PY" utilities/machine_check.py --save "quality=$q" >/dev/null || echo "⚠ couldn't save the picture size"
    command -v raspi-config >/dev/null 2>&1 && login=--login
    [ -n "$login" ] && [ -z "$was_set_up" ] && is=yes
    bash setup_autostart.sh --status >/dev/null 2>&1 && is=yes
    menu auto "Play by itself whenever this computer starts?" "$is" yes "yes" no "no"
    if [ "$auto" = yes ]; then bash setup_autostart.sh --quality "$q" $login || echo "⚠ that didn't work – going on"
    elif bash setup_autostart.sh --status >/dev/null 2>&1; then bash setup_autostart.sh --remove; fi
}

# the main server (role=backup: the backup server) lets this machine's key in
let_in() {
    local key how rc new=1
    [ -f "${CONF%/*}/sync_key" ] && new=0
    key="$(tool --key)" && [ -n "$key" ] || { echo "⚠ couldn't make a key"; exit 1; }
    works() {
        if [ $role = backup ]; then out="$(tool --backup --host "$site" --port "$port" 2>&1)"
        else out="$(tool --setup --host "$site" --port "$port" --name "$name" --quality "$quality" 2>&1)"; fi
    }
    echo
    echo "  (If it asks whether this is the right server: type yes.)"
    [ $new -eq 0 ] && works && return           # (a key made just now: nobody knows it yet)
    menu how "The $role server has to let this machine in, once" login \
        login "log in there now, as I do with ssh" paste "I'll run a line there myself" stop "stop"
    if [ "$how" = stop ]; then [ $role = backup ] && return 1; stopped; fi
    while true; do
        if [ "$how" = login ]; then
            typed user "Your login name on the $role server" ok_user "${user:-$(whoami)}"
            echo "  Logging in to $site.  It may ask for your password there twice: for the login, and for sudo."
            # shellcheck disable=SC2029
            ssh -t -p "$port" "$user@$site" "d=\$(systemctl show -p WorkingDirectory --value pytv-web 2>/dev/null); [ -f \"\$d/machines.sh\" ] || { echo '⚠ PyTV there is too old, or not set up: git pull there first'; exit 4; }; sudo bash \"\$d/machines.sh\" --add $name '$key'"
            rc=$?
            if [ $rc -eq 3 ]; then typed name "Another name for this machine" ok_name; continue; fi
        else
            echo "  On the $role server, in the PyTV folder, run:"
            echo
            echo "sudo bash machines.sh --add $name '$key'"
            echo
            printf '  Enter once that is done: '; IFS= read -r _ || stopped
        fi
        works && return
        printf '%s\n' "$out" | grep "⚠" | head -1
        menu go "That didn't work yet" again again "try again" stop "stop"
        if [ "$go" != again ]; then [ $role = backup ] && return 1; stopped; fi
    done
}

lacking() {                      # programs this version uses that aren't installed here
    local list
    . utilities/packages.sh      # (as just updated)
    list="$(packages_missing | tr '\n' ' ')"; list="${list% }"
    [ -n "$list" ] || return 0
    if [ "$1" = --now ]; then echo "⚠ not installed: $list – bash sync.sh installs them"; return 0; fi
    menu go "Some programs PyTV uses are missing here: $list. Install them now? (asks for sudo)" yes yes "yes" no "not now"
    [ "$go" = yes ] || return 0
    sudo apt-get update -qq
    # shellcheck disable=SC2086
    packages_install $list || echo "⚠ going on without those"
}

server() {                       # what a web server still lacks here
    [ -d "$UNITS" ] || return 0
    if [ ! -f "$UNITS/pytv-web.service" ]; then
        menu go "The web server isn't set up here yet. Set it up now? (asks for sudo)" yes yes "yes" no "not now"
    elif [ ! -f "$UNITS/pytv-setup.service" ]; then
        menu go "The setup page isn't running here. Turn it on? (asks for sudo)" yes yes "yes" no "not now"
    else return 0; fi
    [ "$go" = yes ] && { sudo bash setup_server.sh --setup-always || echo "⚠ that didn't finish – going on"; }
    return 0
}

main() {
    if [ "$(id -u)" -eq 0 ]; then echo "⚠ Please run it without sudo (it asks when it needs it)."; exit 1; fi
    if [ $new_kiosk -eq 1 ] && { grep -qs '"quality": "web"' "$CONF" || [ -f "$UNITS/pytv-web.service" ]; }; then
        echo "⚠ This computer is a PyTV web server: kiosk.sh would change what it has for its viewers.  Nothing done."
        echo "  Its latest channels:  bash sync.sh     Play them here:  bash runPytv.sh"
        exit 1
    fi
    echo "── PyTV: the latest from the main server"
    local was; was="$(git rev-parse HEAD 2>/dev/null)"
    git pull -q --ff-only || echo "⚠ couldn't update PyTV itself – going on with what is here"
    if [ ! -x "$PY" ]; then
        go=yes
        [ $new_kiosk -eq 1 ] || menu go "PyTV isn't installed here yet. Install it now? (asks for sudo, takes a few minutes)" yes yes "yes" no "stop"
        [ "$go" = yes ] || stopped
        bash bootstrap.sh --no-pull && [ -x "$PY" ] || { echo "⚠ the installation didn't finish"; exit 1; }
    fi
    lacking "${1:-}"
    find_movies
    # new code: a running website or player starts again with it (the setup page notices by itself)
    local m="${movies[1]:-${PYTV_MOVIES_PATH:-movies}}"
    if [ "$was" != "$(git rev-parse HEAD 2>/dev/null)" ] && [ -d "$m" ]; then touch "$m/.pytv-changed"; echo "PyTV itself is updated."; fi
    go=now
    if ! grep -qs '"host"' "$CONF"; then go=change      # (none, or one of the web download before)
    elif [ "${1:-}" != --now ]; then
        menu go "What would you like?" now now "get the latest" night "by itself: every night, every 5 minutes, or not" change "change the settings" stop "stop"
    fi
    case "$go" in
        stop) stopped ;;
        night) before; by_itself; by_itself_on; exit ;;
        change)
            [ "${1:-}" = --now ] && { echo "⚠ not set up yet: bash sync.sh"; exit 1; }
            local was_set_up=""; grep -qs '"host"' "$CONF" && was_set_up=1
            questions
            let_in
            [ "$kind" = kiosk ] && { second; autostart; }
            [ "$kind" = web ] && server
            find_movies
            if [ "${night:-no}" != no ] || [ -n "$(command -v crontab)" ]; then by_itself_on; fi ;;
    esac
    echo "── Getting the channels"
    local rc; tool; rc=$?
    [ $new_kiosk -eq 1 ] && play
    exit $rc
}

play() {                         # kiosk.sh: what it is for
    echo "   (Picture breaks up, or sound stutters?  bash machine_check.sh)"
    if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && [ "$(uname -s)" != Darwin ]; then
        echo "── To play, on this computer's own screen:  bash runPytv.sh"
        return
    fi
    menu go "Play now?  (q quits, ← → change the channel)" yes yes "yes" no "no"
    [ "$go" = yes ] && exec bash runPytv.sh
}
first="" from="" from_port=""
while [ $# -gt 0 ]; do
    case "$1" in
        --now) first=--now ;;
        --kiosk) new_kiosk=1 kind=kiosk ;;
        --from) ok_site "${2:-}" || exit 2; from="$2"; shift ;;
        --port) ok_port "${2:-}" || exit 2; from_port="$2"; shift ;;
        *) echo "⚠ unknown: $1"; sed -n '6,9p' "$0" | sed 's/^# *//'; exit 2 ;;
    esac
    shift
done
main $first
