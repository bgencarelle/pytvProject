# Guide channels and fonts

## Guide and Today

Two channels show the schedule instead of a video: the **Guide** (what is
on and coming up, as a cable programme guide) and **Today** (the whole
day, hour by hour).  Both players show them, the same at the same moment:
the same rows, cells, words, sizes, pages and roll.  Change one on the
setup page and both players follow; change how one is worked out in the
code and a test fails until the other player does the same (see [Keeping
the two the same](#keeping-the-two-the-same)).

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
  [Fonts](#fonts)).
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

## In the local player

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

## Fonts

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

## Keeping the two the same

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
