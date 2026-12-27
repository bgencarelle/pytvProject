# Copy channels to another machine by hand

For kiosks and backup servers, `bash sync.sh` is easier: see
[Kiosks and backup servers](KIOSK.md).  This page is for everything else, such as a
USB disk.

## Export and import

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
or another web server – see [Kiosks and other web servers](KIOSK.md#get-the-latest-channels-from-the-main-server).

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
copies were made (see [Deleting the originals](COPIES.md#deleting-the-originals)).  Its channel still has
the same timeline id.  Copies this machine made itself are kept; a copy
of an original that here is another file (another size) isn't added.
Then set `LOCAL_QUALITY` (see [The local player playing copies](COPIES.md#the-local-player)) to the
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
together ([chrony](TECHNICAL.md#clock-sync-chrony)) = the same frame on both.  File names sort the
same way on every machine (Unicode-normalised).
