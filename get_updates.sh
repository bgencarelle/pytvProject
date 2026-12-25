#!/usr/bin/env bash
#
# get_updates.sh – this machine (a backup web server, or a kiosk) gets its
# channels from the main site.
#
#   bash get_updates.sh          # asks everything it needs to know
#   bash get_updates.sh --now    # no questions: get the latest (once it is set up)
#
# The first time: what this machine is, the main site's address, and the name
# and password from the main site's setup page (Watching → Kiosks and other
# web servers → Add a machine).  It also offers what is still missing here:
# PyTV itself (bootstrap.sh), the web server and its setup page
# (setup_server.sh).  After that: Enter gets the latest.
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
stopped() { printf '\nstopped – nothing more done\n'; exit 2; }
trap stopped INT
. utilities/menu.sh
[ -f utilities/packages.sh ] && . utilities/packages.sh

PY=.venv/bin/python TOOL=utilities/kiosk_update.py CONF="$HOME/.config/pytv/update.json"
UNITS="${PYTV_UNITS:-/etc/systemd/system}"        # (another folder: the tests)
kind="" site="" name="" quality="" night="" go="" tries="" out="" movies=()

ok_site() { case "$1" in ""|*" "*|-*) echo "  ⚠ the address of the main site, e.g. tv.example.org"; return 1 ;; esac; }
ok_name() { case "$1" in ""|*[!A-Za-z0-9_-]*) echo "  ⚠ the name you gave it there: letters, digits, - and _"; return 1 ;; esac; }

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
    { IFS= read -r site; IFS= read -r name; IFS= read -r quality; } < <("$PY" -c '
import json, sys
d = json.load(open(sys.argv[1]))
print((d.get("sites") or [""])[0], d.get("name", ""), d.get("quality", ""), sep="\n")' "$CONF" 2>/dev/null)
    case "$quality" in "") ;; web) kind=web ;; *) kind=kiosk ;; esac
    crontab -l 2>/dev/null | grep -q '# pytv kiosk_update' && night=yes
    return 0
}

questions() {
    before
    while true; do
        menu kind "What is this machine?" "${kind:-web}" \
            web "a backup web server" kiosk "a kiosk (plays on its own screen)" || exit 1
        if [ "$kind" = web ]; then quality=web; else
            case "$quality" in 360|480|720|1080|all) ;; *) quality=480 ;; esac
            menu quality "Which picture size should it play?" "$quality" \
                480 "480p – about 7 GB" 720 "720p – about 12 GB" 1080 "1080p" 360 "360p – for slow machines" all "everything, the originals too"
        fi
        typed site "The main site's address" ok_site "$site"
        local host="${site#*://}"; host="${host%%/*}"
        if grep -qsF "$host" /etc/nginx/sites-available/pytv; then
            echo "  ⚠ this machine itself answers for $host – is it really not the main site?"
        fi
        [ -n "$name" ] || { [ "$kind" = web ] && name=backup || name=kiosk; }
        typed name "Its name on the main site's setup page" ok_name "$name"
        menu night "Get the latest by itself every night?" "${night:-no}" no "no" yes "yes, at 04:00"
        echo
        echo "  This machine:  $([ "$kind" = web ] && echo "a backup web server" || echo "a kiosk, $quality")"
        echo "  Main site:     $site   (as \"$name\")"
        echo "  Every night:   $([ "$night" = yes ] && echo "at 04:00" || echo "no")"
        echo "  Its channels and looks become the main site's; changes made only here are replaced."
        menu go "Is this right?" yes yes "yes, go on" no "no, ask again" stop "stop"
        case "$go" in yes) return ;; stop) stopped ;; esac
    done
}

password() {                     # only asked for when there is none yet, or it isn't accepted any more
    if out="$(tool --setup --kept --site "$site" --name "$name" --quality "$quality" 2>&1)"; then return; fi
    case "$out" in *"no password kept"*) ;; *) printf '%s\n' "$out" | grep "⚠" | grep -v "no address had" | head -1 ;; esac
    for tries in 1 2 3; do
        printf 'Password for "%s" (you won'"'"'t see it): ' "$name"
        IFS= read -rs PYTV_UPDATE_PASSWORD || stopped
        echo
        if [ -n "$PYTV_UPDATE_PASSWORD" ]; then
            export PYTV_UPDATE_PASSWORD
            out="$(tool --setup --site "$site" --name "$name" --quality "$quality" 2>&1)" && { unset PYTV_UPDATE_PASSWORD; return; }
            printf '%s\n' "$out" | grep "⚠" | grep -v "no address had" | head -1
        fi
    done
    echo "⚠ That didn't work – nothing changed.  Check the name and make a new password there."
    exit 1
}

lacking() {                      # programs this version uses that aren't installed here
    local list
    . utilities/packages.sh      # (as just updated)
    list="$(packages_missing | tr '\n' ' ')"; list="${list% }"
    [ -n "$list" ] || return 0
    if [ "$1" = --now ]; then echo "⚠ not installed: $list – bash get_updates.sh installs them"; return 0; fi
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
    echo "── PyTV: the latest from the main site"
    git pull -q --ff-only || echo "⚠ couldn't update PyTV itself – going on with what is here"
    if [ ! -x "$PY" ]; then
        menu go "PyTV isn't installed here yet. Install it now? (asks for sudo, takes a few minutes)" yes yes "yes" no "stop"
        [ "$go" = yes ] || stopped
        bash bootstrap.sh --no-pull && [ -x "$PY" ] || { echo "⚠ the installation didn't finish"; exit 1; }
    fi
    lacking "${1:-}"
    find_movies
    go=now
    if [ ! -f "$CONF" ]; then go=change
    elif [ "${1:-}" != --now ]; then
        menu go "What would you like?" now now "get the latest" night "every night by itself: on or off" change "change the settings" stop "stop"
    fi
    case "$go" in
        stop) stopped ;;
        night) menu night "Get the latest by itself every night?" no no "no" yes "yes, at 04:00"
               tool --nightly "$([ "$night" = yes ] && echo 04:00 || echo off)"; exit ;;
        change)
            [ "${1:-}" = --now ] && { echo "⚠ not set up yet: bash get_updates.sh"; exit 1; }
            questions
            password
            [ "$kind" = web ] && server
            find_movies
            if [ "$night" = yes ] || [ -n "$(command -v crontab)" ]; then
                tool --nightly "$([ "$night" = yes ] && echo 04:00 || echo off)"
            fi ;;
    esac
    echo "── Getting the channels"
    tool; exit
}
main "$@"
