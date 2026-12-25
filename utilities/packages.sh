# packages.sh – every Debian / Ubuntu / Raspberry Pi OS package PyTV uses, in
# this one list (sourced by bootstrap.sh, setup_server.sh, get_updates.sh).
# What only a web server needs (nginx, certbot, fail2ban, ufw) setup_server.sh
# adds itself.  Not here: what only the developer tests use (playwright, pygame,
# sounddevice, pulseaudio-utils).

PYTV_PACKAGES=(
    # the code and its Python
    git python3-venv python3-pip
    # the local player's video and sound; -alsa and -pulseaudio: its way out to
    # the speakers, packages of their own on some versions
    python3-gi python3-gi-cairo gir1.2-gst-plugins-base-1.0
    gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad
    gstreamer1.0-libav gstreamer1.0-alsa gstreamer1.0-pulseaudio
    # the sound's check (machine_check.sh): parec
    pulseaudio-utils
    # its picture, the TV's font and Century Schoolbook (C059)
    libgl1 libegl1 libgles2 fontconfig fonts-dejavu-core fonts-urw-base35
    # the clock, in step everywhere
    chrony
    # lighter copies, test videos
    ffmpeg
    # clones, updates, "every night by itself"
    rsync openssh-client openssl cron
)

# packages_missing – those not installed, one per line (no apt here: none)
packages_missing() {
    command -v dpkg-query >/dev/null 2>&1 || return 0
    local p
    for p in "${PYTV_PACKAGES[@]}"; do
        case "$(dpkg-query -W -f='${Status}' "$p" 2>/dev/null)" in
            *"install ok installed"*) ;; *) echo "$p" ;;
        esac
    done
}

# packages_install NAME… – all at once; should that fail, one by one, so one
# that this version hasn't got doesn't keep the others out.  1: some are not in.
packages_install() {
    local s=sudo p bad=0
    [ "$(id -u)" -eq 0 ] && s=""
    [ $# -gt 0 ] || return 0
    $s apt-get install -y "$@" && return 0
    echo "WARNING: not all at once – one by one:"
    for p in "$@"; do
        $s apt-get install -y "$p" >/dev/null 2>&1 || { echo "WARNING: couldn't install $p"; bad=1; }
    done
    return $bad
}
