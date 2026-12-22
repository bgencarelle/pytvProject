#!/bin/bash
#
# PyTV Bootstrap Script
#
# This script will set up or update the PyTV environment from
# within the project directory.
#
# 1. Updates the Git repository via pull.
# 2. Installs all system dependencies for macOS (via Homebrew) or Linux (via APT),
#    including chrony for clock sync between devices and ffmpeg for test videos.
# 3. Creates the 57 channel directories (movies/chan_01 to movies/chan_57).
# 4. Creates a Python virtual environment (.venv) and installs Python packages.
#

# Exit immediately if any command fails
set -e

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

# Pull the latest changes (skipped on a local branch with no upstream,
# e.g. one with patches applied by `git am`)
if git rev-parse --abbrev-ref --symbolic-full-name @{u} &> /dev/null; then
    git pull
else
    echo "Current branch has no upstream; skipping git pull."
fi

echo "Successfully updated project."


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
     brew update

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
     sudo apt-get update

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


# --- 3. Create Channel Directories (01-57) ---

echo "Creating 57 channel directories (movies/chan_01 to movies/chan_57)..."
mkdir -p movies

for i in $(seq 1 57); do
    # Format the number with a leading zero (e.g., 01, 08, 57)
    CHAN_DIR=$(printf "chan_%02d" $i)

    # Create the directory
    mkdir -p "movies/$CHAN_DIR"

    # Add a .gitkeep file so the empty directory can be tracked by Git
    touch "movies/$CHAN_DIR/.gitkeep"
done

echo "Channel directories created."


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
if [ -d "$VENV_DIR" ] && ! "$VENV_DIR/bin/python" -c "$GI_CHECK" &> /dev/null; then
    echo "Existing '$VENV_DIR' cannot load GStreamer (gi) - it was probably made"
    echo "with a different Python (conda?). Recreating it from $SYS_PYTHON..."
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

echo ""
echo "-------------------------------------"
echo " Bootstrap Complete!"
echo "-------------------------------------"
echo ""
echo "To run the application:"
echo "1. Add your video files to the 'movies/chan_NN' folders."
echo "2. Run:   bash runPytv.sh"
echo ""

