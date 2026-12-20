#!/bin/bash
#
# runKiosk.sh – browser-player kiosk (e.g. Raspberry Pi with a desktop).
# Not for installations: those run local players (runPytv.sh) – see
# docs/SYNC.md.
#
# Starts the Python schedule/media server and opens the player full-screen
# in Chromium with autoplay allowed.  The web remote (/action?cmd=…) drives
# the browser.  Assumes bootstrap.sh has been run.
#
#   bash runKiosk.sh            # port 8080
#   PORT=9000 bash runKiosk.sh
#   AUDIO_BIAS_MS=25 bash runKiosk.sh   # this box's measured browser audio delay
#
# A kiosk plays in step with the local players (main.py) and the other
# kiosks: tight sync (?steady=0 – re-cued past 40 ms, trimmed to within a
# few ms; chrony keeps the clocks together), and Chromium's sound, which
# leaves its speakers later than its video clock says, played that much
# early (?audio_bias_ms).  20 ms is what Chromium on Linux measured against
# the local player (utilities/audio_sync_test.py local browser --bias 0:
# its median); measure yours the same way on the box itself.
# STEADY=1: the public site's gentler sync instead (a slow box that hitches
# on re-cues).
#
cd "$(dirname "$0")"
PORT="${PORT:-8080}"
AUDIO_BIAS_MS="${AUDIO_BIAS_MS:-20}"
STEADY="${STEADY:-0}"
[ -d .venv ] && source .venv/bin/activate

python3 web_player.py --port "$PORT" --remote --build &
SERVER=$!
trap 'kill $SERVER 2>/dev/null' EXIT

# wait for the server
for _ in $(seq 1 50); do
  curl -s -o /dev/null "http://localhost:$PORT/api/time" && break
  sleep 0.2
done

BROWSER=""
for b in chromium chromium-browser google-chrome; do
  command -v "$b" >/dev/null && BROWSER="$b" && break
done
if [ -z "$BROWSER" ]; then
  echo "No Chromium found – open http://localhost:$PORT/ in a browser."
  wait $SERVER
  exit
fi

"$BROWSER" --kiosk --noerrdialogs --disable-infobars --no-first-run \
  --autoplay-policy=no-user-gesture-required \
  --disable-features=Translate --check-for-update-interval=31536000 \
  "http://localhost:$PORT/?steady=$STEADY&audio_bias_ms=$AUDIO_BIAS_MS"
