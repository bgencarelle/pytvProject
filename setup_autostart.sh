#!/usr/bin/env bash
#
# setup_autostart.sh – start the local player (main.py, as runPytv.sh) by
# itself when this machine's desktop starts, and again if it stops – for an
# installation: a kiosk, a Pi.  Run bootstrap.sh first.
#
#   bash setup_autostart.sh                   # set it up
#   bash setup_autostart.sh --quality 480     # … playing the 480p copies (PYTV_LOCAL_QUALITY:
#                                             #     config.py stays as it is)
#   bash setup_autostart.sh --login           # … and log the desktop in by itself at boot
#                                             #     (Raspberry Pi: raspi-config; sudo asks)
#   bash setup_autostart.sh --status          # is it set up?
#   bash setup_autostart.sh --remove          # undo it
#   bash setup_autostart.sh --dry-run         # say what it would do
#
# Linux: ~/.config/autostart/pytv.desktop (the desktop's own autostart –
# Raspberry Pi OS, GNOME, KDE, Xfce, LXDE …).  macOS: a LaunchAgent,
# ~/Library/LaunchAgents/fun.pytv.autostart.plist.  Both run
# ~/.local/bin/pytv-autostart, which starts runPytv.sh, logs to
# pytv-local.log here, and starts it again 3 s after it stops – unless it
# was quit (exit 0) or ~/.pytv-autostart-off exists (touch it to keep it
# off without removing anything).  Nothing outside your home is changed,
# but --login.
set -u
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAUNCHER="$HOME/.local/bin/pytv-autostart"
DESKTOP="$HOME/.config/autostart/pytv.desktop"
PLIST="$HOME/Library/LaunchAgents/fun.pytv.autostart.plist"
quality="" login=0 mode=setup dry=0
while [ $# -gt 0 ]; do
  case "$1" in
    --quality) quality="${2:-}"; shift ;;
    --login) login=1 ;;
    --status) mode=status ;;
    --remove) mode=remove ;;
    --dry-run) dry=1 ;;
    -h|--help) sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "⚠ unknown: $1 (--help)" >&2; exit 2 ;;
  esac
  shift
done
case "$quality" in ""|source|[0-9]*) ;; *) echo "⚠ --quality: a height (480 …) or source" >&2; exit 2 ;; esac
mac=0; [ "$(uname -s)" = Darwin ] && mac=1
say() { echo "$@"; }
do_() { if [ $dry -eq 1 ]; then echo "  (would) $*"; else "$@"; fi; }
write() {                                  # write FILE (content on stdin)
  if [ $dry -eq 1 ]; then echo "  (would write) $1"; cat >/dev/null; return; fi
  mkdir -p "$(dirname "$1")" && cat > "$1"
}

if [ $mode = status ]; then
  if [ -f "$LAUNCHER" ] && { [ -f "$DESKTOP" ] || [ -f "$PLIST" ]; }; then
    q="$(sed -n 's/^export PYTV_LOCAL_QUALITY=//p' "$LAUNCHER")"
    say "autostart: on – $( [ $mac -eq 1 ] && echo "$PLIST" || echo "$DESKTOP" )" \
        "(runs $(sed -n 's/^# repo: //p' "$LAUNCHER")${q:+, quality $q})"
    [ -f "$HOME/.pytv-autostart-off" ] && say "  but kept off: ~/.pytv-autostart-off exists"
    exit 0
  fi
  say "autostart: off"; exit 1
fi

if [ $mode = remove ]; then
  [ $mac -eq 1 ] && [ -f "$PLIST" ] && do_ launchctl unload "$PLIST" 2>/dev/null
  do_ rm -f "$DESKTOP" "$PLIST" "$LAUNCHER"
  say "autostart removed (the desktop's auto-login, if set, is left as it is)"
  exit 0
fi

[ -x "$DIR/.venv/bin/python" ] || { echo "⚠ no .venv here – run bootstrap.sh first" >&2; exit 1; }
[ -f "$DIR/runPytv.sh" ] || { echo "⚠ no runPytv.sh in $DIR" >&2; exit 1; }

say "the launcher: $LAUNCHER"
write "$LAUNCHER" <<EOF
#!/bin/bash
# made by setup_autostart.sh – the local player, started again if it stops
# repo: $DIR
cd $(printf '%q' "$DIR") || exit 1
${quality:+export PYTV_LOCAL_QUALITY=$quality}
LOG=$(printf '%q' "$DIR/pytv-local.log")
sleep 5                                   # the desktop settles first
while true; do
  [ -f "\$HOME/.pytv-autostart-off" ] && exit 0
  echo "\$(date '+%F %T') starting the local player" >> "\$LOG"
  bash runPytv.sh >> "\$LOG" 2>&1
  rc=\$?
  echo "\$(date '+%F %T') it stopped (exit \$rc)" >> "\$LOG"
  [ \$rc -eq 0 ] && exit 0                 # quit on purpose: stays off until the next start
  sleep 3
done
EOF
do_ chmod +x "$LAUNCHER"

if [ $mac -eq 1 ]; then
  say "macOS: $PLIST"
  write "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>fun.pytv.autostart</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$LAUNCHER</string></array>
  <key>RunAtLoad</key><true/>
</dict></plist>
EOF
  do_ launchctl unload "$PLIST" 2>/dev/null
  do_ launchctl load "$PLIST"
else
  say "the desktop's autostart: $DESKTOP"
  write "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=PyTV
Comment=The PyTV local player (setup_autostart.sh)
Exec="$LAUNCHER"
Terminal=false
X-GNOME-Autostart-enabled=true
EOF
fi

if [ $login -eq 1 ]; then
  if command -v raspi-config >/dev/null; then
    say "the desktop logs in by itself at boot (raspi-config; sudo asks its password)"
    do_ sudo raspi-config nonint do_boot_behaviour B4
  elif [ $mac -eq 1 ]; then
    say "⚠ macOS: turn on automatic login yourself – System Settings → Users & Groups"
  else
    say "⚠ not a Raspberry Pi: turn on automatic login in your desktop's settings"
    say "  (GDM: /etc/gdm3/custom.conf AutomaticLogin; LightDM: autologin-user) – not changed here"
  fi
fi
do_ rm -f "$HOME/.pytv-autostart-off"
say "✓ the local player starts with the desktop${quality:+ (quality $quality)}; log: $DIR/pytv-local.log"
say "  now: bash $LAUNCHER &   off for now: touch ~/.pytv-autostart-off   undo: bash setup_autostart.sh --remove"
