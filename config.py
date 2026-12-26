# config.py
"""
Configuration settings for the TV emulator.
"""
import datetime
import json
import os
# The main loop's rate: twice the videos' (as videoInterleaving's FPS 60 for
# IPS 30).  GStreamer releases each frame when due; the loop draws it at its
# next pass, so a frame waits up to one pass – at 30 a pass every 33 ms beat
# against 40 ms frames (picture ~25 ms behind the sound, measured), at 50
# ~10 ms.  utilities/bench.py --fps N measures it (frame_err).
FPS   = 50
VIDEO_FPS = 25               # the videos' rate (PAL): the timecode's frames

SINGLE_VID_PAUSE = True
RUN_PLAYLIST_BUILDER = True

# ── This machine ────────────────────────────────────────────────────────────

# What machine_check.sh found best for this machine (its own file, in no
# clone, export or update); an environment variable wins over it.
MACHINE_FILE = os.environ.get("PYTV_MACHINE_FILE") or os.path.expanduser("~/.config/pytv/machine.json")


def _machine_settings(fp: str) -> dict:
    """The file's settings, those that make sense; none there: {}."""
    try:
        with open(fp, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    ok = {"quality": lambda v: v == "source" or (isinstance(v, str) and v.isdigit()),
          "decoder": lambda v: v in ("auto", "cpu"),
          "audio_slave": lambda v: v in ("skew", "none", "resample"),
          "audio_tolerance_ms": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 0.1 <= v <= 100}
    return {k: v for k, v in d.items() if k in ok and ok[k](v)} if isinstance(d, dict) else {}


_MACHINE = _machine_settings(MACHINE_FILE)


def _machine(key: str, default, env: str):
    return os.environ.get(env) or _MACHINE.get(key, default)

# ── Basic Application Settings ──────────────────────────────────────────────

SHOW_OVERLAYS = False

# Path to directory containing video channel files
# (env PYTV_MOVIES_PATH overrides, e.g. to point at generated test media)
# in PyTV's own folder, wherever that is and wherever it is started from
MOVIES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.environ.get("PYTV_MOVIES_PATH", "movies"))

# Headless mode for servers/VPS: no window, no sound card needed.
# Video is rendered off-screen at WINDOWED_SIZE, audio goes to a fakesink
# (still clock-synced).  Env PYTV_HEADLESS=1 turns it on.
HEADLESS = os.environ.get("PYTV_HEADLESS", "") not in ("", "0")

# Largest audio timing error (ms) the local player tolerates before
# re-aligning its sound to the wall clock.  GStreamer's default is 40 ms,
# which lets two TVs sit an audible echo apart.
AUDIO_SYNC_TOLERANCE_MS = float(_machine("audio_tolerance_ms", 2.0, "PYTV_AUDIO_TOLERANCE_MS"))
# How the audio sink follows the clock when the sound device drifts from it
# (every device does, tens of ppm): "skew" – a jump of a few samples when
# off by more than AUDIO_SYNC_TOLERANCE_MS (at 50 ppm one ~2 ms jump every
# ~40 s); "none" – not at all (the sound drifts by the device's ppm until
# the next clip); "resample" did nothing here (pulsesink: measured).
# It is switched on AUDIO_SETTLE_S after each start: a sink that follows
# the clock from the moment it starts playing skips the sound ~80 times in
# its first 3 s (1-5 ms each – an audible stutter at every clip/channel
# change); switched on just after the start: none (measured, 4 runs each).
# env PYTV_AUDIO_SLAVE overrides; utilities/audio_drift_sim.py measures it.
AUDIO_SLAVE_METHOD = str(_machine("audio_slave", "skew", "PYTV_AUDIO_SLAVE"))
AUDIO_SETTLE_S = 1.0

# GStreamer audio output element ("autoaudiosink", "alsasink", "pulsesink"…)
AUDIO_SINK = "fakesink" if HEADLESS else "autoaudiosink"

# Headless: also draw every frame with an off-screen OpenGL context (EGL).
# Off by default – on a server that is software rendering on the CPU, and
# nobody sees it.  Turn on to test the drawing code (PYTV_HEADLESS_GL=1).
HEADLESS_GL = os.environ.get("PYTV_HEADLESS_GL", "") not in ("", "0")

# Reference start time ("birth") for synchronized playback.
# The wall-clock time below is read in REFERENCE_TZ.  Like videoInterleaving
# (BIRTH_TZ in constantStorage/bio_constants.py) it is a fixed zone, so every
# machine – a UTC server, a Mac, a Pi – runs the same schedule whatever its
# own time zone.  Env PYTV_REFERENCE_TZ overrides; "local" reads it in this
# machine's own zone (the very first behaviour, which only stays in sync
# between machines set to the same zone).
REFERENCE_TZ = os.environ.get("PYTV_REFERENCE_TZ") or "America/New_York"
_REF_WALL = datetime.datetime(1978, 11, 17, 7, 11, 0)
if REFERENCE_TZ.lower() != "local":
    from zoneinfo import ZoneInfo
    _REF_WALL = _REF_WALL.replace(tzinfo=ZoneInfo(REFERENCE_TZ))
REFERENCE_START_TIME = _REF_WALL.timestamp()

# Starting channel: None means the lowest channel
START_CHANNEL = 0x00

# The picture this player plays: "source" (the originals), or the height
# of a copy utilities/web_copies.py made (movies/.web: "720", "480", "360",
# "180") – a Raspberry Pi set to "480" plays the 480p copies, lighter to
# decode.  A video without that copy plays the next smaller one, else the
# lightest it has, else its original.  The copies keep every video's
# timing, so the schedule (and the timeline id) are the same.  Per machine,
# so here and not in movies/pytv.json; env PYTV_LOCAL_QUALITY overrides it.
LOCAL_QUALITY = str(_machine("quality", "source", "PYTV_LOCAL_QUALITY"))

# Who decodes the videos: "auto" – the graphics chip where GStreamer finds
# one that can; "cpu" – never the chip (some old ones damage the picture;
# machine_check.sh finds out).  env PYTV_VIDEO_DECODER overrides.
VIDEO_DECODER = str(_machine("decoder", "auto", "PYTV_VIDEO_DECODER"))

# The guide channels (setup page → Guide, Today) list every numbered channel.
# The browser adds the hidden ones its viewer has opened; this player has no
# such memory: name hidden channels here to list them too, e.g. ["EMC"].
GUIDE_HIDDEN: list[str] = []

# Display settings
FULLSCREEN = True
DIAG_REFRESH_INTERVAL = 1.0   # once per second by default
WINDOWED_SIZE = (800, 600)

# ── Performance (low-end hardware) ─────────────────────────────────────────

# Frames go to the GPU at native size; it converts, scales and letter-boxes.
# "I420" is what decoders output (no CPU colour conversion); "RGBA" makes
# GStreamer convert on the CPU instead.
VIDEO_FORMAT = "I420"

# Wait for the display's refresh when showing a frame (no tearing)
VSYNC = True

# Threads for GStreamer colour conversion when it is needed (0 = one per core)
GST_THREADS = 0

# Deinterlace interlaced sources (costly on CPU; off by default)
GST_DEINTERLACE = False

# How often the web remote page polls for overlay/diagnostics (ms)
WEB_POLL_MS = 1000

# Web remote /action commands also control browser players (/player)
# connected to this instance – for kiosk setups.  Keep False on public sites.
WEB_REMOTE_BROADCAST = False

# A key that lets /action?cmd=…&to=<screen>&key=<key> steer one named screen
# (a browser opened with ?remote=<screen>) on a public site, and no other –
# for a Raspberry Pi or TV with a remote watching the public site.  "" = off.
# The setup page (Look & fonts → Remote control) makes one and wins over this.
WEB_REMOTE_KEY = ""

# Screen shape in the browser player: "4:3", "16:9", any "W:H", or "auto"
# (the whole window).  SCREEN_FIT: "contain" shows the whole picture (black
# bars where it doesn't fit), "cover" fills the shape and cuts the edges.
# The setup page (Look & fonts) changes both for the site.
SCREEN_ASPECT = "4:3"
SCREEN_FIT    = "contain"

# Transition effect type: "static" or "fade"
TRANSITION_TYPE = "static"

# ── Overlay durations ──────────────────────────────────────────────────────

OVERLAY_DURATION      = 4.0   # seconds to show overlay after channel change
# Captions (.srt) shown when a player starts; viewers switch them with "c".
# movies/pytv.json {"captions_default": …} (set in configure.py) wins.
CAPTIONS_DEFAULT      = True
# Cards between videos for channels that don't choose their own (their
# channel.json "cards", set on the setup page, wins; so does movies/pytv.json
# "pause_cards" from older versions).  Off: videos play back to back.
PAUSE_CARDS           = False

# ── Static‐transition defaults (blocky CRT snow + filtered hiss) ───────────

# The change-over drawn live (static_gl.py: snow on the GPU; static_sound.py:
# hiss and hum), as the browser does – instant, new noise every time, the
# channel's own look.  Off (PYTV_GPU_STATIC=0), or where the shaders don't
# compile: static_video.mp4 is played instead.
# The website whose message on all screens (setup page; notice.py) this local
# player shows too, asked every 30 s: "https://tv.example.com".
# Empty: only messages written on this machine's own setup page.
NOTICE_URL = os.environ.get("PYTV_NOTICE_URL", "")

GPU_STATIC = os.environ.get("PYTV_GPU_STATIC", "1") not in ("0", "")
# A change tuned in as a receiver does it (tuning_model.py): the station left
# fades into the snow and hiss, the next one comes through it, its sound a
# little before its picture, colour last – each change its own.  Needs the
# drawn static; PYTV_TUNE=0: the snow alone, the channel cut in at its end.
TUNE_IN = os.environ.get("PYTV_TUNE", "1") not in ("0", "")

STATIC_BURST_SEC           = .75
STATIC_BLOCK_SIZE         = 1
STATIC_CUTOFF_HZ          = 1600.0
STATIC_SCANLINE_INTENSITY = 0.95
STATIC_TEAR_BAND_PCT      = 0.10
STATIC_TEAR_MAX_SHIFT     = 50
STATIC_FLICKER_RANGE      = (0.99, 1.1)

# Extra CRT-look knobs (optional)
STATIC_BLUR_TAPS          = 2     # vertical blur kernel (odd, 3–9 recommended)
STATIC_PER_LINE_JITTER     = 9     # ±pixels to roll each scan-line every frame
STATIC_VIGNETTE_STRENGTH  = 0.01  # 0 = none, 1 = strong dark corners
STATIC_PERSISTENCE        = 0.1   # 0 = no ghosting, 0.3 = mild phosphor trail
STATIC_BRIGHTNESS_GAIN    = 1.9   # Overall brightness gain (1.0 = no change, >1 = brighter)

# How much to fade in/out the static audio (in seconds)
STATIC_AUDIO_CROSSFADE    = 0.5

# ── Static‐movie generator defaults ────────────────────────────────────────

STATIC_GEN_DURATION       = 120.0      # Length of the generated loop, in seconds (each change starts at a random point)
STATIC_GEN_FPS            = 30         # Frame rate for the generated loop (will be capped at 30)
STATIC_GEN_AUDIO_BITRATE  = "320k"     # Audio bitrate (fixed high‐quality)
STATIC_GEN_OUTPUT_FOLDER  = MOVIES_PATH   # uses your MOVIES_PATH from above
