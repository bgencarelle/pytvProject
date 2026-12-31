# The setup page

The setup page is where you choose what plays and how it looks.  Your channels
change only when you press **Save**.

**Open it:**

```bash
.venv/bin/python configure.py
```

Then open the link it shows.  Keep that link to yourself: anyone who has it can
change your channels.

**On a website's server,** the page usually [stays open all the time](#always-on).
Log in to the server and run this in the PyTV folder.  It prints two links.
Open the one with your website's address on your own computer:

```bash
.venv/bin/python configure.py --show-link
```

The page has five tabs.

**1. Channels: what plays**

1. On the left, find your videos.  Press **movies**, **home** or **whole
   computer**, or type a folder and press **Go**.
2. On the right, press a channel you already have.  For a new one, press
   **+ channel** and confirm its number.
3. Press **+** next to a video to add it.  **+ folder** adds every video in a
   folder.  For videos you put in that folder later, press **Add new videos…**
4. Press **Save**.  To close the page as well, press **Finish & close**.

A video can be in several channels.  Videos play in the order of their names,
and "Marker 2" comes before "Marker 10".

You can also do this here:

- **+ hidden** makes a channel that people can only find through its link.
- **+ web page** shows [another web page as a channel](BROWSER.md#web-page-channels).
- **Time shift** runs a channel some hours ahead or behind.
- **Clone…** makes a second channel with the same videos.
- **select…** renames, renumbers or removes several channels at once.
- **Make channels from these folders…** builds many channels in one go.

**2. Channel looks: how one channel appears**

Pick a channel at the top.  Then set its captions, its number on the screen, its
title, the cards between its videos, and what a change to it looks like.
Ready-made looks take one click, and **Undo** takes a click back for 10 seconds.

**3. Cards: what shows between videos**

A card can say what just played and what comes next.  Start from a ready-made
one: **Classic**, **Card only**, **Up next** or **Black**.

**4. Look & fonts: the whole site**

Here are the shape of the screen, the static, the colour of the captions, the
[guide channels](GUIDES.md#guide-and-today), the start screen and the best
picture size.  You can also copy the channels to another machine, without the
videos.

**5. Watching: who is there**

It shows how many people are watching, and what.  You can also put a message on
all screens, for example before you switch the server off.

**Captions:** put an `.srt` file with the same name next to the video.

**A video marked "slow start"** loads slowly in Safari.  This lists such videos:

```bash
.venv/bin/python utilities/faststart.py
```

This repairs them, without any loss of quality:

```bash
.venv/bin/python utilities/faststart.py --fix
```

The rest of this page explains every button and setting.

## Opening the page

This opens the page:

```bash
.venv/bin/python configure.py
```

These options can be added:

- `--library ~/Videos` adds a button for that folder.
- `--library-only` offers only `movies/` and the `--library` folders.
- `--stay` keeps the page open all the time.

The page closes by itself after 30 minutes without use.

### On a server

On a server set up with `setup_server.sh` it prints a link like
`https://tv.example.com/setup/?t=…` – open it from any computer.  The
page is only there while `configure.py` runs, and only with the link's
token; press **Finish** and it is gone (it also closes itself after 30
idle minutes).

### Always on

**Always on** (`--stay`): the page runs next to the player for good –
no **Finish & close**, no closing when idle, and the **same link every
time** (kept in `.setup-token`, a month-long cookie keeps a bookmark of
`…/setup/` working).  On a server, `sudo ./setup_server.sh --setup-always`
installs it as the `pytv-setup` service; get the link with
`.venv/bin/python configure.py --show-link`, replace it (the old one
stops working) by restarting with `--new-link` once.  Turn it off with
`sudo systemctl disable --now pytv-setup`.  Anyone with the link can
change the channels, so keep it to yourself.

### What a Save does

**Save updates the browser player by itself**, open screens included:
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

### Where the channels are kept

The channels are in `movies/channels.json`.  A video there is named by its
place in `movies/library` (see
[One place for the videos](#one-place-for-the-videos)).  The last 20 versions of the file are kept in
`movies/.channels/`.  Channel folders of older versions (`movies/chan_01` …)
are read into it once, when it isn't there yet, and left as they are.

### One place for the videos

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

### The five tabs, and presets

**Channels** is the content: the library, which videos
each channel plays, its number, name and groups.  **Channel looks** is
how each channel appears – pick a channel (or a group) at the top, then
its presets, cards between videos, captions, badge and title, names and
phrases and channel change, one section each.  **Cards** makes the
templates for the cards between videos.  **Look & fonts** is for the whole
site.  **Watching** shows who is there.  Every preset has the same control: a row of buttons, one per
preset (ready-made ones first, then yours with a dashed edge and ✎ to
rename, ✕ to delete).  One click applies it; the one the channel matches
now has a ✓; **Undo** in the bar at the bottom of the page takes it back
(for 10 s).  **+ save this as a preset** asks for a name right there and
keeps what the channel has now.

## Channels tab

### Add a folder

**+ folder** adds every video in a folder, sub-folders included, as they are
now; videos put in it later are added with **Add new videos…**, below.  **+ each video** lists
them one by one instead, so some can be left out.

### Find videos

**Find** lists every video in the folder you are in, and all folders
below it, whose name contains what you type: `hugo`, `Marker 2` (a number
matches only itself – not Marker 20), `01_*`.  The **≈** button on a
video looks for its neighbours: for `01_hugo_H264_Marker 2.mov` the same
interviewee (`01_hugo`) or the same question (`Marker 2`), searching the
folder above.  Add the ones you want, or **+ add all**.  Found videos are
named `<folder> - <file>` in the channel, as “Make channels from these
folders” names them, so they play in folder order (Marker 1, 2 … 10).

### The order of the videos

Order within a channel is *natural* – numbers by value, so “Marker 2”
plays before “Marker 10” and “ep9” before “ep10” – at every folder level.

### Make channels from folders

**Make channels from these folders…** (shown in a folder of folders)
builds channels in one go.  For interviews kept as one folder per
question (`Marker 01/01_hugo_….mov`, …):
* channel 1: every video in question order; channel 2: every video in
  interviewee order (the leading number of each file name, `01_`, is the
  interviewee – the pattern is editable);
* a **hidden channel** per interviewee, named after the word after the
  number (`hugo`).  Every video is still stored once.

### Add new videos

**Add new videos…** (above a channel's videos) finds the videos put in that
channel's folders since, and in new folders beside them that are named alike
(`Marker 27` after `Marker 26`).  New means: in no channel yet.  It shows them
first – a line for each person, or for each video without a number – and the
channels they go in, each with a tick to take away.  **Add**, then **Save**.

- Each video gets its place by the channel's own way of naming (question by
  question, person by person, plain file names, a folder added whole).
- Every channel that plays (nearly) all of those folders gets them, whichever
  you started from; one person's or one question's channel only its own.  A
  channel that is a selection is left alone.
- Someone new gets a hidden channel with the looks of the person before, if at
  least half of the others have one.  A renamed hidden channel is recognised.
- What is there already keeps its name and its order.

### Add a person to an interview project

**Add a person…** (shown in a folder of loose answers named like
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

### Hidden channels

**Hidden channels** have a name and a number.
Nobody finds one by channel up/down, by typing its number or by
`?ch=<number>` – the browser player opens it only by its link,
`/player?ch=<name>` (e.g. `https://tv.example.com/player?ch=hugo`; the
page shows each one's link).  **Once a viewer has opened it by its link,
it is theirs**: that browser remembers it, and from then on finds it at
its number in channel up/down, by its number and in the guides – other
viewers still don't.  **Any channel can be hidden and shown again**: the
**hidden** box beside its number hides it (asking for the name in its
link; it keeps its number) and shows it again – its videos, looks and
card go with it, on Save.  Rename
them in the page.  The local player doesn't show hidden channels.

### Channel name

**Channel name** (per channel): shown in the channel buttons, in the
player's info (`i`) and wherever its badge says `{name}`.

### Channel number

**A channel's number**: the box beside *Channel* above its videos –
type another number and the channel moves there on Save, with its videos,
card, settings, groups and the clones that follow it.  A number another channel has offers to swap
the two.  For many at once, see [Several channels at once](#several-channels-at-once).

### Several channels at once

**Several channels at once:** **select…** (next to *+ hidden*) turns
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

### Groups

**Groups** (above the channel buttons): *All*, *Numbered* and *Hidden*
are made for you; **+ group** makes your own (e.g. *Interviewees*), and
ticking channels in its panel (Channels tab) picks the members.  With a
group open on the Channel looks tab, apply a whole-channel, badge, title
or names & phrases preset to all of it, or copy the open channel's
everything, badge look, title look, captions, card, cards between videos or
channel change to every member.  Your groups
are kept in `movies/pytv.json` and follow channels you renumber or rename.

### Time shift

**Time shift** (per channel, on the Channels tab next to its name):
hours and minutes **ahead** of the clock or **behind** it, up to 30 days
(`"shift"` in seconds in `channels.json`).  A channel 6 h ahead shows
now what it would show in 6 hours; every player – both kinds, and the
guide's row for it – adds the same shift, so they still agree to the
frame.  Its button shows ⏱ and the shift; the player's info (`i`) shows
it too.

### Clone a channel

**Clone…** (Channels tab): a new channel – a number, or a name for a
hidden one – with the same videos (so the same order and timeline) and the same looks,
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

### Videos marked "slow start"

Videos marked **slow start** keep their index at the end of the file;
Safari then loads them slowly.  Fix them losslessly (no re-encode):

```bash
.venv/bin/python utilities/faststart.py               # list them
.venv/bin/python utilities/faststart.py --fix         # rewrite them, index first
```

### A video that isn't there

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

### A channel without videos, and hold songs

An empty channel can be there on purpose: open it on the setup page (*Channels*)
and tick **no videos on purpose – show the card**.  It then shows that card
(“Hold”, or another template) all the time.  Give the card a sound on the
*Cards* tab and tick **repeat**: a **hold song**, round and round.  Its place
comes from the schedule, so every screen, local or web, plays the same moment
of it.  The card “Missing video” can have one too.  In `channels.json`:
`"hold": true`, or a template's name; in a template: `"loop": true`.

## Channel looks tab

### Presets for a whole channel

**Channel presets** (*Whole channel*, first on the Channel looks tab):
**+ save this as a preset** keeps everything a channel has except its videos and its
name – its cards between videos, the card image, captions, the badge and the
title (look and words), the channel change and the metadata block's
names and phrases (each video's own line stays) – in `movies/pytv.json`.
Choose one to give a channel all of it at once, or apply it to a whole
group; deleting a preset leaves channels as they are.  A card image outside the library is
left out of a preset.

### Cards between videos

**Cards between videos** (per channel, Channel looks tab; `"cards"` in
`channels.json`): which template shows **between videos** (or none –
back to back), **at the end of a sub-folder** (the next video is in
another folder), **when the person changes**, **when the question
changes** (the marker number) and **after every Nth video**.  The first
that applies wins, in that order.  A card's length is part of the
schedule, so both players stay in sync; they pick up a change after
Save.  A channel without its own choice has the Classic card (*Pause cards between videos* of older versions, `PAUSE_CARDS` in
`config.py`, still decides for those).  The **card image** is a
png/jpg/webp found in the library list (browse to it, or type part of
its name in **Find**) and set with its **card** or **card for all**
button.  Copy new images to the server first, e.g. into `movies/`.
Kept in `movies/cards/`.

### Channel badge

**Channel badge** (per channel, with a live preview): the words shown
when someone tunes in – `CH {n}` by default, `{n}` being the channel
number and `{name}` its name, so e.g. `CH {n} · {name}` – and its font (the same list as
captions), size, colour, box behind it (colour, opacity), place (corners,
top/bottom middle, centre) and whether it stays on screen.  **Presets**
apply a ready-made look (Classic, Clean white, Lower third, Title card,
Teletext, Corner bug) or one you saved with **+ save this as a preset** (kept in `movies/pytv.json`, offered on every channel); a preset
changes the look and keeps each channel's own words.  Both players draw
the same badge.  Untick **show the badge** to have none (e.g. when the
title below says it all).

### Title

**Title** (per channel, off by default, drawn in the badge's preview):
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

### Second line under the title

**Second line – under the title, from the file name** (per channel): who is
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

### Names, phrases and lines (metadata)

**Metadata** (per channel, saved in `channels.json` as `"meta"`): the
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

### Captions

**Captions:** a video's `.srt` (same name, next to it or in a `subs`
folder beside it; case, punctuation and words like `H264` may differ) is
shown as captions in both players, from the same parsed cues.  Per
channel: on/off, size (% of the screen height) and the font.
The words on the video – captions, titles, cards, the guides, the start
screen, messages – are **Century Schoolbook or its bold**, nothing else
(see [Fonts](GUIDES.md#fonts)); captions, titles and cards are yellow (`#fbde15`) with a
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

## Cards tab

**Card templates** (*Cards* tab, kept in `movies/pytv.json` as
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

## Look & fonts tab

The guide channels and their settings are described under
[Guide channels](GUIDES.md#guide-and-today).

### Screen shape

**Screen shape** – the TV's shape, in the browser player and the
local one: 4:3 (the default, `SCREEN_ASPECT` in `config.py`), 16:9,
3:2, 1:1, any width : height, or the whole window; and the **picture**
in it: whole (black bars) or filling it (edges cut).  The picture,
static, cards, guide, captions and badge stay inside the shape, black
around it.

### Channel change

**Channel change** – what viewers see and hear while the next channel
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
Checked by `utilities/test_static_gl.py` (against the reference
renderer) and `test_static_live.py`.  A "static" change is tuned in as a broadcast
receiver does it (`tuning_model.py`, drawn by
`utilities/plot_tuning.py`): the channel left fades into the snow and
hiss, rolling, over `audio_fade`; the next comes through it at its
place in the schedule, its sound a little before its picture, colour
last – every change a little different (`PYTV_TUNE=0`: the snow
alone).  The browser tunes in the same way (`web/tuning.js`, the
model's twin – `utilities/test_tuning_twin.py` checks they agree;
`test_tune_browser.py` checks it in Chromium; `?tune=0`: the snow
alone).  An iPhone can't fade a video's volume, so there each sound is
cut where it crosses half way; the picture and hiss are the same.  On old graphics such as a Raspberry Pi 3 (or with
`PYTV_GPU_STATIC=0`) it plays `movies/static_video.mp4` instead,
or the short one in `media/` if there is none, rendered from the site look the same way: after changing the look, run
`python3 utilities/make_static.py` again (`--interactive` asks for length, TV
standard, lines, codec and file first – Enter keeps the usual;
a 2-minute loop, ~80 MB,
160 lines and 50 pictures a second for PAL, stored to be easy to decode;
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
(also as presets).  `make_static.py --standard pal|ntsc|none` tries one in the
loop without the setup page.

### Best picture

**Best picture** (setup page, *Look & fonts*, saved in `movies/pytv.json`
as `max_quality`) limits the picture size for the whole site: *the best there is* (the
default) or one of the copies there are – the list shows each size and how
many videos have it, e.g. *720p copies – 595 of 595*.  With 720p chosen
nobody gets more than 720p, whatever the line, the screen or a `?q=` link
asks for – the server sends the copy itself.  A video without a 720p copy
plays its next smaller one (its smallest, if all it has are bigger); one
with no copies at all plays its original.  Open players switch on Save.

How a size is picked: [the copies in detail](COPIES.md#how-the-browser-picks-the-picture-size).

## Watching tab

### Who is watching

**Who is watching what**: the setup page's **Watching** tab – the players
open now, the channel each is on and for how long, and the connections in
use, and each player's address (shown, kept nowhere).  (`/api/status` behind it answers only the browser
signed in to the setup page; anyone else gets *404 Not found*.)  A **Save
that moves the schedule** – videos added, taken out, another order – asks
first when somebody is watching a channel it changes: what is on is worked
out from the fixed start point, so their picture jumps.

### A message on all screens

**A message on all screens** (same tab; `notice.py`): words of yours in
the middle of every screen, over whatever plays – “Service going down at
22:00” – for a time or until you take it down.  Its size and colours are
yours; no Save needed.  A local player shows the ones written on its own
machine's setup page; for the website's too, set `PYTV_NOTICE_URL`
(`config.NOTICE_URL`) to `https://<your site>` – asked every
30 s, nothing else depends on it.

### The log of connections

**Who is connecting** (`traffic.py`): the web player writes one line a
minute to `traffic.log`, none while nobody is there – connections open
(and the most at once, of how many), connections **refused** because it
was full, visitors, pages opened, requests, errors, MB of video.  A line
with `!` is one address with 30 connections at once or 600 requests in
that minute (a school or an office can look like that too); it is written
shortened, nginx's own log has it in full.  `tail -f traffic.log`
follows it.  At most 5 MB, plus one older file.
