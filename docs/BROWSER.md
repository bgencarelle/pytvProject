# The browser player

## How it works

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

**Guide and Today channels**: see [Guide channels](GUIDES.md#guide-and-today) – both players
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
quality (see [how the browser picks the size](COPIES.md#how-the-browser-picks-the-picture-size)), `?debug` sync diagnostics,
`?clock=auto|system|server` (see [Clock sync](TECHNICAL.md#clock-sync-chrony)).  Media is sent with `ETag`/`Last-Modified`, so browsers reuse
clips they already have.
`?remote=<name>` names the screen for remote controls (see [Remotes](REMOTES.md#remotes)).

Tap or click the right side of the screen (its outer 30 %) for the next
channel, the left side for the previous one, the middle to show the channel
badge; a moving mouse shows the arrow of the side it is over.  On phones and
tablets a swipe works too: left (or up) for the next channel, right (or
down) for the previous one.  The first tap, the one that turns the sound
on, only does that.

## Web page channels

A channel can be a web page – a live stream, an art piece, another site of
yours – shown by the browser player.  Add them on the setup page's
**Channels** tab (**+ web page**: a number, a name, an address – a bare
domain like `art.example.org` gets `https://` in front), kept in
`movies/pytv.json`:

```json
"pages": [{"number": 30, "name": "Video Interleaving", "url": "https://art.example.org"},
          {"number": 31, "name": "ASCII", "url": "https://art.example.org/ascii", "hidden": true, "link": "ascii"}]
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
(`art.example.org/ascii`), marked LIVE – without a timeline id, and in step
across screens only if the page itself is.  Only pages that allow being shown inside another site work
(`X-Frame-Options` / `frame-ancestors`; many big sites refuse, your own
can allow it).  A page at a channel's or a guide's number is left out.
**The local player doesn't show page channels** (it is offline, without a
browser): they aren't in its lineup.
`python3 utilities/test_page_channel_browser.py [--url …]` plays one in
headless Chromium; `utilities/test_page_channel_glass.py` checks the glass
against a page that tries to take input, focus, sound and windows.
