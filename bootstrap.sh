#!/bin/bash
#
# PyTV Bootstrap Script – sets PyTV up, and keeps an installation up to date:
# run it again whenever (bash bootstrap.sh, from anywhere).
#
# 1. Updates the code: git fetch, then a fast-forward to the branch's
#    upstream.  Local changes in the way, or local commits that diverge:
#    stops and says what to do (nothing changed).  No network: says so and
#    sets up the code that is here.  When bootstrap.sh itself was updated,
#    the new one carries on.
# 2. Installs or updates the system dependencies – macOS (Homebrew) or
#    Linux (APT): GStreamer, OpenGL, chrony (the clock in sync across
#    devices), ffmpeg.
# 3. A fresh install: movies/ with the 57 channel folders (chan_01 … chan_57);
#    an existing one's movies are left as they are.
# 4. The Python environment (.venv, from the system's Python, which has
#    GStreamer's bindings; rebuilt if it can't load them) and its packages.
# 5. After an update, what runs the old code is brought onto the new: the
#    pytv-web / pytv-setup services restarted (sudo), a running local player
#    told (it restarts itself in place), the autostart launcher rewritten if
#    setup_autostart.sh changed; setup_server.sh changed: says to re-run it.
#    Then what changed, old commit → new.
#
#   bash bootstrap.sh              # set up, or update
#   bash bootstrap.sh --no-pull    # this code as it is (the clone: both machines the same commit)

# Exit immediately if any command fails
set -e

cd "$(dirname "${BASH_SOURCE[0]}")"            # the repository, wherever it is run from

NO_PULL=false
OLD_HEAD=""                                     # (set when the updated bootstrap.sh carries on)
while [ $# -gt 0 ]; do
    case "$1" in
        --no-pull) NO_PULL=true ;;
        --updated-from) OLD_HEAD="$2"; shift ;;
        -h|--help) sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $1 (--help)"; exit 2 ;;
    esac
    shift
done
FRESH=false; [ -d .venv ] || FRESH=true
UPDATE_NOTE=""

# An active conda environment or another venv: left out for this run, so
# the .venv is built from the system's Python (it has GStreamer's bindings)
[ -f utilities/leave_envs.sh ] && . utilities/leave_envs.sh

# --- 1. Get Project Files from Git ---

echo "Updating project files from Git..."

# Check if git is installed
if ! command -v git &> /dev/null; then
    echo "ERROR: Git is not installed. Please install Git to continue."
    exit 1
fi

# Check if this is a git repository
if [ ! -d ".git" ]; then
    echo "ERROR: This does not appear to be a Git repository."
    echo "Please run this script from the root of the pytvProject directory."
    exit 1
fi

if [ -n "$OLD_HEAD" ]; then
    echo "(bootstrap.sh was updated – the new one carries on)"
elif [ "$NO_PULL" = true ]; then
    OLD_HEAD="$(git rev-parse HEAD)"
    UPDATE_NOTE="--no-pull: the code as it is ($(git rev-parse --short HEAD))"
    echo "$UPDATE_NOTE"
elif ! git rev-parse --abbrev-ref --symbolic-full-name @{u} &> /dev/null; then
    OLD_HEAD="$(git rev-parse HEAD)"
    UPDATE_NOTE="no upstream for this branch: the code as it is ($(git rev-parse --short HEAD))"
    echo "Current branch has no upstream; skipping the update."
else
    OLD_HEAD="$(git rev-parse HEAD)"
    UP="$(git rev-parse --abbrev-ref --symbolic-full-name @{u})"
    if ! git fetch --quiet; then
        UPDATE_NOTE="not updated: git fetch failed (no network?) – the code as it is ($(git rev-parse --short HEAD))"
        echo "WARNING: $UPDATE_NOTE"
    elif git merge-base --is-ancestor HEAD "$UP"; then
        if [ "$(git rev-parse HEAD)" != "$(git rev-parse "$UP")" ]; then
            if ! git merge --ff-only --quiet "$UP"; then
                echo ""
                echo "ERROR: the update can't be put in: local changes are in its way:"
                git status --short --untracked-files=no | sed 's/^/    /'
                echo "  Keep them:  git stash && bash bootstrap.sh && git stash pop"
                echo "  Drop them:  git checkout -- . && bash bootstrap.sh"
                echo "Nothing changed."
                exit 1
            fi
        fi
    elif git merge-base --is-ancestor "$UP" HEAD; then
        UPDATE_NOTE="local commits not in $UP yet: nothing to update"
        echo "$UPDATE_NOTE"
    else
        echo ""
        echo "ERROR: this copy and $UP have gone different ways (local commits):"
        git log --oneline "$UP..HEAD" | sed 's/^/    here: /' | head -5
        echo "  To take the update:  git pull --rebase && bash bootstrap.sh"
        echo "  (or throw the local commits away:  git reset --hard $UP)"
        echo "Nothing changed."
        exit 1
    fi
    # bootstrap.sh itself updated: the new one does the rest (bash reads a
    # script as it goes – the old one must not carry on in the new file)
    if ! git diff --quiet "$OLD_HEAD" HEAD -- bootstrap.sh; then
        exec bash bootstrap.sh --updated-from "$OLD_HEAD"
    fi
fi
NEW_HEAD="$(git rev-parse HEAD)"
if [ "$OLD_HEAD" != "$NEW_HEAD" ]; then
    echo "Updated: $(git rev-parse --short "$OLD_HEAD") → $(git rev-parse --short "$NEW_HEAD")" \
         "($(git rev-list --count "$OLD_HEAD..$NEW_HEAD") commit(s))"
else
    echo "The code is up to date ($(git rev-parse --short HEAD))."
fi


# --- 2. Install System Dependencies ---

echo "Detecting OS and installing system dependencies..."

# Check for python3
if ! command -v python3 &> /dev/null; then
    echo "ERROR: python3 is not installed. Please install Python 3 to continue."
    exit 1
fi

case "$(uname -s)" in
   Darwin)
     echo "Detected macOS."
     if ! command -v brew &> /dev/null; then
        echo "ERROR: Homebrew (brew) is not installed."
        echo "Please install Homebrew first: https://brew.sh/"
        exit 1
     fi

     echo "Updating Homebrew..."
     brew update || echo "WARNING: brew update failed (no network?) – installing from what it has"

     echo "Installing GStreamer dependencies..."
     brew install gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-libav pygobject3

     echo "Installing chrony (keeps the clock in sync across devices)..."
     brew install chrony

     echo "Installing ffmpeg (makes test videos: utilities/make_test_media.py)..."
     brew install ffmpeg

     # pygobject3 (the 'gi' module) is built for Homebrew's own Python, so
     # the venv must use it, not conda's or python.org's python3.
     SYS_PYTHON="$(brew --prefix)/bin/python3"
     ;;

   Linux)
     echo "Detected Linux."
     if ! command -v apt-get &> /dev/null; then
        echo "ERROR: 'apt-get' not found. This script supports Debian-based Linux (e.g., Ubuntu, Raspberry Pi OS)."
        echo "Please install the dependencies manually."
        exit 1
     fi

     echo "Updating APT package list..."
     sudo apt-get update || echo "WARNING: apt-get update failed (no network?) – installing from what it has"

     echo "Installing GStreamer dependencies..."
     sudo apt-get install -y python3-gi python3-gi-cairo gir1.2-gst-plugins-base-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav

     echo "Installing display (OpenGL) libraries, a monospace font and Century Schoolbook (C059)..."
     sudo apt-get install -y libgl1 libegl1 libgles2 fonts-dejavu-core fonts-urw-base35

     echo "Installing Python venv and pip..."
     sudo apt-get install -y python3-venv python3-pip

     echo "Installing chrony (keeps the clock in sync across devices)..."
     sudo apt-get install -y chrony

     echo "Installing ffmpeg (makes test videos: utilities/make_test_media.py)..."
     sudo apt-get install -y ffmpeg

     # python3-gi (the 'gi' module) is installed for the system Python, so
     # the venv must use it, not conda's or another python3 on PATH.
     SYS_PYTHON="/usr/bin/python3"
     ;;

   *)
     echo "ERROR: Unsupported operating system: $(uname -s)."
     echo "Please install the GStreamer and OpenGL dependencies manually."
     exit 1
     ;;
esac

echo "System dependencies installed."


# --- 3. Channel Directories (01-57): a fresh install only ---

if [ -d movies ]; then
    echo "movies/ is there: its channels are left as they are."
else
    echo "Creating 57 channel directories (movies/chan_01 to movies/chan_57)..."
    mkdir -p movies
    for i in $(seq 1 57); do
        CHAN_DIR=$(printf "chan_%02d" $i)      # chan_01 … chan_57
        mkdir -p "movies/$CHAN_DIR"
        touch "movies/$CHAN_DIR/.gitkeep"      # so the empty folder can be kept by Git
    done
    echo "Channel directories created."
fi


# --- 4. Create Python Environment & Install Packages ---

VENV_DIR=".venv"

GI_CHECK="import gi; gi.require_version('Gst', '1.0'); gi.require_version('GstVideo', '1.0'); from gi.repository import Gst, GstVideo"

if ! "$SYS_PYTHON" -c "$GI_CHECK" &> /dev/null; then
    echo "ERROR: $SYS_PYTHON cannot load GStreamer's Python bindings (gi)."
    echo "The packages above should have provided them; check the install output."
    exit 1
fi

# A venv made from another Python (e.g. with conda active) cannot see gi:
# rebuild it from $SYS_PYTHON.
VENV_REBUILT=false
if [ -d "$VENV_DIR" ] && ! "$VENV_DIR/bin/python" -c "$GI_CHECK" &> /dev/null; then
    VENV_REBUILT=true
    echo "Existing '$VENV_DIR' cannot load GStreamer (gi) - it was made with a"
    echo "different Python (conda?), or that Python was updated. Recreating it from $SYS_PYTHON..."
    rm -rf "$VENV_DIR"
fi

if [ ! -d "$VENV_DIR" ]; then
    echo "Creating Python virtual environment at '$VENV_DIR'..."

    # --- CRITICAL FIX ---
    # Add --system-site-packages to link to the system-level
    # GStreamer ('gi') libraries installed in step 2.
    "$SYS_PYTHON" -m venv --system-site-packages "$VENV_DIR"
    # --------------------

else
    echo "Virtual environment '$VENV_DIR' already exists."
fi

echo "Activating virtual environment..."
source "$VENV_DIR/bin/activate"

echo "Installing/updating Python dependencies from requirements.txt..."
pip install -r requirements.txt

# Deactivate venv, runPytv.sh will activate it
deactivate

# GStreamer scans every installed plugin the first time it starts (or after
# plugins change) and caches the result in ~/.cache/gstreamer-1.0.  Do that
# now, so the first launch of PyTV starts quickly.  The scan prints warnings
# about unrelated plugins; they are hidden here and do not matter.
echo "Building GStreamer's plugin cache (can take a minute the first time)..."
"$SYS_PYTHON" -c "import gi; gi.require_version('Gst', '1.0'); from gi.repository import Gst; Gst.init(None)" \
    > /dev/null 2>&1 || echo "Warning: GStreamer plugin scan failed; PyTV will retry on first launch."

echo "Making runPytv.sh executable..."
if [ -f "runPytv.sh" ]; then
    chmod +x runPytv.sh
else
    echo "Warning: runPytv.sh not found. Skipping chmod."
fi


# --- 5. After an update: what runs the old code, onto the new ---

CHANGED=false
[ "$OLD_HEAD" != "$NEW_HEAD" ] || [ "$VENV_REBUILT" = true ] && CHANGED=true
DONE=()
changed_since() { [ "$OLD_HEAD" != "$NEW_HEAD" ] && ! git diff --quiet "$OLD_HEAD" "$NEW_HEAD" -- "$@"; }
if [ "$CHANGED" = true ] && [ "$FRESH" = false ]; then
    # the web player's services (setup_server.sh) running from this copy: restarted
    if command -v systemctl &> /dev/null; then
        for svc in pytv-web pytv-setup; do
            if systemctl is-active --quiet "$svc" 2>/dev/null &&
               [ "$(systemctl show -p WorkingDirectory --value "$svc" 2>/dev/null)" = "$PWD" ]; then
                if sudo systemctl restart "$svc"; then DONE+=("$svc restarted")
                else echo "WARNING: couldn't restart $svc – sudo systemctl restart $svc"; fi
            fi
        done
    fi
    # a running local player (and anything else on that folder): a Save's
    # stamp – it notices its code changed and restarts itself in place
    MOVIES_ABS="$("$VENV_DIR/bin/python" -c 'import config, os; print(os.path.abspath(config.MOVIES_PATH))' 2>/dev/null || true)"
    if [ -n "$MOVIES_ABS" ] && [ -d "$MOVIES_ABS" ]; then
        touch "$MOVIES_ABS/.pytv-changed" && DONE+=("a running local player told (it restarts itself on the new code)")
    fi
    # autostart (setup_autostart.sh) for this copy: rewritten if that script changed
    LAUNCHER="$HOME/.local/bin/pytv-autostart"
    if [ -f "$LAUNCHER" ] && [ "$(sed -n 's/^# repo: //p' "$LAUNCHER")" = "$PWD" ] && changed_since setup_autostart.sh; then
        Q="$(sed -n 's/^export PYTV_LOCAL_QUALITY=//p' "$LAUNCHER" | tr -d "'\"")"
        if bash setup_autostart.sh ${Q:+--quality "$Q"} > /dev/null; then DONE+=("autostart rewritten${Q:+ (quality $Q)}")
        else echo "WARNING: couldn't rewrite autostart – bash setup_autostart.sh${Q:+ --quality $Q}"; fi
    fi
    # the web server's setup changed: it needs sudo and this machine's
    # choices (its movies folder; the domains are kept) – said, not run
    if command -v systemctl &> /dev/null && systemctl cat pytv-web &> /dev/null && changed_since setup_server.sh; then
        M="$(systemctl show -p ExecStart --value pytv-web 2>/dev/null | sed -n 's/.*--movies \([^ ;]*\).*/\1/p')"
        DONE+=("setup_server.sh changed – to apply it:  bash setup_server.sh${M:+ --movies $M}")
    fi
fi

echo ""
echo "-------------------------------------"
if [ "$FRESH" = true ]; then
    echo " Bootstrap Complete!"
    echo "-------------------------------------"
    echo ""
    echo "To run the application:"
    echo "1. Add your video files to the 'movies/chan_NN' folders."
    echo "2. Run:   bash runPytv.sh"
else
    echo " PyTV is up to date"
    echo "-------------------------------------"
    if [ "$OLD_HEAD" != "$NEW_HEAD" ]; then
        echo "Updated $(git rev-parse --short "$OLD_HEAD") → $(git rev-parse --short "$NEW_HEAD"):"
        git log --oneline --no-decorate "$OLD_HEAD..$NEW_HEAD" | head -15 | sed 's/^/    /'
        n="$(git rev-list --count "$OLD_HEAD..$NEW_HEAD")"; [ "$n" -gt 15 ] && echo "    … and $((n - 15)) more"
    else
        echo "${UPDATE_NOTE:-The code was up to date ($(git rev-parse --short HEAD))}; dependencies checked."
    fi
    for d in ${DONE[@]+"${DONE[@]}"}; do echo "  · $d"; done
fi
echo ""

