# PyTV – A Time-Synchronized TV Emulator

PyTV is a multi-channel TV emulator that synchronizes playback using a shared, internal time source.  
It is conceived as a *self-portrait*: every frame is calculated from one fixed “birth” timestamp (`REFERENCE_START_TIME`) in **config.py**.

---

## Start here

PyTV plays your own videos as TV channels. What do you want to do?

- [Watch on this computer](#watch-on-this-computer): the best way to begin. The steps are just below.
- [Set up a kiosk](#6-a-kiosk-start-to-finish): a screen that plays another PyTV server's channels.
- [Set up a website](#on-a-server-vps-behind-nginx): people watch in their browser.
- [Set up a backup server](#kiosks-and-other-web-servers-the-latest-channels-from-the-main-server): a second website with the same channels.

### Watch on this computer

You need:

- Debian, Ubuntu or Raspberry Pi OS, with a desktop.
- A few videos. MP4 files are the safest choice.

On a Mac, install [Homebrew](https://brew.sh/) first, then start at step 2.

1. Install git, the program that downloads PyTV:

   ```bash
   sudo apt install git
   ```

2. Download PyTV:

   ```bash
   git clone https://github.com/bgencarelle/pytvProject.git
   ```

3. Go into its folder:

   ```bash
   cd pytvProject
   ```

4. Install it. If it asks for your password, nothing shows while you type.
   Wait for "Bootstrap Complete!":

   ```bash
   bash bootstrap.sh
   ```

5. Start the setup page, then open the link it shows in your browser:

   ```bash
   .venv/bin/python configure.py
   ```

6. On the setup page, press **home** and open the folder with your videos.
7. Press **+ channel**. Then press the **+** button next to each video you want.
8. Press **Finish & close**, then **OK**, then **Copy into the library**.
   The page says "Saved and closed."
9. Start PyTV:

   ```bash
   bash runPytv.sh
   ```

The left and right arrow keys change the channel. The `q` key quits.
Next time, you only need steps 3 and 9.

PyTV works like a TV station, so a video may already be partway through when you start.

## Questions and problems

Run the commands below in the PyTV folder. In a new terminal window, go there first:

```bash
cd ~/pytvProject
```

If you downloaded PyTV somewhere else, use that folder instead.

### Something isn't working

#### The screen says "No channels yet"

Start the setup page and add videos to a channel. PyTV then plays them by itself.

```bash
.venv/bin/python configure.py
```

#### The setup page has closed, or its link no longer works

The page closes when you finish, or after 30 minutes without use.
Start it again and open the new link:

```bash
.venv/bin/python configure.py
```

#### There is no sound in the browser

Tap or click the picture once. Most browsers don't allow sound before that.

#### A video doesn't play in the browser

Use an MP4 or MOV file with H.264 video, the most common kind.
MKV, AVI and FLV files usually need converting first.

#### The screen says "Missing video"

PyTV can't find the video's file.

- If you moved or renamed it, put it back. PyTV's own copies are in `movies/library`.
- If you chose **Use them where they are**, the original must stay in its place.
- If this computer gets its videos from another PyTV server, fetch them again:

  ```bash
  bash sync.sh
  ```

#### The picture stutters or breaks up

Press `q` to quit PyTV. Then run this check on the computer's own screen.
It looks for settings that suit the computer, and asks before it saves them.

```bash
bash machine_check.sh
```

Then start PyTV again:

```bash
bash runPytv.sh
```

#### The download from another server stopped halfway

Run it again. It continues where it stopped.

```bash
bash sync.sh
```

### Everyday questions

#### Why does a video start in the middle?

PyTV works like a TV station. The programme runs on, whether or not anyone is watching.

#### How do I watch in a browser?

Start PyTV, then open this address on the same computer:

```text
http://localhost:8080/player
```

To let other people watch, [set up a website](#on-a-server-vps-behind-nginx).

#### How do I add or change videos later?

Start the setup page again:

```bash
.venv/bin/python configure.py
```

#### How do I update PyTV?

On a kiosk or a backup server:

```bash
bash sync.sh
```

On any other computer:

```bash
bash bootstrap.sh
```

#### How do I make PyTV start by itself?

This starts PyTV whenever the desktop starts:

```bash
bash setup_autostart.sh
```

#### Why are two screens not in step?

Both screens need the same channels. A [kiosk](#6-a-kiosk-start-to-finish) gets them from the main server.

Both computers also need the right time. Check it on each:

```bash
chronyc tracking
```

The line "System time" should show less than 0.001 seconds.
More about this: [keeping the clocks in step](#clock-sync-chrony).

---

## Architecture – A Deterministic Time-Based Scheduler

* **Universal timeline** — anchored to `REFERENCE_START_TIME`, the “birth” of the system.  
* **Scheduler (`channel_manager.py`)** — pure function  
  `f(current_wall_time, REFERENCE_START_TIME) → (file_path, file_offset)`
* **Enforcer (`app.py`)** — main loop that compares the *correct* state to the current player state each frame.  
* **“Dumb” player (`video_player.py`)** — obeys whatever the Enforcer tells it; its PTS clock is irrelevant.  
* **Synchronized UI (`overlays.py`)** — queries the Scheduler so overlays always show the mathematically correct time.
* **Display (`display.py`)** — a GLFW window drawn with ModernGL, the same stack as videoInterleaving (no pygame).

---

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

---

## Getting Started

### 1. Dependencies

#### Python packages (see `requirements.txt`)

```
moderngl    # display: GLFW window + ModernGL, as in videoInterleaving
glfw
pillow      # overlay text
numpy
av
psutil
```

#### System libraries

**macOS (Homebrew)**

```bash
brew install gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-libav pygobject3
```

**Linux (Debian/Ubuntu)**

```bash
. utilities/packages.sh && packages_install "${PYTV_PACKAGES[@]}"
```

(Every package, in one list: `utilities/packages.sh`.  `bootstrap.sh`, below,
does this by itself; `setup_server.sh` and `sync.sh` add what an older
installation still lacks.)

### 2. Bootstrap

```bash
bash bootstrap.sh
```

Creates an empty `movies/`; choose what the channels play on the setup page
below, or fetch them from another PyTV server with `bash sync.sh`.

**Updating:** run `bash bootstrap.sh` again, from anywhere.  It brings
the code up to date (a fast-forward from the branch's upstream), updates
the system packages and the `.venv`, then puts what runs the old code
onto the new: `pytv-web` / `pytv-setup` restarted if they run from this
copy, a running local player told (it restarts itself in place), the
autostart launcher rewritten if `setup_autostart.sh` changed – and if
`setup_server.sh` changed, it says the command that applies it.  It ends
with what changed (old commit → new).  Local changes in the update's
way, or local commits that went another way: it stops, says what to do,
and changes nothing.  No network: it says so and sets up the code that
is there.  An existing `movies/` is left as it is.  `--no-pull`: the code
as it is.

An active conda environment (`(base)` in the prompt) or another venv
doesn't matter: `bootstrap.sh` and `runPytv.sh` leave
it out for their own run (`utilities/leave_envs.sh` – they say so) and
use PyTV's `.venv`, built from the system's Python, which has
GStreamer's bindings.  Your shell stays as it was.

#### One place for the videos

`movies/library` is where the videos belong.  It can be a link to a folder on
a bigger disk – make it before the first channels:

```bash
ln -s /mnt/disk/videos movies/library
```

Put new files into a folder there (`rsync -a --progress "My show" you@server:/mnt/disk/videos/`),
then choose them on the setup page.  A video added from anywhere else: Save
asks whether to **copy it into the library** (its captions come along, the
original stays, nothing is written over; on the same disk it takes no more
room) or to **use it where it is** – the library then has a link to its folder,
and if that folder is moved or deleted the video is gone from the channels.

Don't rename folders in the library: the channels name the videos by them.

#### Choosing channels in a web page

```bash
.venv/bin/python configure.py                          # browse anywhere
.venv/bin/python configure.py --library ~/Videos       # a shortcut button
.venv/bin/python configure.py --library-only           # only movies/ (+ --library)
.venv/bin/python configure.py --stay                   # always on (see below)
```

It prints a one-time link.  Browse – the buttons jump to `movies`, your
home folder or the whole computer, and **Go to folder** takes a typed or
pasted path (`~/Videos`, `/mnt/storage/…`) – then add files or whole folders
to channels – **the same file can be in any number of channels** – then
press **Finish & close**: changes are saved, playlists rebuilt, and the
page shuts down (the program exits; nothing keeps listening).  Run it again
to change channels.  It closes itself after 30 idle minutes too.

* The channels are in `movies/channels.json`.  A video there is named by its
  place in `movies/library` (see *One place for the videos* below).  The last 20 versions of the file are kept in
  `movies/.channels/`.  Channel folders of older versions (`movies/chan_01` …)
  are read into it once, when it isn't there yet, and left as they are.
* **+ folder** adds every video in a folder, sub-folders included, as they are
  now; videos put in it later are added the same way.  **+ each video** lists
  them one by one instead, so some can be left out.
* **Add a person…** (shown in a folder of loose answers named like
  `petra_H264_Marker 1.mov` or `…_Question 1.mov`) adds someone to an
  interview project in one go.  Pick after whom they come (the last one,
  unless you say otherwise) and type their real name; it shows where each
  file goes and which questions have no answer.  They get the next free
  number, their place in every channel made of people and questions – each
  answer after that person's to the same question, or the whole interview
  after theirs – and a hidden channel like the others'.  The files (and
  `.srt` captions beside them) are moved into the question folders on Save,
  not before, and moved back if the Save fails.  Channels that follow
  another need nothing.
* **Find** lists every video in the folder you are in, and all folders
  below it, whose name contains what you type: `hugo`, `Marker 2` (a number
  matches only itself – not Marker 20), `01_*`.  The **≈** button on a
  video looks for its neighbours: for `01_hugo_H264_Marker 2.mov` the same
  interviewee (`01_hugo`) or the same question (`Marker 2`), searching the
  folder above.  Add the ones you want, or **+ add all**.  Found videos are
  named `<folder> - <file>` in the channel, as “Make channels from these
  folders” names them, so they play in folder order (Marker 1, 2 … 10).
* Order within a channel is *natural* – numbers by value, so “Marker 2”
  plays before “Marker 10” and “ep9” before “ep10” – at every folder level.
  (Names with zero-padded numbers, `01 02 … 10`, play as before.)
* Links to files inside `movies/` are relative, so copying the whole folder
  (`rsync -a movies/ pi:pytvProject/movies/`) keeps them working on another
  machine.  Files outside `movies/` are linked by
  absolute path – the other machine needs them at the same path.
* On a server set up with `setup_server.sh` it prints a link like
  `https://itow.example.com/setup/?t=…` – open it from any computer.  The
  page is only there while `configure.py` runs, and only with the link's
  token; press **Finish** and it is gone (it also closes itself after 30
  idle minutes).  Servers set up before this need `sudo ./setup_server.sh`
  run once more to add the `/setup/` address.
* **Always on** (`--stay`): the page runs next to the player for good –
  no **Finish & close**, no closing when idle, and the **same link every
  time** (kept in `.setup-token`, a month-long cookie keeps a bookmark of
  `…/setup/` working).  On a server, `sudo ./setup_server.sh --setup-always`
  installs it as the `pytv-setup` service; get the link with
  `.venv/bin/python configure.py --show-link`, replace it (the old one
  stops working) by restarting with `--new-link` once.  Turn it off with
  `sudo systemctl disable --now pytv-setup`.  Anyone with the link can
  change the channels, so keep it to yourself.
* **Save updates the browser player by itself**, open screens included:
  within a few seconds every open player carries on with the new channels,
  looks and settings – no reload, and no break unless the channel on
  screen got other videos.  The page then says how it went (how many open
  players switched, or that the player's server isn't running).  If the
  code was updated since the servers started (a `git pull` or a patch),
  Save also restarts them in place – `pytv-web` and, with `--stay`, the
  setup page itself – and open players reload the page once if the
  player's own files (`web/`) changed.  The local player (`main.py`, the
  TV) does the same: after a Save it carries on with the new channels and
  settings by itself, and restarts if its code was updated.
* **Make channels from these folders…** (shown in a folder of folders)
  builds channels in one go.  For interviews kept as one folder per
  question (`Marker 01/01_hugo_….mov`, …):
  * channel 1: every video in question order; channel 2: every video in
    interviewee order (the leading number of each file name, `01_`, is the
    interviewee – the pattern is editable);
  * a **hidden channel** per interviewee, named after the word after the
    number (`hugo`).  Every video is still stored once.
* **Hidden channels** have a name and a number.
  Nobody finds one by channel up/down, by typing its number or by
  `?ch=<number>` – the browser player opens it only by its link,
  `/player?ch=<name>` (e.g. `https://itow.example.com/player?ch=hugo`; the
  page shows each one's link).  **Once a viewer has opened it by its link,
  it is theirs**: that browser remembers it, and from then on finds it at
  its number in channel up/down, by its number and in the guides – other
  viewers still don't.  **Any channel can be hidden and shown again**: the
  **hidden** box beside its number hides it (asking for the name in its
  link; it keeps its number) and shows it again – its videos, looks and
  card go with it, on Save.  One from before numbers gets the next free one when the page opens (Save keeps
  it) and until then is reachable only by its link, as before.  Rename
  them in the page.  The local player doesn't show hidden channels.
* **Four tabs.** **Channels** is the content: the library, which videos
  each channel plays, its number, name and groups.  **Channel looks** is
  how each channel appears – pick a channel (or a group) at the top, then
  its presets, cards between videos, captions, badge and title, names and
  phrases and channel change, one section each.  **Cards** makes the
  templates for the cards between videos.  **Look & fonts** is for the whole
  site.  Every preset has the same control: a row of buttons, one per
  preset (ready-made ones first, then yours with a dashed edge and ✎ to
  rename, ✕ to delete).  One click applies it; the one the channel matches
  now has a ✓; **Undo** in the bar at the bottom of the page takes it back
  (for 10 s).  **+ save this as a preset** asks for a name right there and
  keeps what the channel has now.
* **Card templates** (*Cards* tab, kept in `movies/pytv.json` as
  `"card_templates"`): how a card between videos looks, sounds and how long
  it shows – its **length** (0.5–60 s), **fade in** from black and **fade
  out** to it, a background colour, the channel's **card image** (whole, or
  filling the screen), a **sound** from `movies/sounds/` (upload `.mp3`,
  `.m4a`, `.ogg`, `.opus`, `.wav` or `.flac` there, up to 16 MB, with its
  volume; it plays from the start of the card) and up to eight blocks of
  **words**, each placed like the title (corners, centre, the thirds) with
  its own font, size, colour, outline and box.  The words can say
  `{prev}` / `{next}` (the file names), `{prev_person}`, `{next_person}`,
  `{prev_phrase}`, `{next_phrase}` (from the names and phrases),
  `{prev_line}`, `{next_line}` (each video's line under the title), `{n}`,
  `{name}`, `{clock}` (HH:MM) and `{countdown}` (seconds to the next
  video); a line whose words are all empty is left out.  A live preview
  plays the card with its fades and sound, with words from a channel's
  first two videos.  Ready-made: **Classic** (“Just played / Coming up
  next”, 3 s), **Card only**, **Up next** (who and which question, with
  fades) and **Black** (1 s); they can be changed (**back to ready-made**
  undoes it), and **+ new template** starts from the one open.  Both
  players draw the same card.
* **Cards between videos** (per channel, Channel looks tab; `"cards"` in
  `channels.json`): which template shows **between videos** (or none –
  back to back), **at the end of a sub-folder** (the next video is in
  another folder), **when the person changes**, **when the question
  changes** (the marker number) and **after every Nth video**.  The first
  that applies wins, in that order.  A card's length is part of the
  schedule, so both players stay in sync; they pick up a change after
  Save.  A channel without its own choice has the Classic card (as
  before; *Pause cards between videos* of older versions, `PAUSE_CARDS` in
  `config.py`, still decides for those).  The **card image** is a
  png/jpg/webp found in the library list (browse to it, or type part of
  its name in **Find**) and set with its **card** or **card for all**
  button.  Copy new images to the server first, e.g. into `movies/`.
  Kept in `movies/cards/`.
* **Channel name** (per channel): shown in the channel buttons, in the
  player's info (`i`) and wherever its badge says `{name}`.
* **Time shift** (per channel, on the Channels tab next to its name):
  hours and minutes **ahead** of the clock or **behind** it, up to 30 days
  (`"shift"` in seconds in `channels.json`).  A channel 6 h ahead shows
  now what it would show in 6 hours; every player – both kinds, and the
  guide's row for it – adds the same shift, so they still agree to the
  frame.  Its button shows ⏱ and the shift; the player's info (`i`) shows
  it too.
* **Clone…** (Channels tab): a new channel – a number, or a name for a
  hidden one – with the same videos (links to the same files, with the
  same names, so the same order and timeline) and the same looks,
  running a given time ahead of or behind the original, e.g. a second
  channel 6 hours ahead of it.  Press **Save** to make it.  With
  **inherit updated settings** (on by default) the copy keeps following
  the original: `channels.json` has only
  `{"follow": "1", "shift": 21600}` for it and it plays the original's videos
  with its looks, so whatever is changed there later shows on the copy too
  – no need to clone again.  It keeps its own time shift and name; its
  button shows ↪ and the channel it follows.  **Stop following…** gives it
  its own copy of the videos and looks; removing the original does that
  for its followers.  Without it, the copy is separate: entries that
  are missing or outside the library are left out (it says how many).
* **Channel badge** (per channel, with a live preview): the words shown
  when someone tunes in – `CH {n}` by default, `{n}` being the channel
  number and `{name}` its name, so e.g. `CH {n} · {name}` – and its font (the same list as
  captions), size, colour, box behind it (colour, opacity), place (corners,
  top/bottom middle, centre) and whether it stays on screen.  **Presets**
  apply a ready-made look (Classic, Clean white, Lower third, Title card,
  Teletext, Corner bug) or one you saved with **+ save this as a preset** (kept in `movies/pytv.json`, offered on every channel); a preset
  changes the look and keeps each channel's own words.  Both players draw
  the same badge.  Untick **show the badge** to have none (e.g. when the
  title below says it all).
* **Title** (per channel, off by default, drawn in the badge's preview):
  up to three lines – `{name}` by default, `{n}` and `{name}` work as in
  the badge – shown for a few seconds (1–30, with a short fade) when
  someone tunes in or a player starts, instead of the badge or as well.
  Font, size, colour, outline (colour and thickness), optional box behind
  it, and its place: the corners, the middle of each edge and the centre,
  or the rule of thirds – on the upper or lower third line (left, middle,
  right) or on one of the four points where the thirds cross (the preview
  shows the thirds while the title is on).  **same title style on all
  channels** copies the look and keeps each channel's own words; a group
  can copy the open channel's title look to its members.  Its preset
  applies a ready-made look (Lower third, in a box, Title card, Bottom
  strip, Small top left) or one of yours; **+ save this as a preset** keeps the place, font, sizes, colours, outline, box and time
  (not the words, not on/off) in `movies/pytv.json`, and a group can
  apply any of them to its channels.  Both players
  draw the same title.
* **Second line – under the title, from the file name** (per channel): who is
  speaking and the marker's phrase, e.g. `{person}` and `{phrase}` on two
  lines.  In `01_hugo_H264_Marker 1.mov` the name is `hugo` (the first word
  that is not a number or a codec) and the marker is 1 (from “Marker 1”,
  or the folder's “Marker 01”).  The **Names and phrases** table on the
  *Look & fonts* tab turns them into words, one `hugo = Hugo Berger` or
  `1 = What does home mean to you?` per line; its button adds every name
  and marker the channels have that is not filled in yet.  `{who}` and
  `{marker}` give the word and the number as they are in the file.  A
  name not in the table shows as written in the file; a line whose
  phrase is missing is left out.  It shows with the title when someone
  tunes in and, unless switched off, for the first seconds of every
  video – also without the title, in the title's place and look, at its
  own size.  Both players draw it.  The **Put in** buttons under the box
  add these where the cursor is, and an example line shows what the
  channel's first video would say.
* **Channel presets** (*Whole channel*, first on the Channel looks tab):
  **+ save this as a preset** keeps everything a channel has except its videos and its
  name – its cards between videos, the card image, captions, the badge and the
  title (look and words), the channel change and the metadata block's
  names and phrases (each video's own line stays) – in `movies/pytv.json`.
  Choose one to give a channel all of it at once, or apply it to a whole
  group; deleting a preset leaves channels as they are.  A card image outside the library is
  left out of a preset.
* **Metadata** (per channel, saved in `channels.json` as `"meta"`): the
  channel's own names and phrases, used before the site's table, and each
  video's own line under the title (empty: the channel's line; `{person}`
  and the rest work in it too).  **re-import from file names** adds the
  names and markers in the channel's file names that the block lacks,
  keeping what is there.  Its preset (*Names & phrases*) keeps the names and phrases
  (in `movies/pytv.json`) to apply to other channels.  **download (.csv)**
  gives the block as a spreadsheet – columns `kind` (name, marker or
  video), `key`, `text` – and **upload…** reads one back (or a `.json`
  block), replacing the channel's; lines for videos it doesn't have are
  left out.
* **Groups** (above the channel buttons): *All*, *Numbered* and *Hidden*
  are made for you; **+ group** makes your own (e.g. *Interviewees*), and
  ticking channels in its panel (Channels tab) picks the members.  With a
  group open on the Channel looks tab, apply a whole-channel, badge, title
  or names & phrases preset to all of it, or copy the open channel's
  everything, badge look, title look, captions, card, cards between videos or
  channel change to every member.  Your groups
  are kept in `movies/pytv.json` and follow channels you renumber or rename.
* **A channel's number**: the box beside *Channel* above its videos –
  type another number and the channel moves there on Save, with its videos,
  card, settings, groups and the clones that follow it.  A number another channel has offers to swap
  the two.  For many at once, *select… → Renumber…* below.
* **Several channels at once:** **select…** (next to *+ hidden*) turns
  the channel buttons into tick boxes – pick channels one by one, or
  *all*, *none* or the open group – then:
  * **Remove…** – the picked channels go (their videos stay).
  * **Name…** – one pattern for all of them: `{n}` the number, `{i}`
    1, 2, 3 … in channel order, `{first}` the first video's name, `{name}`
    the name now; e.g. `Interview {i}`.  Empty clears the names.
  * **Renumber…** – new numbers for the picked numbered channels, in
    their order: `11` gives 11, 12, 13 …, `10 10` gives 10, 20, 30 ….
    Numbers taken by channels you did not pick are refused; shifting a run
    (1, 2, 3 → 2, 3, 4) works.  On Save each moves whole, with its videos, card and
    settings.
  * **Rename hidden…** – new link names for the picked hidden channels,
    with the same pattern words, e.g. `guest-{i}`.
  Nothing changes on disk until **Save**.
* **Captions:** a video's `.srt` (same name, next to it or in a `subs`
  folder beside it; case, punctuation and words like `H264` may differ) is
  shown as captions in both players, from the same parsed cues.  Per
  channel: on/off, size (% of the screen height) and the font.
  The words on the video – captions, titles, cards, the guides, the start
  screen, messages – are **Century Schoolbook or its bold**, nothing else
  (see *Fonts*); captions, titles and cards are yellow (`#fbde15`) with a
  black outline of 6 % by default.  Only the channel number (the badge) has
  the TV's own font, unless you give it one of the two.  A site that saved
  its caption colour before keeps it: **default (yellow, black outline)** on
  the *Look & fonts* tab puts the new one in.
  The captions' **colour, outline colour and outline thickness** (0–25 %
  of the letters' size; 0 = none) are set once for every channel on the
  **Look & fonts** tab, with a preview, and kept in `movies/pytv.json`.
  `cc` marks videos that have captions.  **Captions on at start** (top of
  the page, saved in `movies/pytv.json`) decides whether players start
  with them shown; viewers switch them with **`c`** (a browser remembers its
  viewer's choice; `?cc=1` / `?cc=0` in a link forces it).
* **Look & fonts** tab:
  * **Screen shape** – the TV's shape, in the browser player and the
    local one: 4:3 (the default, `SCREEN_ASPECT` in `config.py`), 16:9,
    3:2, 1:1, any width : height, or the whole window; and the **picture**
    in it: whole (black bars) or filling it (edges cut).  The picture,
    static, cards, guide, captions and badge stay inside the shape, black
    around it.
  * **Channel change** – what viewers see and hear while the next channel
    loads, with a live preview (and its sound, if you tick it): static
    (snow and hiss), a fade from black, or a cut to black; for static the
    grain, smear, scan-lines, line jitter, tear band, brightness, flicker,
    afterglow, dark edges, colour and the hiss's volume, tone and fade.  It
    starts as `config.py`'s `STATIC_*` settings, and **Presets** offer a few
    looks.  This is the site's look; a channel can have its own (**Tuning to
    this channel: its own look**), used when someone tunes *to* it.  The
    browser draws it live (`web/static.js`), so nothing has to load while
    the next channel does – on an old-TV raster (240 lines, 320×240 on 4:3)
    smoothly scaled up, cheap enough for slow phones and TVs.  The local
    player draws it live too (`static_gl.py`: the snow on the GPU, one
    shader written for GLES 2 and up; `static_sound.py`: the hiss and hum
    made by GStreamer) – at once, new noise every time, a channel's own
    look as in the browser, nothing to load or render after a change.
    Checked against the reference renderer and the browser's sound by
    `utilities/test_static_gl.py`, `test_static_sound.py` and
    `test_static_live.py`.  A "static" change is tuned in as a broadcast
    receiver does it (`tuning_model.py`, drawn by
    `utilities/plot_tuning.py`): the channel left fades into the snow and
    hiss, rolling, over `audio_fade`; the next comes through it at its
    place in the schedule, its sound a little before its picture, colour
    last – every change a little different (`PYTV_TUNE=0`: the snow
    alone).  The browser tunes in the same way (`web/tuning.js`, the
    model's twin – `utilities/test_tuning_twin.py` checks they agree;
    `test_tune_browser.py` checks it in Chromium; `?tune=0`: the snow
    alone).  An iPhone can't fade a video's volume, so there each sound is
    cut where it crosses half way; the picture and hiss are the same.  Where its shaders don't compile (or with
    `PYTV_GPU_STATIC=0`) it plays `movies/static_video.mp4` instead,
    rendered from the site look the same way: after changing the look, run
    `python3 utilities/make_static.py` again (a 2-minute loop, ~80 MB;
    `--look config` for config.py's settings only); that video has the
    site's look only.  It also writes `movies/static_video.json`: how
    the loop was made (size, frame rate, standard, the look).  The local
    player compares that with the site's look when it starts and prints
    one `Note:` line if the look has changed since, the sidecar is
    missing, or the video was replaced – it never re-renders or touches
    the video itself.  Only what is drawn counts: the burst length, the
    type and the fades don't need a new loop; a try-out with `--gain` or
    `--standard` doesn't warn while the site's look is unchanged.
    **TV standard**: *PAL* (288 lines, 25 fps, 50 Hz hum, nearly grey snow)
    or *NTSC* (240 lines, 29.97 fps, 60 Hz hum, rainbow speckles), each one
    field of the real picture so it stays cheap; picking one also sets its
    usual **Colour speckle** and **Mains hum**, which can be changed after
    (also as presets).  The local loop is rendered at the same lines and
    frame rate (`make_static.py --standard pal|ntsc|none` to try one
    without the setup page).
* Videos marked **slow start** keep their index at the end of the file;
  Safari then loads them slowly.  Fix them losslessly (no re-encode):

```bash
.venv/bin/python utilities/faststart.py               # list them
.venv/bin/python utilities/faststart.py --fix         # rewrite them, index first
```

### 3. Configure

`config.py` holds the settings.  The schedule's "birth" is a fixed moment –
`_REF_WALL` (1978-11-17 07:11) read in `REFERENCE_TZ` (America/New_York);
every machine that should play together needs the same values, so change
them on all of them or none.  Other useful settings: `MOVIES_PATH` (env
`PYTV_MOVIES_PATH`), `FULLSCREEN`, `START_CHANNEL`, `CAPTIONS_DEFAULT`.

### 4. Run

```bash
bash runPytv.sh
```

This starts the player.  Run `bash bootstrap.sh` once before it; that installs what it needs.

### 5. Start by itself (an installation: a kiosk, a Pi)

```bash
bash setup_autostart.sh                  # starts with the desktop, and again if it stops
bash setup_autostart.sh --quality 480    # … playing the 480p copies (config.py untouched)
bash setup_autostart.sh --login          # … and the desktop logs in by itself at boot (Raspberry Pi)
bash setup_autostart.sh --status         # / --remove / --dry-run
```

It adds the local player to the desktop's own autostart
(`~/.config/autostart/pytv.desktop`; a LaunchAgent on macOS).  Both run
`~/.local/bin/pytv-autostart`, which starts `runPytv.sh` and logs to
`pytv-local.log`.  After a crash it starts it again 3 s later; after a
quit (exit 0) it stays off until the next start.  `touch
~/.pytv-autostart-off` keeps it off without removing anything.  `--login`
uses `raspi-config` on a Raspberry Pi (sudo asks); elsewhere it says
where your desktop's automatic login is.  Nothing outside your home is
changed except by `--login`.

### 6. A kiosk, start to finish

A new machine that plays the main website's channels on its own screen, e.g.
a Raspberry Pi running Raspberry Pi OS with the desktop, connected to the
internet, with about 7 GB free for the videos at 480p.

All of it is done on the kiosk.  You need your SSH login for the main server.

**1. Get PyTV.**

```bash
sudo apt install -y git
git clone https://github.com/bgencarelle/pytvProject.git ~/pytvProject
cd ~/pytvProject
```

**2. Install it and fetch the channels.**

```bash
bash sync.sh
```

It asks:

- *Install PyTV now?*  Yes; it takes a few minutes.
- *What is this machine?*  **A kiosk** (the default is a web server).
- *Picture size:* 480p suits a Pi.
- *The main server's address, its SSH port:* as you log in there.
- *A name for this machine:* one of its own, e.g. `kiosk1`.
- *By itself?*  Off unless you say so; then new channels arrive by themselves.
- *Log in there now?*  Yes: your login and your sudo password on the main
  server, this once.  From then on the kiosk has a key of its own.

The schedule comes first, then the videos.  If it breaks off, run it again:
it goes on where it was.

**3. Start by itself at boot.**

```bash
bash setup_autostart.sh --quality 480 --login
sudo reboot
```

The number must be the picture size chosen in step 2, or it looks for videos
that aren't there.  `--login` logs a Raspberry Pi in to its desktop without a
password; on another Linux, turn automatic login on in the desktop's settings.

**The picture breaks up, or the sound stutters?**  Quit PyTV (`q`), then on the
kiosk's own screen:

```bash
bash machine_check.sh
```

It tries out what suits the machine: whether the graphics chip decodes videos
without damaging them, the largest picture size with power to spare, and the
tightest sound timing without skips (a test picture and a low tone come up, a
few minutes in all).  Then it shows what it found and asks before it saves
anything.  The settings are this machine's own (`~/.config/pytv/machine.json`);
environment variables (`PYTV_LOCAL_QUALITY`, `PYTV_VIDEO_DECODER`,
`PYTV_AUDIO_TOLERANCE_MS`, `PYTV_AUDIO_SLAVE`) win over them.  Tearing by the
desktop can't be measured, so it asks how the test picture looked.

After the reboot the TV comes up by itself.  `i` shows what is playing:
`(480p copy)`.  To get new channels later: `bash sync.sh`, and Enter.
More: [autostart](#5-start-by-itself-an-installation-a-kiosk-a-pi),
[updates](#kiosks-and-other-web-servers-the-latest-channels-from-the-main-server).

---

## Browser player

The same channels can be watched in a web browser – on the TV itself
(kiosk), on a VPS-hosted site, or both.  The browser follows **the same
rules** as the local player, so instances stay in sync with each other:

* the Python server publishes its schedule (`/api/schedule`: the
  `channels.json` µs timelines and the resolved `REFERENCE_START_TIME`);
* each browser measures its clock offset to the server (`/api/time`);
* `web/player.js` computes positions with a line-for-line port of
  `ChannelManager.locate()` (checked by `utilities/test_schedule_conformance.py`);
* the guide channels (Guide, Today) are worked out by `web/guide_model.js`,
  which both players use – the browser as is, the local player through its
  line-for-line port `guide_model.py` (checked by
  `utilities/test_guide_conformance.py`): which videos fall where, the
  spans, the row in the box, the pages, the heights and the roll;
* every displayed frame is checked against the frame the schedule says is
  due; small errors are trimmed with playback rate, large ones re-seek.
  The local player is locked to the wall clock the same way.

```bash
python3 web_player.py --movies movies       # standalone server → http://host:8080/
```

While `main.py` runs, the player is also at `http://host:8080/player`.
Set `WEB_REMOTE_BROADCAST = True` (or start `web_player.py --remote`)
to let the web remote control browser players – leave it off
on public sites.  Browsers play MP4 and MOV (H.264 with AAC or PCM audio)
and WebM; MKV/AVI/FLV files generally need converting.

**It plays as soon as the page opens.**  Browsers allow sound only after
the viewer taps, clicks or presses a key, so it starts muted with a small
*tap for sound* sign; the first tap turns the sound on.  A
browser that allows sound at once has it from the start.  If a browser refuses even a muted start (an
iPhone in low power mode), the start screen asks for one tap.  That start
screen – the page's only "landing page" – is the `#start` block in
`web/player.html` (text) and `#start` in `web/player.css` (look).

**Guide and Today channels**: see *Guide channels* below – both players
show them.

**Start screen** (setup page, *Look & fonts*, under the Today channel;
saved in `movies/pytv.json` as `start`): what a viewer sees when the
browser wants a tap before it will play (an iPhone, or any browser that
refuses to play by itself, e.g. in Low Power Mode).  Its words (up to
three lines, "PyTV" by default), the hint under them, font, size and
colours (words, hint, background), the background one colour or a
gradient from top to bottom, with a few ready-made colour sets.  A
change reaches open players without a reload.  Browser player only.

Link options: `?ch=3` start on channel 3, `?ch=<name>` open a hidden
channel (the address bar follows channel changes, so a reload or a copied
link opens the channel on screen), `?cc=1|0` captions on/off, `?q=source|1080|720|480|360|180` fixed picture
quality (see *Lighter copies*), `?debug` sync diagnostics,
`?clock=auto|system|server` (see *Clock sync*).  Media is sent with `ETag`/`Last-Modified`, so browsers reuse
clips they already have.
`?remote=<name>` names the screen for remote controls (see *Remotes*).

Tap or click the right side of the screen (its outer 30 %) for the next
channel, the left side for the previous one, the middle to show the channel
badge; a moving mouse shows the arrow of the side it is over.  On phones and
tablets a swipe works too: left (or up) for the next channel, right (or
down) for the previous one.  The first tap, the one that turns the sound
on, only does that.

### Web page channels

A channel can be a web page – a live stream, an art piece, another site of
yours – shown by the browser player.  Add them on the setup page's
**Channels** tab (**+ web page**: a number, a name, an address – a bare
domain like `gencarelle.fun` gets `https://` in front), kept in
`movies/pytv.json`:

```json
"pages": [{"number": 30, "name": "Video Interleaving", "url": "https://gencarelle.fun"},
          {"number": 31, "name": "ASCII", "url": "https://gencarelle.fun/ascii", "hidden": true, "link": "ascii"}]
```

A page can be **hidden** (its box on the Channels tab), as a hidden
channel is: reachable only by its link, `/player?ch=<link name>`, until a
viewer has opened it, then at its number for that viewer – up/down, number
entry, the guides.  Its link name can't be one a hidden channel has.

Tuning to one plays the static while the page loads behind it (in an
iframe); the static ends when it has loaded, as for a video.  It is
**behind glass**: a clear pane over it takes every click, tap, scroll and
long press, and focus never stays in it, so the page gets none of the
viewer's input and keys, taps and remotes keep changing channel; it is
sandboxed (it can't open windows, send forms, go full screen or move the
player) and has no permissions (camera, microphone, location …) – except
**sound, which plays as if the page had been clicked**: the player hands
its own permission to play on to the page.  A browser that wants a tap
first (most phones and desktops) starts the player muted; the viewer's
first tap or key turns sound on, and the page starts again so it plays with
sound.  The player's volume and
mute keys don't reach the page's sound.  Leaving the channel
removes the page, so its connections close – a stream's viewer slot is
freed.  It is **live**: not on the schedule – the Guide and Today list
it as one entry that is always on, its words its address
(`gencarelle.fun/ascii`), marked LIVE – without a timeline id, and in step
across screens only if the page itself is.  Only pages that allow being shown inside another site work
(`X-Frame-Options` / `frame-ancestors`; many big sites refuse, your own
can allow it).  A page at a channel's or a guide's number is left out.
**The local player doesn't show page channels** (it is offline, without a
browser): they aren't in its lineup.
`python3 utilities/test_page_channel_browser.py [--url …]` plays one in
headless Chromium; `utilities/test_page_channel_glass.py` checks the glass
against a page that tries to take input, focus, sound and windows.

### Remotes: TV remotes, HDMI-CEC, IR on a Raspberry Pi

Channels are changed by GET requests to the player's server:

```
/action?cmd=next | prev | up | down       next / previous channel
/action?cmd=ch&n=12                       channel 12 (or n=<hidden name>)
/action?cmd=badge                         show the channel badge
/action?cmd=captions | info               captions on/off, info overlay
/action?cmd=vol_up | vol_down             volume ± 10 % (&step=1–100 for another step)
/action?cmd=volume&level=40               volume 40 % (0–100)
/action?cmd=mute                          sound off / on (&on=1 or &on=0 to set it)
```

Volume and mute are each screen's own (a browser keeps them for the next
visit); a volume change brings a muted screen's sound back, as on a TV.
They act on the videos, the cards' sounds and the static's hiss.  An
iPhone ignores a page's volume (its own buttons set it); mute works there.
A script on a kiosk's page can call `pytvAct({type: 'set_volume', level: 0.4})`,
`{type: 'adjust_volume', delta: -0.1}` or `{type: 'mute', on: true}`
(`on` left out: switched) – the same actions the commands send.

The answer is `{"ok": true, "screens": N}` – how many screens got it.

* **At home** (`web_player.py --remote`): anyone who can
  reach the server may send, to every screen.  The server listens on
  localhost, so that is the machine itself.
* **Public site**: off, unless *Look & fonts → Remote control* in the setup
  page makes a **remote key**.  Then a request needs `&to=<name>&key=<key>`
  and reaches only screens opened with `?remote=<name>`; other viewers
  can't be steered.  The page shows ready-made addresses; *New key* (and
  Save) stops the old one.  `WEB_REMOTE_KEY` in `config.py` is the same
  without the page.  The key is in the request address, so it is in
  nginx's access log – use HTTPS, and keep the log private.
* **Local player** (`main.py`): its web remote on :8080 takes the same
  commands (`ch` picks numbered channels only; `badge` does nothing there).

**Keys in the browser.**  The player reacts to what TV browsers, Android
TV boxes and HDMI-CEC already send as keys: arrows, Page Up/Down, Channel
Up/Down, next/previous track (also as media-session buttons), digits (`1`
then `2` → channel 12, as on a TV), OK/Enter/Info (badge), Subtitle
(captions), and Volume Up/Down/Mute where the TV passes them on to the
page (most keep them for their own volume).  So on many TVs and boxes the remote works with nothing set up.
With `?debug`, keys `1`–`6` keep their sync-tuning meaning (see *Controls*).

**`utilities/remote_bridge.py`** reads a remote on the Pi and sends the
presses to `/action`:

```bash
python3 utilities/remote_bridge.py --list                    # input devices
python3 utilities/remote_bridge.py --input auto --grab       # IR receiver(s)
python3 utilities/remote_bridge.py --cec                     # the TV's remote (sudo apt install cec-utils)
# a screen watching the public site, opened with ?remote=living-room:
python3 utilities/remote_bridge.py --input auto --url https://tv.example.com/action --to living-room --key <key>
```

* IR receiver (e.g. a TSOP38238 on GPIO 18): add `dtoverlay=gpio-ir,gpio_pin=18`
  to `/boot/firmware/config.txt`, reboot, then `sudo ir-keytable -p all -t`
  shows the remote's codes; load a keymap with `ir-keytable -w` (package
  `ir-keytable`).  The bridge reads the keys the kernel makes
  (`KEY_CHANNELUP`, `KEY_1`, `KEY_VOLUMEUP`, `KEY_MUTE`, …).  You need to be in the `input` group (or use sudo).
* `--grab` keeps the presses away from the browser, so the kiosk doesn't
  change channel twice (once from the bridge, once as a key).
* HDMI-CEC: the Pi's HDMI port takes the TV's remote when the TV's CEC
  setting is on (Anynet+, SimpLink, Bravia Sync, …).  Chromium often gets
  those presses as keys already; use `--cec` when it doesn't.
* LIRC instead: run curl from `irexec`, e.g.
  `config = curl -s 'http://localhost:8080/action?cmd=next'`.
* Run it at boot with a systemd unit, `ExecStart=/usr/bin/python3
  /home/pi/pytvProject/utilities/remote_bridge.py --input auto --grab`,
  `Restart=always`.

### Lighter copies (bandwidth)

1080p masters are heavy to stream.  Make lighter copies of every video the
channels play – 1080p, 720p, 480p, 360p and 180p, H.264, index first –
once on the server (again after adding videos; after Save the setup page says how many
lack copies):

```bash
.venv/bin/python utilities/web_copies.py               # make what is missing
.venv/bin/python utilities/web_copies.py --list        # what is there
.venv/bin/python utilities/web_copies.py --clean       # drop unused copies
.venv/bin/python utilities/web_copies.py --rungs 720,480 --crf 18   # only these sizes, finer
.venv/bin/python utilities/web_copies.py --rungs 360,180           # add the slow-line sizes
```

**Colour:** each copy's picture is tagged sRGB – in the H.264 stream and
in the MP4 header's colour box, which is the one Safari reads (the matrix
and range stay BT.709 / TV, as the original's).  Apple's browsers –
Safari, Chrome on macOS, iPhone and iPad – colour-manage video and show
the usual BT.709 tag lighter and washed out (the "gamma shift"); tagged
sRGB they show the colours as the local player does, which Linux,
Windows and Android browsers do either way.  Only the tag changes, never
the picture.  Copies made before are fixed on the next run (no
re-encode: the header's 2 bytes, or a quick rewrite for the oldest; after
a Save the setup page's run does it).
`utilities/color_test.py` writes a page (`utilities/testpages/`) with
colour bars, a frame of a video (`--video FILE --at S`) and the same
picture under four tags, to see on any device which looks like the local
player; `--remove` takes it away.  The website doesn't show it: `--serve`
does, on this machine only (`--host ADDR`: for a phone on the same
network), with the timecode page `hlstest.html`, until Ctrl-C.

Picture quality is `--crf`: lower is finer and bigger.  18 is about
indistinguishable from the original, 20 (the default) very close, 23
x264's usual.  Copies made at another setting are made again on the next
run; the old copy plays until its replacement is ready.  Each size also has
a ceiling for its busiest moments (1080p 8, 720p 4, 480p 1.5 Mbit/s, 360p
700 and 180p 250 kbit/s, set in `RUNGS` at the top of the script); copies
made under another ceiling are also made again.  360p and 180p are for slow
lines – where a viewer starts, and where a weak phone signal stays – so
their sound is made lighter too (AAC at 96 and 64 kbit/s) when the
original's is heavier; the other sizes copy it untouched.  All sizes of a
video come out of one pass, at x264's `veryfast` speed (about twice as fast
as `medium`; `--preset medium` packs the files a little tighter if time
doesn't matter).  Sizes smaller than a copy the video already has are made
from that copy – 360p and 180p from its 480p one – rather than from the
original: far less to read and decode, and still checked against the
original.  If that copy turns out damaged (it won't read cleanly, or no
longer matches the original), the sizes are made from the original
instead and the damaged copy is made again with them (shown as `again:`).
A line says which video it is starting on (`making 360p, 180p
of … from its 480p copy …`), one more as each size is done.  One Ctrl-C
stops a run cleanly and keeps the copies already made – to keep it going
after you log out, run it in `tmux`, with `| tee -a web_copies.log` for a
log; `tail -f web_copies.log` from another terminal follows it.

They go in a folder of their own, `pytv-copies`, each named after its
original and in the same folders, so you can always see what a copy is
a copy of:

```
/srv/films/Interviews/Marker 01/01_a.mov
  → pytv-copies/srv/films/Interviews/Marker 01/01_a.mov [720p].mp4
  → pytv-copies/srv/films/Interviews/Marker 01/01_a.mov [480p].mp4
  → pytv-copies/srv/films/Interviews/Marker 01/01_a.mov [captions].srt
```

(With the copies next to the originals' folder, e.g. `/srv/pytv-copies`,
the start they share is left out: `pytv-copies/films/Interviews/…`.)  The
setup page marks the folder *copies made by web_copies.py* and each copy
*copy of …* with its original; copies can't be added to channels (add
the original – its copies come along) and searches skip them.  Copies
made by older versions, named by a number (`2930500511672991-720.mp4`)
in the hidden `movies/.web/` or `.pytv-copies`, are renamed on the next
run, folder too – nothing is made again, and a run stopped half-way
loses nothing.

Sync is kept: only the picture is re-encoded,
every frame keeps its timestamp and the audio is copied untouched (a copy
that does not line up with its original is thrown away, not used).  It
runs at low priority, one copy at a time (`--jobs 2` for more), so the
players carry on.  Every video gets every size, even one whose original
is already light, so each video has the same set of files (a picture is
never enlarged: the "720" copy of a 576-line original stays 576 lines).

**Where the copies go, and disk space.**  The copies take many GB.  On the
first run the script asks where to keep them: in `movies/pytv-copies/`,
or in a folder next to the originals (`pytv-copies` in the parent of
their folder, on their disk), showing how much is free on each.  Either
way `movies/.web` is where the players find them: a link to that folder.  Move them later, copies already made included, with
`--copies-dir DIR` (it checks there is room first; stop it and run it
again to carry on – the copies stay in use until all are moved):

```bash
.venv/bin/python utilities/web_copies.py --copies-dir /mnt/storage/pytv-copies
```

The script keeps 5 GB free on the copies' disk (`--min-free GB`): it
starts no video without room for its copies plus that, and stops encoding
(deleting the half-made copies, keeping the finished ones) if the disk
gets within half of it.  Only one run at a time: a second one says so and
stops.

#### How the browser picks the picture size

The browser player picks the size by itself.  Viewers have no setting for it.
Clips without a copy are sent as they are.

**Where it starts.**  It starts on 480p, on every device.  If there is no 480p
copy, it takes the next smaller one.  It starts on another size in these cases:

- **480p was too much** for this browser's connection in the last 24 hours:
  it starts on 360p.  This is forgotten as soon as the connection proves 480p.
- **Data saver, or a 2G or 3G network:** it starts on the smallest copy and
  stays there.
- **The browser reports a connection under 1 Mbit/s:** it starts on the smallest
  copy, and can go up from there.
- **A bigger size was proven** by this browser's connection in the last
  30 minutes: it starts on that size.

**When it goes up.**  It checks three things first:

1. **The computer.**  A computer that is too slow skips some of a video's
   pictures.  At the size playing now, that may be 4 % at most.  If the browser
   says a size won't run smoothly, that size isn't tried.
2. **The connection.**  It must carry twice what the bigger size needs, in two
   tests in a row.  One test is enough if it carries four times as much.
3. **The last 30 seconds.**  The video must not have frozen.

A fast connection can skip a size, for example from 480p straight to 1080p.

**How far it goes up.**  A phone gets 480p at most.  A tablet usually gets
720p, and a large one 1080p.  A computer gets the biggest size its screen can show, up to your originals.

**When it goes down.**  It does so quickly, in any of these cases:

- The video arrives more slowly than it plays.
- The picture is still loading after about 3 seconds, or 8 for the
  first video of a visit.
- A video took more than 4 seconds to load.  The first of a visit doesn't count.
- It freezes twice in 30 seconds.  One freeze is enough within a minute of going
  up, or when the connection barely carries the size.

If the video's own loading has shown how fast the connection is, it goes
straight to a size that fits.  After a freeze, the bigger size waits 30 seconds.
The wait gets longer each time it freezes again, up to 4 minutes.

**A slow computer gets a smaller size too**, however good its connection.

- When it skips 15 % of the pictures or more for 10 seconds, it goes down a size.
  The smallest it goes to for this reason is 360p.
- Just after going up it looks more often, and notices within 2 to 4 seconds.
- The next visit starts on the smaller size.  The bigger one is tried again
  after 10 minutes, then after 1, 6 and at most 24 hours.
- If no smaller size runs better, the size isn't the problem.  It goes back to
  the first one and leaves it alone for a day.

**How the size changes.**  Most browsers load a copy in short pieces.  The next
pieces simply come in the new size, in the middle of a video.  Safari, and every
browser on an iPhone or iPad, loads it another way (HLS).  There, a bigger size
is loaded out of sight and then takes over, and a smaller one comes with the
next load.  Originals are always loaded whole.

**For testing,** add one of these to the player's address, for example
`https://tv.example.com/?q=480`:

- `?q=480` keeps one size (`source`, `1080`, `720`, `480`, `360` or `180`).
- `?mse=0` turns the loading in pieces off.  `?mse=1` turns it on in Safari too.

The tests are `utilities/test_change_speed.py`, `test_bigger_picture.py` and
`test_slow_computer.py`.

#### On a slow connection

- **It learns how long a video takes to load** on that device.  It prepares a
  new channel that far ahead, so the video starts at the right moment.
- **The static runs on until the new channel plays**, up to 8 seconds longer.
  After that, and whenever the screen waits for a video, a *tuning* sign shows.
  The channel buttons work all the while.
- **A load that fails is started again.**  So is one that stops answering for
  10 seconds, or for three times the usual load time if that is longer.  If
  nothing at all has come after about 2.5 seconds, it asks once more (after 1.5
  for the first video of a visit).
- **An iPhone begins at the right place, without a jump.**  Its first jump into
  a video often never ends, so the HLS playlist says where to begin (`&t=`,
  `EXT-X-START`).  `?start=0` turns this off.
- **`?debug` logs the server's side too.**  The `S` lines in `client-debug.log`
  show when each video request came in and when it was sent.  A request that
  isn't there never reached the server.

#### Who is watching, messages and connections

- **Who is watching what**: the setup page's **Watching** tab – the players
  open now, the channel each is on and for how long, and the connections in
  use, and each player's address (shown, kept nowhere).  (`/api/status` behind it answers only the browser
  signed in to the setup page; anyone else gets *404 Not found*.)  A **Save
  that moves the schedule** – videos added, taken out, another order – asks
  first when somebody is watching a channel it changes: what is on is worked
  out from the fixed start point, so their picture jumps.
- **A message on all screens** (same tab; `notice.py`): words of yours in
  the middle of every screen, over whatever plays – “Service going down at
  22:00” – for a time or until you take it down.  Its size and colours are
  yours; no Save needed.  A local player shows the ones written on its own
  machine's setup page; for the website's too, set `PYTV_NOTICE_URL`
  (`config.NOTICE_URL`) to `https://<your site>` – asked every
  30 s, nothing else depends on it.
- **Who is connecting** (`traffic.py`): the web player writes one line a
  minute to `traffic.log`, none while nobody is there – connections open
  (and the most at once, of how many), connections **refused** because it
  was full, visitors, pages opened, requests, errors, MB of video.  A line
  with `!` is one address with 30 connections at once or 600 requests in
  that minute (a school or an office can look like that too); it is written
  shortened, nginx's own log has it in full.  `tail -f traffic.log`
  follows it.  At most 5 MB, plus one older file.

#### Limiting and comparing sizes

**Best picture** (setup page, *Look & fonts*, saved in `movies/pytv.json`
as `max_quality`) limits the picture size for the whole site: *the best there is* (the
default) or one of the copies there are – the list shows each size and how
many videos have it, e.g. *720p copies – 595 of 595*.  With 720p chosen
nobody gets more than 720p, whatever the line, the screen or a `?q=` link
asks for – the server sends the copy itself.  A video without a 720p copy
plays its next smaller one (its smallest, if all it has are bigger); one
with no copies at all plays its original.  Open players switch on Save.

To compare the sizes, open the player in the browser you're signed in to the
setup page with, while the setup page is running (*Look & fonts → Trying it
out* has a link): there **q** steps through auto, original and each size
of copy there is, reloads the clip on screen, and says which file the server really
sends for it (e.g. "480p copy", "original (no 480p copy)", "720p copy,
original deleted").  **i** shows the info, with the quality in use and
when it changes size and why: `↑ 720p in ~3 s (the 480p already loaded plays first)`,
`↑ 720p: test 1/2 in 4 s, needs 4.1 Mbit/s`,
`top: 720p (the site's best)`.
Viewers don't get the key: the server only offers it to a browser holding
the setup page's sign-in (its cookie), and only while that page runs.
The local player plays the originals (or the copy of one that was deleted),
unless its `LOCAL_QUALITY` names a size: then it plays that size of copy (below).

#### The local player playing copies (a Raspberry Pi)

The copies are not only for browsers: a local player can play them too,
which a Pi decodes far more easily than 1080p originals.  Set the size in
that machine's `config.py` (or env `PYTV_LOCAL_QUALITY=480`):

```python
LOCAL_QUALITY = "480"      # "source" (the default): the originals
```

Each video then plays its copy of that height, else its next smaller copy,
else its lightest one, and its original if it has no copies or the
original is no bigger than that height.  A copy of an original changed
since it was made is out of date and isn't played.  The copies keep every
video's timing, so the schedule, the timeline id and the sync with other
players are the same as with the originals; captions are the original's.
The `i` overlay says what plays (`(480p copy)`, `(original)`), and – as
the browser's – the player itself: the picture's size, frame rate and
format, the screen and its shape, the position against the schedule,
frame timing, chrony, and the last channel change (its fades, how far its
sound led its picture, its loudness).  It is a
setting of each machine, not of the site: a Pi at 480 and a PC on the
originals show the same channels, in step.

#### Deleting the originals (copies only)

Once a video's copies are made, its original may go: PyTV then uses the
copies in its place, with nothing to switch on.  The video stays in its
channel, in the same place, with the same length (measured from the
original and kept in `pytv-copies/index.json`), so the schedule doesn't
move; its captions are kept beside its copies too.  The setup page marks
it *copies only* (pointing at the copy it plays); Save, the service's restart and new playlists keep it.

```bash
.venv/bin/python utilities/web_copies.py --rungs 720,480 --deletable > deletable.txt
```

lists the originals whose copies (of those sizes, at the current `--crf`),
length and captions are all there, one per line, and says why the rest
aren't ready yet (the script deletes nothing).  Check the list, then e.g.
`xargs -d '\n' rm -- < deletable.txt`.  Deleting whole folders is fine
too, captions and all.  (`--deletable` first records the lengths and
captions of copies made before; that can take a few minutes the first time.)

What goes with the originals:

* the *source* quality: viewers get at most the biggest copy (720p if you
  only made 720 and 480 – add `1080` to `--rungs` first for a full-HD one);
* making copies again – another `--crf`, a new size, a remake: the
  copies stay as they are;
* `--clean` for a video taken out of every channel deletes the last copy
  – after that it is gone for good.

Until then it can always be found again and put in any channel: the
setup page lists a deleted original where it was – in its old folder
(tagged *copy only*; a folder deleted whole is still there, tagged
*copies only*, and its **+ folder** still works), in **Find**, and all
together under **copies only (N)** next to the library buttons, with the
folder each was in.  Add it like any video; the channel links to its old
place and both players play its copy, with the recorded length and
captions.

Putting an original back where it was makes PyTV use it again.

### On a server (VPS), behind nginx

`setup_server.sh` installs the browser player as a service, gently
hardened, in the same style as videoInterleaving's `setup_nginx.sh` – and
both can share one server without needing each other:

```bash
bash bootstrap.sh                                      # as your normal user
bash setup_server.sh --domain tv.example.com --movies movies
sudo certbot --nginx -d tv.example.com                 # HTTPS, once DNS points here
```

* `pytv-web` (systemd) runs `web_player.py` as your user on
  `127.0.0.1:8180` (all interfaces with `--no-nginx`), sandboxed (`NoNewPrivileges`, `ProtectSystem=full`, …),
  restarts on failure, logs to `pytv-web.log` (rotated).
* nginx site `/etc/nginx/sites-available/pytv` – its own file, never
  `default_server`; GET/HEAD only, version hidden, remote control off
  (unless you make a remote key – see *Remotes*).
  Re-running the script keeps certbot's SSL lines and adds the
  HTTP→HTTPS redirect.  It also turns on **HTTP/2** for https (certbot
  leaves it off): over HTTP/1.1 a browser opens at most 6 connections to
  a site, and the player keeps several open (the live stream, two
  videos, a speed test) – past 6 a new video waits for a free one and
  the channel looks stuck loading.  Over HTTP/2 they share one.  After
  running certbot yourself, run the script once more (`--certbot` does
  it by itself); an nginx without HTTP/2 is left as it was.  To check:
  `curl -sI --http2 https://tv.example.com/ | head -1` says `HTTP/2`.
* Domains, as in videoInterleaving's script: a re-run keeps every name
  the site has; `--add-domain NAME` adds one, `--domain` /
  `--replace-domain NAME` replaces them all (repeat either for several).
  The script then says which names the certificate doesn't cover yet (or
  covers but the site dropped) and prints the one certbot command that
  updates the same certificate to exactly the site's names;
  `--certbot` runs it (each name's DNS must point here first):

  ```bash
  sudo ./setup_server.sh --add-domain tv.another-domain.org --certbot
  ```

  No `www.` names are added by themselves – add one like any other if its
  DNS exists.
* Next to videoInterleaving: give PyTV its own (sub)domain.  It avoids
  videoInterleaving's ports (8080, 1978, 1980, 2323, 2324, 2423, 2424,
  8888, 8890) and never touches its site, service or log files.
* ufw: installed if missing, given the same rules as videoInterleaving's
  setup scripts (Nginx Full, 1978, 1980, 2323, 2324, 2423, 2424, 8080,
  8888) plus SSH on every port sshd listens on and PyTV's port (8180),
  then turned on.  `--no-ufw-enable` only adds the rules (as
  videoInterleaving does); `--no-ufw` leaves the firewall alone.
  `--no-nginx` sets up only the service, listening on all interfaces at
  `http://<server>:8180/`; `--dry-run` shows everything first.
* one address gets at most 100 connections at once (nginx; an office or a
  school behind one address: about 50 viewers), and the player's server
  takes 1000 in all.  An address that asks for 5 things the site never had
  (`/wp-login.php`, `/.env` …) within 10 min is blocked for a day, on ports
  80 and 443 (fail2ban's jail `pytv-nonsense`; unban with
  `sudo fail2ban-client set pytv-nonsense unbanip <IP>`).  On a site
  already set up: `sudo bash setup_server.sh --limits-only` adds just these
  (`--dry-run` shows them first);
* fail2ban guards SSH (5 failed logins in 10 min → 1 h ban; unban with
  `sudo fail2ban-client set sshd unbanip <IP>`), and unattended-upgrades
  installs security updates.  Existing settings for either are kept;
  `--no-hardening` skips both.  SSH password/root-login settings are left
  for you to change once key login works.

### Audio sync

What makes several TVs work together is that their **sound** lines up – a
few ms apart already sounds phasey, ~20 ms is an echo.  Both players are
built for that and measured with real audio (`utilities/audio_sync_test.py`).
**Installations use local players** (`main.py`), at whatever
`LOCAL_QUALITY` each box manages – the measurements, their limits and what
to try for tighter sync are in [docs/SYNC.md](docs/SYNC.md).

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

#### A video that isn't there

A video of the schedule that this machine doesn't have – not fetched
yet, on a disk that isn't plugged in – **keeps its place and its length**:
for that time both players show the card “Missing video” (“Please stand by”,
with the person and the question; change it on the setup page's *Cards* tab,
where “next” means the missing video), and everything after it plays when it
plays everywhere else.  The channel's timeline id stays the same.  Once the
file is there it plays again by itself (the local player within seconds, the
website within a minute).  Its length is in
`channels.json`, so it holds on any machine.  Taking a video out on the setup
page takes its time out too, as ever.  The setup page marks the ones that
aren't there; `channels_sync.py missing` lists them.

#### A channel without videos, and hold songs

An empty channel can be there on purpose: open it on the setup page (*Channels*)
and tick **no videos on purpose – show the card**.  It then shows that card
(“Hold”, or another template) all the time.  Give the card a sound on the
*Cards* tab and tick **repeat**: a **hold song**, round and round.  Its place
comes from the schedule, so every screen, local or web, plays the same moment
of it.  The card “Missing video” can have one too.  In `channels.json`:
`"hold": true`, or a template's name; in a template: `"loop": true`.

#### Kiosks and other web servers: the latest channels from the main server

A kiosk runs the local player.  It needs the internet for its clock (chrony)
and to fetch changed channels.  Another PyTV web server can fetch them the
same way: rsync over SSH, nothing on the website.
Setting a kiosk up from nothing: [step by step](#6-a-kiosk-start-to-finish).

On the kiosk or backup server: `bash sync.sh`.  It asks everything it
needs: a web server or a kiosk (and its picture size), the main server's
address and SSH port, a name for this machine, and whether to get the latest
by itself, every night at 04:00 or every 5 minutes (**off** unless you say so).  Then it logs in to the main
server once, as you do with `ssh` (or shows a line to run there), so this
machine is let in.  It installs what is missing (PyTV itself, programs, the web
server, the setup page) if you say so, and fetches the channels.

Whenever something changed: `bash sync.sh` again, and Enter (`--now`: no
question).  For scripts: `utilities/sync_client.py --help`.  The last run by
itself: `pytv-update.log`.

**Two servers for the viewers.**  Both play the same, by the clock, so a page
elsewhere can send each viewer to either.  Edit on one; on the other, `bash
sync.sh` every 5 minutes, so a Save is there soon.  Such a page, to adapt and
put on any web space: [docs/entry_page.html](docs/entry_page.html).

On the main server, `sudo bash machines.sh` shows which machines may fetch and
when each last asked, and takes one off.

**What a machine can do there.**  Each has a key of its own, made on it, for
one shared account, `pytv-sync`.  That account has no password and no files;
each key is tied to one program (`sync_server.py`), which sends the list of
channel files and files of that list, and refuses everything else: no login, no
other file, nothing changed.  So whoever takes a kiosk could fetch the channels
until you take it off, and nothing more.

**The schedule comes first**: a small file, so the machine is in step again
within seconds.  Then the videos it lacks, the smallest first; each plays as
soon as it is here, and the card “Missing video” holds the time of the others.
A run that broke off goes on where it was.  Players pick everything up by
themselves.

A kiosk gets the size it plays, without hidden channels.  A web server gets
what its viewers may be sent, up to the best picture set on the main site,
hidden channels too; its channels and site settings become the main site's at
each update that brings something new – changes made there are lost (its remote
key and passwords stay its own).  A channel taken off the main site stays on
the other machines until you remove it there.

#### The same channels on both (copy channels)

In step also means the *same channels*: the same videos, in the same order,
with the same lengths and cards.  The setup page (Look & fonts → **Copy
channels**) exports them all as one small zip – the channels and their
settings, each video's length, cards, the site's settings (not the remote
key), the fonts and sounds they use – but not the videos: copy those to the
other machine yourself (rsync, a disk).  **Import** the zip there: each
video is found again in the library folders (at the same path, or the same
path under another folder, or by name and size), and every channel is checked – "same timeline" means it plays
in step with the machine it came from.  The import shows what it found
first and changes nothing until you press *Import these channels*; no video
is ever removed.  Without a browser (a Pi):

```bash
python3 utilities/channels_sync.py export channels.zip                    # on the server
python3 utilities/channels_sync.py import channels.zip --library /media/videos          # a look
python3 utilities/channels_sync.py import channels.zip --library /media/videos --apply
python3 utilities/channels_sync.py ids          # each channel's timeline id, to compare
python3 utilities/channels_sync.py compare A B  # two channels.json (or movies folders): the first differences
```

**With the videos** – some channels, some sizes (a Pi that has none of the
videos and plays the 480p copies, say).  An export with videos is a
folder, not a zip, since the files are big; put it on a USB disk, or
`rsync -a` it:

```bash
python3 utilities/channels_sync.py sizes                     # what each choice weighs
python3 utilities/channels_sync.py export /media/usb/pytv --videos 480
python3 utilities/channels_sync.py export /media/usb/pytv --videos 720,480 --channels 1,2,EMC
python3 utilities/channels_sync.py export /media/usb/pytv --videos source --channels 3
# on the other machine
python3 utilities/channels_sync.py import /media/usb/pytv            # a look
python3 utilities/channels_sync.py import /media/usb/pytv --apply
python3 utilities/channels_sync.py diff /media/usb/pytv              # what plays differently here
```

**Machine to machine**: `bash sync.sh` does all of this over SSH, for a kiosk
or another web server – see *Kiosks and other web servers* above.

- `--channels`: all (the default), some or one – `1`, or `EMC` for a hidden
  channel (`~EMC` too).
- `--videos`: `none` (the default: the zip alone), `source` (the
  originals), one or more copy sizes (`480`, `720,480`), `copies` (every
  size there is), `all` (every size and the originals) or `web` (what the
  browser player sends).  `--static` adds the
  local player's static video, `--list` lists every file.

The folder holds `channels.zip` (as above), `copies.json` (each video's
entry from `movies/.web/index.json`, only the sizes exported, with its
length and captions), `pytv-copies/` (the copies, named as in
`movies/.web`) and, with `source`, `originals/`.  Files are hard-linked
when the folder is on the same disk, else copied; one already there with
the same size is skipped, so an interrupted export or import can just be
run again.  A size some videos haven't got is reported (`25 video(s) have
no 1080p copy`), not made up.

The import puts the copies into this machine's `movies/.web` and adds
them to its index, keyed by where each video is here; the originals go
into `--originals-to` (default `movies/library`) and are found there.  A
video whose original is nowhere here becomes **copy only**: it plays from its copies,
with the exported length and captions – as an original deleted after its
copies were made (see *Deleting the originals*).  Its channel still has
the same timeline id.  Copies this machine made itself are kept; a copy
of an original that here is another file (another size) isn't added.
Then set `LOCAL_QUALITY` (see *The local player playing copies*) to the
size you brought.

From an export with more than that machine needs, `--quality` brings only
what it plays: `--quality 480` the 480p copies (else the next smaller
size; the original where it is no bigger than 480, and then not its
copies), `--quality source` the originals.  The originals are copied
into `--originals-to` (default `movies/library`); with
`--originals-in-place` they are linked where they are in the export
folder instead (keep that disk plugged in).  The dry run says which:

```bash
python3 utilities/channels_sync.py import /media/usb/pytv --quality 480 --apply
python3 utilities/channels_sync.py import /media/usb/pytv --quality source --originals-in-place --apply
```

**What a folder of videos lacks**: `missing` checks a plain folder – a USB
disk of videos, not an export – against the channels, and writes nothing:

```bash
python3 utilities/channels_sync.py missing /media/usb/videos --bundle /media/usb/pytv --quality 480
python3 utilities/channels_sync.py missing /media/disk-a /media/disk-b --quality source --json
```

- The channels are an export's (`--bundle`, a zip or an export folder),
  else this machine's movies folder (`--movies`); `--channels` picks some.
- `--quality` (default this machine's `LOCAL_QUALITY`) decides what is
  needed, as the local player chooses it: at `480` the 480p copy of each
  video (the original only where it is no bigger), at `source` the
  originals.  The copies' names and sizes come from the export's
  `copies.json` or this machine's `movies/.web/index.json`; a zip alone
  knows no copies, so it needs the originals.
- The folders are searched all the way down, dot files and folders left
  out, each folder once (a link can't loop).  A file is found by the
  longest tail of its path, else by name and size if one file alone has
  them; two or more are listed as *ambiguous*, and a file of the right
  name but another size is pointed out.
- It prints the found and missing counts and sizes, then every missing
  file with its size and the channels that need it.  Exit 0 when nothing
  is missing, 1 when something is missing or ambiguous, 2 for bad input;
  `--json` for a script.

**What plays differently here**: `diff` (and the end of every import, here
and on the setup page) lists per channel what each video plays on this
machine next to what it plays on the one it came from, and the videos
missing here or of another length, e.g. on a Pi with `LOCAL_QUALITY = "480"`:

```
hidden Jasper            25 × 480p copy here (original there)  ✓ same timeline
```

The setup page's *Copy channels* exports and imports the zip alone; under
it, it shows this command and what each choice of videos weighs.

The timeline id is also in each player's info (**i**): the local player's
overlay shows `timeline …` next to the total length, the browser's info
panel too.  Same id, same reference time (`config.py`) and clocks kept
together (chrony, below) = the same frame on both.  File names sort the
same way on every machine (Unicode-normalised).

```bash
sudo apt install pulseaudio pulseaudio-utils gstreamer1.0-pulseaudio
pip install playwright && playwright install chromium     # for "browser"
python3 utilities/make_test_media.py --audio-sync          # → test_audio/
python3 utilities/audio_sync_test.py local local
python3 utilities/audio_sync_test.py local browser
python3 utilities/audio_sync_test.py browser browser --channel 2
```

### Testing two real devices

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
   boxes at different `LOCAL_QUALITY` together (see [docs/SYNC.md](docs/SYNC.md)).  Sound is pink noise; the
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

### Clock sync (chrony)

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

---

## Guide channels (both players)

Two channels show the schedule instead of a video: the **Guide** (what is
on and coming up, as a cable programme guide) and **Today** (the whole
day, hour by hour).  Both players show them, the same at the same moment:
the same rows, cells, words, sizes, pages and roll.  Change one on the
setup page and both players follow; change how one is worked out in the
code and a test fails until the other player does the same (see *Keeping
the two the same*).

**Guide channel** (setup page, *Look & fonts*, saved in `movies/pytv.json`
as `guide`): a channel of its own that shows what is on and coming up.
It is laid out like a cable programme guide: the words at the top, a
"now on" box, a bar of times (the clock, then columns of a round length –
5, 10, 15 minutes … – starting at the one we are in), and a grid with a
row per public channel and a cell per video, as long as it plays, the one
on now highlighted and a line at the present moment.  A cell that started
before the grid has ◂, one that runs past its end ▸.  Its words come from
the video's file name (*Words for each video*, the same `{person}`,
`{phrase}`, `{marker}`, `{who}` as a title's second line, from *Names and
phrases*; the **Put in** buttons add them where the cursor is, and an
example shows what the first videos would say; a video with none of them
shows its file name).

- **The grid**: each cell has its first line (the name) in bold over its
  second (the question); words get as big as their cell allows, on up to
  three lines, and are cut short (…) only below a size that can be read.
  Rows share the screen; when they don't all fit, the grid rolls up
  slowly, round and round, the same on every screen.
- **Said once**: when videos next to each other share a line (one person
  asked many questions, or one question put to many people), that line
  runs once across them all, over each video's own line.
- **Now on**: a box above the grid takes each channel in turn (every 8 s,
  its row outlined) – its name and question in full, on now (with the
  minutes left) and next.  With few channels it gets the room the rows
  don't need.
- **Its look**: the words at the top (empty: its name), Century
  Schoolbook or its bold, a size (every word scales with the screen) and six colours,
  with ready-made ones (Night blue, Yellow on black, …), shown in a small
  picture as you change them.  Bold and italic words use the font's own Bold and Italic files (see
  *Fonts* below).
- **Hidden channels a viewer has opened** (`?ch=<name>`, remembered in
  that browser) get a row of their own, in italics, at their number, for
  that viewer only.
  (The local player: see below.)
- **How much time it shows**: *fit the videos* (the default: about five
  videos of the usual length across, so the words fit) or 5 minutes to
  4 hours; cells too thin for words are left plain.
- **Its number**: as set, or after the last channel (0, or when a channel
  has that number).  It is silent, has the first channel's badge, and is
  in channel up/down like any other – in both players, and from either
  remote.

**Today channel** (setup page, *Look & fonts*, under the guide; saved in
`movies/pytv.json` as `today`): a second guide channel, for the whole day
where the guide is for what is coming up soon.  It shows today, midnight
to midnight on the viewer's clock: the date and the clock at the top, a
column per channel (the guide's channels, hidden ones the viewer opened
too) and a row per hour, listing what starts in that hour, its time in
the accent colour.  Videos in a row that share a line (one person, many
questions, or one question, many people) are one entry, that line alone;
a channel whose videos share none has an entry per video, its first line
in bold and its second under it.  One still playing from before (◂) is
listed again only at midnight and in an hour where nothing else starts
on that channel.
Hours already gone are dimmed, the hour we are in is outlined and the
video on now is lit.  A day taller than the screen rolls up slowly: it
starts at what is on now, waits a moment, then goes on through the day
and round again; with more channels than fit across (about four on a wide
screen), the columns turn over every 20 seconds (1/2, 2/2 by the date).
It has its own number (0: after the last channel and the guide), name,
words for each video, font, size and colours, as the guide.  Only the
display: the schedule, and what each channel plays when, is the same.
Both players show it.

### In the local player

Tune to a guide channel's number, or reach it with channel up/down (the
arrow keys, the web remote, `/action?cmd=ch&n=23`), as in the browser.
Static plays on the way in and out as for any channel; the video stops
and the guide is silent.  It wears the first channel's badge, and the
`i` overlay says GUIDE or TODAY, how many channels it lists and how much
time it shows.  Captions and titles are off on it.

- **Hidden channels**: a browser lists the hidden channels its viewer has
  opened.  The local player can't know those, so it lists the ones named
  in `config.py`:

  ```python
  GUIDE_HIDDEN = ["EMC"]          # hidden channels the local guide lists too
  ```

- **How it is drawn** (`local_guide.py`): with Pillow, in parts – the
  title, the box, the bar of times, each row of the Guide, each hour of
  Today.  A part is drawn again only when what it shows changes (the box
  every 8 s, a row when a video ends), on a thread of its own, the old
  one staying up meanwhile; each frame only moves the parts (the roll)
  and the line at the present moment.  The guide is drawn while the
  static plays, so it is ready when the static ends.  On this machine a
  frame takes under 1 ms; how smooth it is on a Raspberry Pi can only be
  told on the Pi.
- **A Save on the setup page** reaches it as it reaches the channels: the
  rows, words and look are read again.

### Fonts

Every word is Century Schoolbook, plain or bold; those two are all the setup
page offers.  A setting that names another font is read as the nearer of the
two.  The files, looked for in this order:

```
movies/fonts/CenturySchoolbookRegular.ttf     movies/fonts/CenturySchoolbookBold.ttf
movies/fonts/CenturySchoolbookItalic.ttf      movies/fonts/CenturySchoolbookBoldItalic.ttf   (the guides' italics)
C059-Roman.otf, C059-Bold.otf                 in movies/fonts, else the system's (fonts-urw-base35, bootstrap.sh installs it)
```

The first four are Monotype's: they are not in this repository, a clone or a
kiosk's update brings them along (check their licence before serving them
publicly).  C059 is a free Century Schoolbook.  A letter the font has no shape
for (the ◂ ▸ marks) comes from DejaVu Sans, as in the browser.

Words are measured the way Chrome measures them (whole-pixel, hinted
letter widths – Pillow's *basic* layout), so a name fits, wraps or ends
in "…" at the same place in both players.

### Keeping the two the same

What the guides show is worked out in one place, `web/guide_model.js`:
which videos fall in which cell, the lines videos share, the time
columns, the channel in the box, the sizes of every part, the pages and
the roll, Today's hours and entries.  The browser uses it as it is;
`guide_model.py` is a line-for-line port of it, with the same names
(`snake_case`), which the local player uses.  Only the drawing differs
(HTML in `web/player.js`, Pillow in `local_guide.py`).

```bash
python3 utilities/test_guide_conformance.py movies     # needs node
```

runs both on the real schedule and on made-up channels, at many moments
(midnight, the hour, clock changes in six time zones), screen sizes and
numbers of channels, and lists every answer that differs (`0 mismatches`
when they agree).  To change how a guide behaves: change
`web/guide_model.js`, make the same change in `guide_model.py`, and run
the test.  A change made to one side only fails it.

---

## Display

`display.py` opens a GLFW window and draws with ModernGL, as
videoInterleaving does.  GStreamer hands over each frame at its native size
in the decoder's own I420 layout; the GPU converts it to RGB, scales it and
letter-boxes it (honouring non-square pixels, e.g. 4:3 SD) inside the
site's screen shape (`Display.set_shape`, black around it).  Overlay and
pause-card text is drawn with Pillow into small cached textures.

* Context: desktop OpenGL 3.3 core (macOS, PCs), else OpenGL ES 3.x over
  EGL (Raspberry Pi 4/5 and other Mesa boards).  Older GPUs that only have
  GLES 2 (Raspberry Pi 3 and earlier) are not supported.
* Needs a desktop session (X11 or Wayland) – e.g. Raspberry Pi OS desktop,
  or a labwc kiosk like videoInterleaving's.  Booting to the text console
  without any display server is not supported.
* Fullscreen uses the monitor's current mode; the resolution is never
  changed.  `VSYNC` (config) waits for the display refresh.
* `VIDEO_FORMAT = "RGBA"` makes GStreamer convert colours on the CPU
  instead, if a driver ever mis-renders I420.

---

## Backups (`backup.sh`)

`bash backup.sh` backs up a library and brings a backup back.  It asks
what to do:

1. **Back up the settings** – a small
   `pytv-settings-<computer>-<date>.tar.gz`: `movies/pytv.json` (looks,
   guide, presets, names and phrases, groups, card templates …),
   `movies/channels.json` (every channel, hidden ones too), the library's
   links to the videos' folders, card pictures, fonts and sounds, and the
   videos' captions (`.srt`, beside them or in `subs/`).  No videos.
2. **Back up the settings and the videos** – the same, and
   `pytv-videos-<computer>-<date>.tar` beside it: every video the channels
   play (stored in the library, or where its links lead) and
   `movies/static_video.mp4`.  It says how big that will be and how much
   room there is first.  The lighter copies are asked about: they can be
   made again with `utilities/web_copies.py`.
3. **Import settings** from a settings backup into this library: all of
   it, only the site settings (`pytv.json`, fonts, sounds) or only the
   channels.  The settings there now are backed up first
   (`pytv-settings-before-import-…`, which is the way back).  Each channel
   in the backup ends up as it was then; channels here that the backup
   doesn't have are kept unless you say to clear them.  Videos are never touched.
   It tells the player, as a Save does, and says which videos aren't on
   this computer.  Backups from before `channels.json` (with channel
   folders) work too.
4. **Put the videos back** from a videos backup, each to where it was (the
   library's own into the library); a file already there is kept.

The library is the one the `pytv-web` service plays (else
`PYTV_MOVIES_PATH`, else `movies`); `--movies DIR` gives another.  Backups
go to `pytv-backups` beside the media: in the parent of the folder the
channels' videos are in, on their disk – where `utilities/web_copies.py`
puts `pytv-copies`, and beside that folder when it is there (copies in
`/mnt/storage/pytv-copies`: backups in `/mnt/storage/pytv-backups`).  When the videos are all stored in the
library itself, or that place is too high up (`/`, `/mnt`) or can't be
written, they go beside the library (`/home/you/pytvProject/pytv-backups`).
`--to DIR` gives another place, e.g. a USB disk; when there isn't room
for the videos, it asks for one.  Imports offer the newest backups there,
or take any path.  A `.tar` is an archive
like a zip that keeps links as links and very large files whole; every
Linux and Mac opens it, and Windows 10 and later or 7-Zip.  Run it as the
user the library belongs to, or with `sudo` to put files back outside the
library (they then belong to the library's owner).  The backups stay on
this computer: copy them off it yourself, e.g. with `rsync` from your own.  Close
the setup page before an import, or reload it afterwards.

To move to a new server: back up with 2, copy both files over, install
PyTV there (`bootstrap.sh`, `setup_server.sh`), then run `backup.sh` with
3 and 4.  The links lead to the same places as before, so put the videos
back first (4) or keep the same folders.

---

## Headless / VPS testing & benchmarks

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
are in [docs/SYNC.md](docs/SYNC.md).  `python3 utilities/test_schedule_conformance.py`
checks the browser and Python schedulers agree, and
`python3 utilities/test_guide_conformance.py movies` the two guides (both
need `node`).
`--gl` adds off-screen OpenGL drawing (see above: on a machine without a GPU
its CPU cost is software rendering, which a real GPU does for free).
`--cores N` restricts it to N cores to approximate weaker hardware; an ARM
VPS (e.g. 2 vCPU) is the closest stand-in for a Raspberry Pi.

---

## Controls

`← / → / Space` — change channel  
`i` — toggle info overlay (in the browser its first line has the version
playing, `clip` – that video's own rate – and `line` – the viewer's
connection, as measured last – `load`, how long a video takes
to get ready on this device, and `change`, how long the last channel
change took until the picture was clear)  
`c` — captions on / off  
`m` — sound off / on  
`+` / `−` — volume up / down, 10 % a press  
`f` — toggle fullscreen  
`q / Esc` — quit (local player)

`↑ / ↓`, Page Up/Down, Channel Up/Down — change channel  
`0`–`9` — browser: type a channel number  
Enter / Info — browser: show the channel badge

Web remote: `/action?cmd=next|prev|toggle|captions|mute|vol_up|vol_down|quit`,
`/action?cmd=ch&n=N` and `/action?cmd=volume&level=0–100` (see *Remotes*).

---

## Extending PyTV

For remotes, `/action` and `utilities/remote_bridge.py` (see *Remotes*) are
usually enough.  Inside the local player, add new inputs (e.g. GPIO) by
posting actions to the central EventManager:

```python
from events import EventManager

def on_ir_code_received(code):
    if code == "KEY_CHANNELUP":
        action = {"type": "switch_channel", "to": "next"}
        EventManager.post(action)
```

---

## License

TBD
