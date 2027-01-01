#!/usr/bin/env bash
#
# kiosk.sh – play your server's channels on this computer: a Mac, a Raspberry
# Pi, or Debian / Ubuntu with a desktop.
#
#   git clone https://github.com/bgencarelle/pytvProject.git
#   cd pytvProject
#   bash kiosk.sh          # (--from tv.example.org --port 22: two questions less)
#
# The first time it installs PyTV, asks which server, gets the channels and the
# videos, and offers to start by itself from then on.  After that the same line
# gets what is new and plays.  It is sync.sh, for a computer that plays.
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
exec bash sync.sh --kiosk "$@"
