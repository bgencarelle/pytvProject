# Technical details

How PyTV works inside, its settings, and how to test it.

## Architecture

* **Universal timeline** — anchored to `REFERENCE_START_TIME`, the “birth” of the system.  
* **Scheduler (`channel_manager.py`)** — pure function  
  `f(current_wall_time, REFERENCE_START_TIME) → (file_path, file_offset)`
* **Enforcer (`app.py`)** — main loop that compares the *correct* state to the current player state each frame.  
* **“Dumb” player (`video_player.py`)** — obeys whatever the Enforcer tells it; its PTS clock is irrelevant.  
* **Synchronized UI (`overlays.py`)** — queries the Scheduler so overlays always show the mathematically correct time.
* **Display (`display.py`)** — a GLFW window drawn with ModernGL, the same stack as videoInterleaving (no pygame).

## Features

* **Deterministic sync** – playback is fully derived from the wall clock.  
* **All channels in one file** – `movies/channels.json`: every channel, what
  it plays in which order, the cards between, and each video's length.  The
  setup page makes it; both players follow it.
* **Lengths measured once** – at a Save, on the machine whose setup page
  makes the channels, and only for videos that are new or changed.  Other
  machines take them as they are.  `playlist_builder.py --fresh` measures
  every video again.
* **Cards between videos** – templates made in the setup page (length,
  fades, sound, words such as who is next), picked per channel: between
  videos, at the end of a sub-folder, when the person or question changes.
* **Browser player** – the same channels, in sync, in any browser (`web_player.py`).  
* **Channel setup page** – `configure.py`: pick videos per channel (one file can
  be in many channels), hidden link-only channels, cards between videos, captions,
  channel names and badges, the screen shape, the channel-change look, fonts –
  on demand or always on next to the player.  
* **Captions** – `.srt` files shown in both players, font chosen per channel.  
* **Guide channels** – a programme guide (coming up) and a 24-hour overview, the same in both players (`guide_model.js` / `guide_model.py`, checked against each other).  
* **Web-based remote control** – `main.py` runs a `web_remote` server.  
* **Remotes** – TV remotes, HDMI-CEC and IR receivers (`utilities/remote_bridge.py`), channel numbers, swipe on phones.  
* **Extensible events** – central `EventManager.post()` API for new inputs.

## What the installer does

One command installs PyTV and everything it needs:

```bash
bash bootstrap.sh
```

You don't have to install any packages yourself.  On a Mac, only
[Homebrew](https://brew.sh/) must be there first.  The script:

- installs the system's packages: video and sound (GStreamer), ffmpeg, rsync and
  chrony, which keeps the clock right;
- sets up Python for PyTV, in a folder of its own (`.venv`);
- makes an empty `movies` folder, if there is none yet.

It works on Debian, Ubuntu, Raspberry Pi OS and macOS.  If you use conda or
another Python environment, you can leave it on.  PyTV uses its own.

**To update PyTV,** run the same command again.  It gets the newest version,
updates the packages, and restarts PyTV if it is running.  Your channels, videos
and settings stay as they are.  If you changed PyTV's own files, it may stop
before changing anything.  It then tells you what to do.

- If it says that `setup_server.sh` changed, run the command it shows.
- `--no-pull` installs without getting a newer version.
- The package lists are in `utilities/packages.sh` and `requirements.txt`.

## Settings

`config.py` holds the settings.  The schedule's "birth" is a fixed moment –
`_REF_WALL` (1978-11-17 07:11) read in `REFERENCE_TZ` (America/New_York);
every machine that should play together needs the same values, so change
them on all of them or none.  Other useful settings: `MOVIES_PATH` (env
`PYTV_MOVIES_PATH`), `FULLSCREEN`, `START_CHANNEL`, `CAPTIONS_DEFAULT`.

## Display

`display.py` opens a GLFW window and draws with ModernGL, as
videoInterleaving does.  GStreamer hands over each frame at its native size
in the decoder's own I420 layout; the GPU converts it to RGB, scales it and
letter-boxes it (honouring non-square pixels, e.g. 4:3 SD) inside the
site's screen shape (`Display.set_shape`, black around it).  Overlay and
pause-card text is drawn with Pillow into small cached textures.

* Context: desktop OpenGL 3.3 core (macOS, PCs), else OpenGL ES 3.x over
  EGL (Raspberry Pi 4/5 and other Mesa boards).
* Older graphics, such as a Raspberry Pi 3: where neither of those opens, PyTV
  takes OpenGL ES 2.0 or OpenGL 2.1 (`legacy_gl.py`).  The picture is the same.
  The static then comes from `static_video.mp4`, made beforehand, instead of being
  drawn live.  Checked on a PC (`utilities/test_old_gl.py`), **not yet on a real
  Pi 3**.  To try it on a newer machine: `PYTV_OLD_GL=es bash runPytv.sh`.
* Needs a desktop session (X11 or Wayland) – e.g. Raspberry Pi OS desktop,
  or a labwc kiosk like videoInterleaving's.  Booting to the text console
  without any display server is not supported.
* Fullscreen uses the monitor's current mode; the resolution is never
  changed.  `VSYNC` (config) waits for the display refresh.
* `VIDEO_FORMAT = "RGBA"` makes GStreamer convert colours on the CPU
  instead, if a driver ever mis-renders I420.

## Audio sync

What makes several TVs work together is that their **sound** lines up – a
few ms apart already sounds phasey, ~20 ms is an echo.  Both players are
built for that and measured with real audio (`utilities/audio_sync_test.py`).
**Installations use local players** (`main.py`), at whatever
`LOCAL_QUALITY` each box manages – the measurements, their limits and what
to try for tighter sync are in [docs/SYNC.md](SYNC.md).

* **Local player:** GStreamer runs on the wall clock, and the audio sink
  re-aligns whenever it is more than `AUDIO_SYNC_TOLERANCE_MS` (2 ms) off
  (GStreamer's default lets each machine sit anywhere within ±40 ms).
* **Browser player:** *cue & fire* – pause on the right frame, then call
  `play()` at the exact moment the schedule reaches it, minus a learned
  start-up delay; then trim `playbackRate` (pitch not preserved, so it's a
  tiny resample, not a warbly time-stretch).  Channel changes and clip
  starts are cued in advance (during the static / pause card).
  * Playing comes first and it drifts into step.
    A clip that isn't ready in time doesn't start late: the static or the
    *tuning* sign stays a little longer, and it starts at the moment due by
    then.  If it falls behind while playing, the rate is trimmed by 3 % at most while
    more than 0.1 s off (a second made up in about half a minute; the
    sound is half a semitone higher meanwhile), 0.5 % when near, in small
    fixed steps and at most every 2 s (each change can make a phone's
    sound or picture skip); it seeks again only when a second or more
    off.  Behind with a card coming next, it doesn't seek at all (up to
    the card's length less a second, 10 s at most): nothing is skipped,
    the clip plays out into the card's time and the card is that much
    shorter, so the next clip still starts on time.  The start-up delay
    it learns can be large too (up to 1 s: far from the server, `play()`
    can take half a second to get going), so later starts aren't late
    again.  Viewers on phones and slow machines get a picture that
    doesn't stop.
* **Installations run local players** (`runPytv.sh`), not browsers: a
  browser hides its audio output latency (Chromium on Linux: ~19 ms), so it
  is that much late against a local player.

### Measuring it

```bash
sudo apt install pulseaudio pulseaudio-utils gstreamer1.0-pulseaudio
pip install playwright && playwright install chromium     # for "browser"
python3 utilities/make_test_media.py --audio-sync          # → test_audio/
python3 utilities/audio_sync_test.py local local
python3 utilities/audio_sync_test.py local browser
python3 utilities/audio_sync_test.py browser browser --channel 2
```

## Clock sync (chrony)

Every player computes its position from its own clock, so devices agree
exactly as well as their clocks do.  Run **chrony** on every device that
should play together – local players, kiosks and the server.
`bootstrap.sh` installs the stock package (as videoInterleaving's setup
does) and leaves its configuration alone; the distribution starts it.
On macOS, Homebrew installs chrony but does not make it the system's
time service; macOS keeps using its own time sync.

Optional tuning, if stock chrony is not tight enough:

* Sync them all to the **same nearby source**: ideally one machine on the
  LAN serving time to the rest (`allow 192.168.0.0/16` + `local stratum 10`
  on it; `server <that-box> iburst minpoll 0 maxpoll 4` on the others).
  LAN sync is typically tens of µs; devices syncing independently to
  internet pools can differ by a few ms.
* `makestep 1 3` – step only while booting, slew afterwards; a step during
  playback jumps every player on that machine.
* `hwtimestamp *` where the NIC supports it.
* Check with `chronyc tracking` (System time / Root dispersion), or the
  `clock_sync` line in the web remote's diagnostics.  On Raspberry Pi OS,
  installing chrony replaces systemd-timesyncd.

The local player reads the system clock directly.  The browser player, by
default (`?clock=auto`), measures its offset to the server but applies it
only when it is clearly larger than the measurement's uncertainty – so on
a chrony-synced device it uses the system clock (better than an HTTP
estimate) and only unsynced public viewers get corrected.  `?clock=system`
forces the system clock (kiosks), `?clock=server` forces the measured
offset.  Press `i` to see which source is in use and the server's chrony
state.

**The birth time is read in a fixed zone**, `REFERENCE_TZ =
"America/New_York"` in `config.py`, as videoInterleaving does with its
`BIRTH_TZ`.  So a UTC server, a Mac and a Pi all run the same schedule
whatever their own time zone.  Machines that must stay in sync need the
same value; env `PYTV_REFERENCE_TZ` overrides it, and `local` reads it in
the machine's own zone (which shifts every channel whose loop length does
not divide an hour – e.g. an 86 s playlist by 2 s between UTC and UTC−7).

## Testing two real devices

1. Make the test channels **once**, on one machine, and copy the same
   `test_audio/` folder to every device (re-generating on each machine
   with a different ffmpeg can give slightly different clip lengths, and
   then the playlists – and so the schedules – no longer match):

   ```bash
   python3 utilities/make_test_media.py --audio-sync    # → test_audio/
   ```
   chan_01 is two 40 s clips (steady sync), chan_02 three 7 s clips with
   pause cards (a clip start every 10 s).  `--hd` makes them 1080p at
   25 fps (→ `test_audio_hd/`), big enough for 720/480/360 copies – to test
   boxes at different `LOCAL_QUALITY` together (see [docs/SYNC.md](SYNC.md)).  Sound is pink noise; the
   picture shows the running time (ms) and frame number top-left.
2. On every device check `chronyc tracking` – System time well under 1 ms.
3. Play the same channel everywhere:
   `PYTV_MOVIES_PATH=test_audio python3 main.py` on local players,
   `python3 web_player.py --movies test_audio` on a server and
   `http://<server>:8080/player` in browsers (`i` shows the error).
4. Compare:
   * **Photo** both screens together – same frame number = within a frame.
   * **Ear** between the speakers on chan_01 – one centred source is a few
     ms or less; hollow / flanging is ~5–20 ms; an echo is >30 ms.
   * **Number:** device A's audio out into the left input, device B's into
     the right, record a minute to `rec.wav`, then
     `python3 utilities/audio_sync_analyze.py rec.wav`.

## Headless testing and benchmarks

PyTV can run without a display or sound card (servers, VPS, CI):

```bash
PYTV_HEADLESS=1 bash runPytv.sh       # off-screen; control it via the web remote on :8080
```

Headless, frames are decoded and timed but not drawn.  `PYTV_HEADLESS_GL=1`
also draws them with an off-screen OpenGL context (EGL) to test the drawing
code – without a GPU that is software rendering and costs CPU.

`utilities/` has tools to measure performance without your real films
(test videos need ffmpeg, which `bootstrap.sh` installs):

```bash
python3 utilities/make_test_media.py          # → test_movies/ (1080p, 720p, 4:3 SD + static)
python3 utilities/bench.py --cores 1          # one run, restricted to 1 CPU core
bash utilities/bench_compare.sh               # origin/main vs. working tree, as a table
```

`bench.py` reports CPU (the whole process, and `main_cpu_pct`: the main
loop alone), frame rate, GPU uploads, main-thread draw time, channel-switch
blocking time, sync drift, the error of each displayed frame against the
schedule, and memory.  Measurements on low-end settings (480/360 copies)
are in [docs/SYNC.md](SYNC.md).  `python3 utilities/test_schedule_conformance.py`
checks the browser and Python schedulers agree, and
`python3 utilities/test_guide_conformance.py movies` the two guides (both
need `node`).
`--gl` adds off-screen OpenGL drawing (see above: on a machine without a GPU
its CPU cost is software rendering, which a real GPU does for free).
`--cores N` restricts it to N cores to approximate weaker hardware; an ARM
VPS (e.g. 2 vCPU) is the closest stand-in for a Raspberry Pi.

## Extending PyTV

For remotes, `/action` and `utilities/remote_bridge.py` (see [Remotes](REMOTES.md#remotes)) are
usually enough.  Inside the local player, add new inputs (e.g. GPIO) by
posting actions to the central EventManager:

```python
from events import EventManager

def on_ir_code_received(code):
    if code == "KEY_CHANNELUP":
        action = {"type": "switch_channel", "to": "next"}
        EventManager.post(action)
```

## Tests

This runs the standard tests: the schedule, the channels, backups, installing,
updating, hidden channels and privacy.  They don't touch your `movies` folder.
They need Node.js, ffmpeg and a few minutes:

```bash
.venv/bin/python utilities/run_tests.py
```

The other tests in `utilities` each belong to one part, such as
`test_old_gl.py` for old graphics.  Run one when you change that part.
