#!/usr/bin/env bash
#
# get_updates.sh – make this web server a copy of the main site, and keep it so.
#
#   bash get_updates.sh tv.example.org     # the first time: the main site's address
#   bash get_updates.sh                    # from then on
#
# The first time it asks for the password (main site's setup page: Watching →
# Kiosks and other web servers → Add a machine, name: backup).  After that it
# asks nothing: run it whenever the channels changed.
# Another name or size:  NAME=… QUALITY=480 bash get_updates.sh tv.example.org
main() {
    cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
    SITE="${1:-}"
    NAME="${NAME:-backup}"
    QUALITY="${QUALITY:-web}"
    local py=.venv/bin/python tool=utilities/kiosk_update.py movies="" conf="$HOME/.config/pytv/update.json" host yes tries out

    if [ "$(id -u)" -eq 0 ]; then echo "⚠ Please run it without sudo."; exit 1; fi
    if [ ! -x "$py" ]; then echo "⚠ PyTV isn't set up here yet – run: bash bootstrap.sh"; exit 1; fi
    if [ ! -f "$conf" ] && [ -z "$SITE" ]; then
        echo "The first time, add the main site's address:  bash get_updates.sh tv.example.org"; exit 1
    fi
    host="${SITE#*://}"; host="${host%%/*}"
    if [ -n "$host" ] && grep -qsF "$host" /etc/nginx/sites-available/pytv; then
        read -rp "This machine itself answers for $host. Is it really the backup? [y/N] " yes
        case "$yes" in y|Y|yes) ;; *) echo "Nothing changed."; exit 1 ;; esac
    fi

    echo "── Getting the latest PyTV"
    git pull --ff-only || echo "⚠ couldn't update PyTV itself – going on with what is here"

    # the movies folder the web player here plays
    movies="$(sed -n 's/^ExecStart=.* --movies //p' /etc/systemd/system/pytv-web.service 2>/dev/null | sed 's/ --build$//' | tail -1)"

    if [ ! -f "$conf" ]; then
        for tries in 1 2 3; do
            read -rsp "Password for \"$NAME\" (you won't see it): " PYTV_UPDATE_PASSWORD || exit 1
            echo
            export PYTV_UPDATE_PASSWORD
            [ -n "$PYTV_UPDATE_PASSWORD" ] &&
                out="$("$py" "$tool" --setup --site "$SITE" --name "$NAME" --quality "$QUALITY" 2>&1)" && break
            printf '%s\n' "$out" | grep "⚠" | grep -v "no address had" | head -1
            [ "$tries" = 3 ] && { echo "⚠ That didn't work. Nothing changed."; exit 1; }
            echo "Try again."
        done
        unset PYTV_UPDATE_PASSWORD
    fi

    echo "── Getting the channels"
    exec "$py" "$tool" ${movies:+--movies "$movies"}
}
main "$@"
