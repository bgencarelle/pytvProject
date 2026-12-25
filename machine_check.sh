#!/usr/bin/env bash
#
# machine_check.sh – finds what suits this machine (a kiosk) best, by trying
# it out: who decodes the videos, the picture size, the sound's timing.
# Takes a few minutes; a test picture and a low tone come up.  Nothing is
# changed before you say yes.
#
#   bash machine_check.sh          # in a terminal on the kiosk's own screen
#
# The settings go into ~/.config/pytv/machine.json (this machine only).
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
stopped() { printf '\nstopped – nothing changed\n'; exit 2; }
trap stopped INT
. utilities/menu.sh
PY=.venv/bin/python CHECK=utilities/machine_check.py ENVF="${PYTV_ENV_FILE:-/etc/environment}"
LAUNCHER="$HOME/.local/bin/pytv-autostart" go="" size="" dec="" looks=""
OLD='^(export )?(GST_PLUGIN_FEATURE_RANK|PYTV_AUDIO_SLAVE|PYTV_LOCAL_QUALITY)='

[ -x "$PY" ] || { echo "⚠ PyTV isn't installed here: bash bootstrap.sh"; exit 1; }
if pgrep -u "$(id -u)" -f 'python[0-9.]* main\.py' >/dev/null; then
    echo "⚠ PyTV is running: quit it first (q), then run this again."; exit 1
fi
if ! command -v parec >/dev/null && command -v apt-get >/dev/null; then
    menu go "The sound check needs a small program (pulseaudio-utils). Install it now? (asks for sudo)" yes yes "yes" no "no, leave the sound out"
    [ "$go" = yes ] && sudo apt-get install -y pulseaudio-utils
fi
if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    echo "⚠ No screen here (over SSH?): the picture can't be tried.  Better in a terminal on the kiosk's own screen."
fi

echo "── PyTV: what suits this machine?  (a few minutes; please play nothing else)"
OUT="$PWD/machine-check.log"
"$PY" "$CHECK" --out "$OUT" || { echo "⚠ the check didn't finish – nothing changed"; exit 1; }
found() { "$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["recommended"].get(sys.argv[2],""))' "$OUT" "$1"; }
size="$(found quality)" dec="$(found decoder)" tol="$(found audio_tolerance_ms)" slave="$(found audio_slave)"

if grep -q '"play"' "$OUT"; then
    menu looks "The moving test picture: did it look right?" yes yes "yes" no "no, it tore or broke up"
    if [ "$looks" = no ]; then
        if [ "$dec" = auto ]; then
            echo "  Then the processor should decode instead of the graphics chip."; dec=cpu
        else
            echo "  The videos are decoded by the processor already: it is the desktop or its graphics driver (README, section 6)."
        fi
    fi
fi
menu go "Use these settings: ${size}p, $([ "$dec" = cpu ] && echo "never the graphics chip's decoder" || echo "the graphics chip's decoder if there is one")?" yes \
    yes "yes" change "change them" no "no, leave everything as it is"
[ "$go" = no ] && { echo "Nothing changed."; exit 0; }
if [ "$go" = change ]; then
    menu size "Which picture size?" "$size" 360 "360p" 480 "480p" 720 "720p" 1080 "1080p – the originals, about 70 GB"
    menu dec "Who decodes the videos?" "$dec" auto "the graphics chip, if it can" cpu "always the processor"
fi
set -- "quality=$size" "decoder=$dec"
[ -n "$tol" ] && set -- "$@" "audio_tolerance_ms=$tol"
[ -n "$slave" ] && set -- "$@" "audio_slave=$slave"
"$PY" "$CHECK" --save "$@" || exit 1
echo "✓ saved"

# settings made by hand before would win over these
if grep -qE "$OLD" "$ENVF" 2>/dev/null; then
    echo; echo "Older settings in $ENVF would win over these:"
    grep -E "$OLD" "$ENVF" | sed 's/^/    /'
    menu go "Take them out? (asks for sudo; a copy stays in $ENVF.before-pytv-check)" yes yes "yes" no "no"
    if [ "$go" = yes ]; then
        sudo cp -p "$ENVF" "$ENVF.before-pytv-check" && sudo sed -i -E "/$OLD/d" "$ENVF" && echo "✓ taken out"
    fi
fi
if [ -f "$LAUNCHER" ] && [ ! -f "$HOME/.pytv-autostart-off" ] && grep -q '^export PYTV_LOCAL_QUALITY=' "$LAUNCHER"; then
    bash setup_autostart.sh >/dev/null && echo "✓ the start at boot uses the saved size"
fi
echo
echo "Restart the machine for all of it:  sudo reboot"
echo "If the ${size}p videos aren't here yet:  bash get_updates.sh → change the settings"
