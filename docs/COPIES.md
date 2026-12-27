# Smaller copies

Big videos are slow to send over the internet, and hard work for a small
computer.  PyTV can make smaller copies of them.  Your originals stay as they
are.  A copy is exactly as long as its original, so all screens stay in step.

**On a server** set up with `setup_server.sh`, new videos get their copies by
themselves after each Save.  Anywhere else, make them yourself:

```bash
.venv/bin/python utilities/web_copies.py
```

This can take hours.  Press Ctrl-C to stop.  Run it again to go on where it
stopped.  To see which copies there are:

```bash
.venv/bin/python utilities/web_copies.py --list
```

**Disk space.**  The copies take many GB.  The first run asks where to keep them.
It always leaves 5 GB free.  To move them to a bigger disk later, name the new
folder:

```bash
.venv/bin/python utilities/web_copies.py --copies-dir /mnt/storage/pytv-copies
```

**Which size viewers get.**  They start on 480p.  The player goes up when the
computer and the connection can manage it, and goes down quickly when they
can't.  To set a limit for everyone, use **Best picture** on the setup page's
*Look & fonts* tab.

## Making the copies

1080p masters are heavy to stream.  Make lighter copies of every video the
channels play – 1080p, 720p, 480p, 360p and 180p, H.264, index first –
once on the server, and again after adding videos.  A server set up with
`setup_server.sh` does this by itself after each Save (`pytv-copies.log`):

```bash
.venv/bin/python utilities/web_copies.py               # make what is missing
.venv/bin/python utilities/web_copies.py --list        # what is there
.venv/bin/python utilities/web_copies.py --clean       # drop unused copies
.venv/bin/python utilities/web_copies.py --rungs 720,480 --crf 18   # only these sizes, finer
.venv/bin/python utilities/web_copies.py --rungs 360,180           # add the slow-line sizes
```

### Colour

Each copy's picture is tagged sRGB – in the H.264 stream and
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

### Picture quality and sizes

Picture quality is `--crf`: lower is finer and bigger.  18 is about
indistinguishable from the original, 20 (the default) very close, 23
x264's usual.  Copies made at another setting are made again on the next
run; the old copy plays until its replacement is ready.  Each size also has
a ceiling for its busiest moments (1080p 8, 720p 4, 480p 1.5 Mbit/s, 360p
700 and 180p 250 kbit/s, set in `RUNGS` at the top of the script); copies
made under another ceiling are also made again.  360p and 180p are for slow
lines, such as a weak phone signal, so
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

### Names and places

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

### Sync

Sync is kept: only the picture is re-encoded,
every frame keeps its timestamp and the audio is copied untouched (a copy
that does not line up with its original is thrown away, not used).  It
runs at low priority, one copy at a time (`--jobs 2` for more), so the
players carry on.  Every video gets every size, even one whose original
is already light, so each video has the same set of files (a picture is
never enlarged: the "720" copy of a 576-line original stays 576 lines).

### Disk space

The copies take many GB.  On the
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

## How the browser picks the picture size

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

### On a slow connection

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

### Comparing sizes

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
unless its `LOCAL_QUALITY` names a size: then it plays that size of copy (see [the local player](#the-local-player)).

## The local player

A small computer plays 480p copies far more easily than big originals.  To try
it once:

```bash
PYTV_LOCAL_QUALITY=480 bash runPytv.sh
```

To start that way every time the desktop starts:

```bash
bash setup_autostart.sh --quality 480
```

Press `i` while a video plays.  It says `(480p copy)` or `(original)`.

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

## Deleting the originals

You can delete an original once its copies are ready.  Its channels go on as
before, with the copies.

**Be careful:** this can't be undone without a backup.  Viewers then get the
biggest copy at most, and PyTV can't make new copies of that video.

This lists the originals that can go.  It deletes nothing:

```bash
.venv/bin/python utilities/web_copies.py --rungs 720,480 --deletable > deletable.txt
```

Read `deletable.txt` before you delete anything.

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
