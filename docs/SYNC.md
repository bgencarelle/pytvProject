# Sync for installations

How several local PyTV players (`main.py`) – fast and slow machines, each
playing whatever video quality it can manage – stay together **with time as
the only link between them**: no network messages, no master device.  What
has been measured, what has not, how to measure on real hardware, and what
to try if tighter sync ever matters more.

The mechanics are also described in the README (*Audio sync*, *Clock sync
(chrony)*, *Testing two real devices*, *Headless / VPS testing*); this page
collects the measurements and the reasoning behind the settings.

---

## 1. What keeps players together

Every player computes, every frame, where each channel is:

```
position = (now − REFERENCE_START_TIME + channel shift) mod loop length
```

(`ChannelManager.locate()` in `channel_manager.py`; the browser's
`web/guide_model.js` is the same rule, checked by
`utilities/test_schedule_conformance.py`.)  Nothing is planned ahead, so
nothing expires; two players agree if, and only if:

1. **The same playlists** – same videos, order, lengths (µs), cards and
   shifts.  Each channel's *timeline id* (`python3 utilities/channels_sync.py ids`,
   the `i` panel) is a hash of exactly that: equal ids = the same schedule.
   Copy channels between machines with `channels_sync.py export/import`.
2. **The same reference time** – `REFERENCE_START_TIME`, read in a fixed
   zone (`REFERENCE_TZ`), identical in every `config.py`.
3. **The same clock** – chrony on every box (see README, *Clock sync*).
   Players agree as well as their system clocks do.
4. **Each player locked to its clock** – GStreamer runs on the wall clock;
   a clip is opened so its frame is due at the right instant, and the audio
   sink corrects itself whenever it is more than `AUDIO_SYNC_TOLERANCE_MS`
   (2 ms, `config.py`) off.

**Video quality doesn't enter into it.**  `utilities/web_copies.py` makes
480p/360p… copies that keep every video's exact length, and the schedule
uses the original's length either way, so a Pi on 360p copies and a PC on
1080p originals compute the same position (measured below).  Keep the
originals' own frame rates (PAL material stays 25 fps); copies don't change
them.

---

## 2. Measured (2026-12-20)

**Machine:** VPS, 2 vCPU AMD EPYC 7543 (Zen 3), no GPU (OpenGL in software),
PulseAudio with a virtual sink; chrony 0.15 ms from NTP.  Both players on
the same machine.  Sound recorded and cross-correlated
(`utilities/audio_sync_test.py`), 40–60 s per run.

### Local ↔ local, mixed qualities

Test media: `make_test_media.py --audio-sync --hd` (1080p, 25 fps, noise
audio) with `web_copies.py --rungs 720,480,360` copies.  Median offset of
each run, ms (+ = B later):

| A ↔ B (`LOCAL_QUALITY`) | runs (median offset) | within a run |
|---|---|---|
| source ↔ source | −0.67, −1.94, −0.96, +1.42 | steady: median ≈ p95 |
| source ↔ 480 | −1.44, 0.00, −0.13, −1.00 | steady |
| source ↔ 360 | +1.69, +0.40, −0.73, −0.50 | steady |
| 480 ↔ 360 | +0.02 | steady |
| 640×360 test clips, source ↔ source | +0.19 (p95 0.85, 96 % of windows within 1 ms) | steady |

- Mixing qualities makes no difference: identical players spread as widely.
- Each player settles **somewhere within ±2 ms** when a clip starts and
  holds it – the 2 ms audio tolerance.  ±2 ms between two speakers is like
  one of them standing ~0.7 m further away (sound: ~0.34 m per ms).

### The tolerance, tried tighter

`AUDIO_SYNC_TOLERANCE_MS = 0.5`, same runs: medians mostly 0.0–0.5 ms, but
2 of 9 runs had jumps of 8–12 ms – the sink correcting itself during
playback.  Moving offsets (a sweeping flange, clicks) are worse than a
steady 2 ms, so **2 ms stays**.  Tolerance trades a steady small offset for
corrections; it is not where tighter sync will come from (see §5).

### Start-up skips and a drifting sound device (2026-12-22)

`utilities/audio_drift_sim.py`: a 100 Hz tone through the real
VideoPlayer into a null sink, recorded; every 20 ms block's phase shows a
skip.  The device's drift is simulated by running the pipeline clock off by
`--ppm` (a null sink can't drift itself).

| audio sink (`slave-method`, 2 ms tolerance), 50 ppm | skips in 24 s (4 runs) |
|---|---|
| `skew` from the moment it starts playing (before) | 80, 80, 82, 80 – all in the first 3 s |
| off at the start, `skew` from 1 s on (now) | 0, 0, 0 |
| off at the start, `skew` from 5 s on | 1, 1, 1, 2 |

The skipping comes from the sink following the clock while it starts, not
from drift: a bare `audiotestsrc ! pulsesink` on an outside REALTIME clock
does the same (8 skips at the default 40 ms tolerance, 77 at 2 ms, 0 with
`slave-method=none`).  Hence `AUDIO_SETTLE_S` (1 s) before
`AUDIO_SLAVE_METHOD` (`skew`).  `resample` corrected nothing (the sound
kept the device's rate at 500 ppm).  After the start, `skew` follows the
drift with one ~2 ms jump per 2 ms of drift (50 ppm: every ~40 s).
local ↔ local after the change: medians 0.2–0.7 ms (1.1 ms source vs 360),
as before.  Buffering: the sink's 200 ms (10 ms segments) never ran dry,
even with 6 busy processes on 2 cores; 500 ms / 40 ms changed nothing.

The loop that draws the picture runs at 50 (was 30): the picture behind
the schedule 21–31 ms at 30, 8–13 ms at 50 (`bench.py --fps`, 3 runs each).

### Low-end cost (headless, 300-clip 25 fps channel, median of 3 × 20 s)

Process CPU as % of one core; main loop = the player's own Python work.

| `LOCAL_QUALITY` @ output | playing | with `i` panel | main loop | drift p95 |
|---|---|---|---|---|
| 480 @ 640×480 | 15.8 % | 20.8 % | 1.3 % | ≤ 0.1 ms |
| 360 @ 480×320 | 8.6 % | 12.9 % | 1.1 % | ≤ 0.1 ms |

(Before the 2026-12-20 changes: 17.4 / 64.4 % and 10.1 / 55.8 % – the `i`
panel walked every clip on disk every frame.)  Most of the rest is decoding.

### Browser player, for reference only

Installations don't use it.  Chromium on Linux hides ~19 ms of audio output
latency from `currentTime`; with that allowed for and a tighter sync mode
it matched a local player to 0.19 ms median, 1.8 ms p95.  The delay differs
per browser, OS and output (Bluetooth: 100–300 ms), so no fixed value fits
all; the site is best-effort.  (That mode and the setting, `?steady=0` and
`?audio_bias_ms=`, were removed in December 2026 with the browser kiosk.)

Its rate trim is a *glide*: a trim in fixed 0.1 % steps,
held for exactly as long as the error takes to use up, then back to the
base rate – a rate learned to cancel the device's own clock drift.  The
older trim was held for its 2 s between changes and went past (a start's
2 % for 30 ms of error landed 10–15 ms on the other side, then came back).
Headless Chromium on this VPS, 75 s of channel 1, twice each: the old trim
median 7.6 ms, p95 13.6–14.1 ms, three rate changes for each correction;
the glide median 2.9–3.0 ms, p95 7.8–8.0 ms, two changes, landings within
1–3 ms.  The drift learning can't show here (the virtual audio device
cannot drift); `utilities/test_rate_glide.py` runs the player's own glide
code against a drifting model clock (±0.01–0.1 %, jumps mid-play).

---

## 3. What this machine could not show

| | this VPS | a real installation box |
|---|---|---|
| CPU | fast server cores | slower ARM cores – the limit of decent playback is lower |
| Graphics | software (pessimistic) | a real GPU |
| Audio device | virtual, timed by the system clock: **cannot drift** | a sound chip / HDMI / USB with its own crystal: drifts tens of ppm (50 ppm = 2 ms every 40 s), so the sink keeps correcting |
| Clocks | one machine, one clock | separate boxes: what chrony leaves (well under 1 ms wired; can be ms on Wi-Fi) |
| After the computer | – | HDMI / TV audio processing, different per device |

So: the start-lock spread (±2 ms) and quality-independence are measured;
**drift, clock differences between boxes and output delay are not.**  The
spread between real boxes is at least the ±2 ms plus what chrony leaves.
Measuring it is a long-term idea, not planned (§6); §4 says how.

---

## 4. Measuring on real hardware

Make the test media **once** and copy the same folder to every box (another
ffmpeg can give other lengths, and then the schedules differ – check that the
timeline ids match):

```bash
python3 utilities/make_test_media.py --audio-sync --hd          # → test_audio_hd/
python3 utilities/web_copies.py --movies test_audio_hd --rungs 720,480,360
python3 utilities/channels_sync.py ids                          # compare on every box
```

**Low-end playback, on the box itself.**  Is it decent at a given quality?

```bash
PYTV_LOCAL_QUALITY=480 python3 utilities/bench.py --movies test_audio_hd --seconds 60 --gl --switch-every 0
```

Look at `fps` / `uploads_per_s` (frames shown: about the source's 25 while a
video plays – cards and static show none), `drift_ms_p95_abs` (well under a
frame), `frame_err_ms_p95_abs`, and `cpu_pct_of_allowed` (headroom left).
Try `source`, `720`, `480`, `360`; the lowest that looks right is the box's
`LOCAL_QUALITY`.

**Sync on one box** (its own sound driver; works with PipeWire's PulseAudio
layer):

```bash
python3 utilities/audio_sync_test.py local local --movies test_audio_hd --seconds 60 --quality-a source --quality-b 360
```

**Sync between boxes – the real number** (not planned: a long-term idea, §6).
`chronyc tracking` on each (System
time well under 1 ms).  Play channel 1 of `test_audio_hd` on both, record box
A's audio out into the left input and box B's into the right of a third
machine or a recorder, a minute or more, then:

```bash
python3 utilities/audio_sync_analyze.py rec.wav
```

This includes everything: chrony, sound-chip drift, output delay.  Repeat
with the boxes at the qualities they will really use.  Record a few
minutes to see drift corrections (`--plot lag.csv` shows the offset over time).

---

### The change-over: the next channel loads behind it (2026-12-23)

As the browser does: at the key, the local player starts the drawn static
(`static_gl.py`, `static_sound.py`) and `VideoPlayer.load()` opens the next
channel without waiting, aimed at the position due when the change-over
ends; `poll()` moves it on (open → seek → preroll) and starts it locked to
the wall clock at that moment.  The change-over ends at its time if the
channel is ready, else at its first frame (at most 8 s later, as the
browser's `STATIC_MAX`).  A "fade" look fades the picture in from black
over `fade_in`.  Measured by `utilities/test_static_live.py`:

| | longest gap between frames around a change |
|---|---|
| before (open after the static, blocking) | 283–321 ms |
| now (loaded behind it) | 57–68 ms (the loop's own pace) |

The channel starts on schedule: position against the schedule, median
0.0–0.1 ms.  Two local players stay together (`audio_sync_test.py local
local`, 40 s): median 0.06 ms, all within 5 ms.  Without the drawn static
(`PYTV_GPU_STATIC=0`, or shaders that fail) the old blocking path is used.

### The change-over tuned in, as a receiver (2026-12-23)

`tuning_model.py` makes each change as a 1970s-80s set would: the tuner's
PLL leaves one station and settles on the next, the IF skirt sets each
station's CNR, the snow is the receiver's noise (seen as the TASO picture
grades say), AGC, line and field sync (tearing, rolling), the colour
killer (colour last), and FM sound's threshold – intercarrier, so the
sound follows the picture carrier and clears before the picture does.
Each change draws its own small variations (fades ±8 %, the tuner, the
station's strength and sound carrier, loudness 0 to −1.2 dB).

The local player plays it with two players: the one left keeps playing
while it fades into the snow (picture and sound), the next channel loads in
the second, aimed at the moment its station can first be noticed, so it
comes through the snow at its place in the schedule.  Measured
(`test_static_live.py`, the site's look: 1.2 s, fades 0.5 s):

| | |
|---|---|
| the old station's sound under 3 % | 0.55–0.64 s after the key |
| the new station heard before seen (50 %) | 90–104 ms (model: PAL 120–175, NTSC 85–130) |
| both players decoding | until 0.62–0.72 s |
| position after it vs the schedule | median 0.0 ms |
| longest gap between frames | 58–70 ms |

CPU (`bench.py --gl`, a change every 3 s, this machine, no GPU): 480p
38 → 44 % of one core, 1080p 53 → 64 %; one core, 480p: 36 → 39 %, frame
timing within 3 ms.  The rest of the time it costs nothing.
`PYTV_TUNE=0`: the snow alone, the channel cut in at its end.

The browser does the same with its two video elements (`web/tuning.js`,
the model's twin, the same numbers to 1e-13): the one left plays on under
the snow (the static's opacity is the model's snow; CSS `saturate()` and
`brightness()` for the colour killer and AGC, `translateY` for the roll),
the next is cued on schedule for when the tuner first brings it in.
Measured in headless Chromium (`test_tune_browser.py`, 1.2 s, fades 0.5 s,
PAL, 4 runs): old sound under 3 % at 0.54–0.58 s, heard before seen
136–167 ms, the whole change 1.30–1.39 s, position after it within 15 ms
of the schedule (the browser's usual).  An iPhone can't set a video's
volume: each sound is cut where it crosses half way.  `?tune=0`: the old
change-over.

A slow line: the new channel's file takes a few round trips to open
(1.1 s at 300 ms latency, emulated; 0.9 s on a home line measured), so its
video plays later than the tuner would bring it in – the arrival is held,
and once it is there the tuner settles faster (`hurry`: the rest of the
approach over 60 % of its fade): video playing → change done 0.74 →
0.55 s (model, 100 changes).  Aiming the cue further ahead gains nothing:
the late cue's re-seek in the open file costs about what the better aim
would wait.

The local static sound is stopped (READY), not paused, between bursts: a
paused sink keeps what is in the device's buffer and plays it first at
the next burst – the last of the hiss, the burst heard starting twice –
wherever the device holds more than `DRAIN_S` (macOS's `autoaudiosink`
never got the 60 ms buffer asked for: now set on the device's own sink
inside it).  Measured with `DRAIN_S` 0 (a device that holds everything):
every burst starts once.

## 5. If tighter sync matters more later

In rough order of what to try; each needs measuring as in §4, on the real
boxes.

1. **Same kind of audio output in every box.**  The cheapest win: delay
   after the computer (HDMI, a TV's sound mode, USB) is what software can't
   see.  Turn off TV "sound enhancement" modes.
2. **Better clocks.**  One box on the LAN as everyone's chrony server, wired
   rather than Wi-Fi, `makestep 1 3` (README, *Clock sync*).
3. **A per-device output offset.**  Not implemented.  For a box whose output
   adds a known delay: a `config.py` value (e.g. `AUDIO_OFFSET_MS`) applied
   as the audio sink's `ts-offset` in `video_player.py`.  Set by ear or by the
   two-box recording.
4. **A more precise start lock.**  Not implemented.  The ±2 ms is where each
   player happens to land when a clip starts.  Candidates: smaller audio
   sink segments (`latency-time` / `buffer-time` on pulsesink/alsasink) so the
   first sample can be placed more finely; or a tight tolerance for the first
   second after a clip starts, then back to 2 ms.  Keep 2 ms for steady play
   (§2: tighter means corrections mid-play).
5. **Speaker placement.**  1 ms ≈ 34 cm; the room's own geometry often
   matters as much as the last millisecond of sync.
6. **Browser player** (only if it ever joins an installation): it would need
   a per-device audio delay again (`audio_sync_test.py local browser`
   measures it) and a tighter sync mode.  An automatic estimate (routing the video's sound
   through Web Audio and reading `AudioContext.outputLatency`) is untested
   – Chromium's reported latency did *not* match the measured 19 ms for the
   `<video>` path.  No microphone-based calibration on the website.

---

## 6. Long-term ideas (not planned)

- **Two-device recording.**  Record two real boxes' audio together (§4,
  *Sync between boxes*) to measure what this machine can't: sound-chip
  drift, chrony between boxes, output delay.  Decided 2026-12-21: not
  being done now – sync rests on time alone, as measured in §2.  Do it
  before relying on anything tighter than "reasonable" in a room, or
  before any of §5's code changes (a per-device offset, a finer start
  lock): only a recording shows whether they are needed.
- **Browser audio bias, worked out by the browser.**  Untested idea in §5
  (6.): Web Audio's reported latency; no microphone on the website.

---

## Tools

| | |
|---|---|
| `utilities/audio_sync_test.py` | two players' recorded sound, compared (`local`/`browser`, `--quality-a/-b`) |
| `utilities/audio_sync_analyze.py` | the same analysis for a stereo recording of two real devices |
| `utilities/bench.py` | headless CPU, frames, drift, frame error, main-loop CPU, GPU uploads |
| `utilities/make_test_media.py --audio-sync [--hd]` | noise-audio test channels (`--hd`: 1080p25, for copies) |
| `utilities/channels_sync.py ids` | timeline ids, to compare machines |
| `utilities/pytv_clone.py pull/push user@host --preset web/local [--quality 480]/full` (or the menus of `utilities/clone_wizard.sh`) | clone channels (and videos) machine to machine over SSH; checks the reference time matches |
| `utilities/channels_sync.py compare A B` | two playlists (or channel folders, with their shift): the first entry where they differ – which video, length or card |
| `utilities/test_schedule_conformance.py`, `test_guide_conformance.py` | Python and browser schedulers / guides agree |
| `utilities/test_rate_glide.py` | the browser player's rate trim (`glide()` from `web/player.js`, in node) lands on time against a drifting model clock |
| `utilities/test_channel_entries.py`, `test_channel_fallback.py` | per-entry tracking; a folder without playlist.json loads as the built channel |
| `utilities/test_bundle_import.py`, `test_channels_missing.py`, `test_compare_playlists.py` | channel import; `missing`; `compare` |
