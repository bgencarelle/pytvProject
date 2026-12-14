#!/bin/bash
#
# runKiosk.sh – browser-player kiosk (e.g. Raspberry Pi with a desktop).
#
# Starts the Python schedule/media server and opens the player full-screen
# in Chromium with autoplay allowed.  The web remote (/action?cmd=…) drives
# the browser.  Assumes bootstrap.sh has been run.
#
#   bash runKiosk.sh            # port 8080
#   PORT=9000 bash runKiosk.sh
#
cd "$(dirname "$0")"
PORT="${PORT:-8080}"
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
  "http://localhost:$PORT/"
