# Kiosks and backup servers

A kiosk is a screen that plays the channels of your main server.  A backup server
is a second website with the same channels.  Both get them with `bash sync.sh`.

## Set up a kiosk, step by step

Any computer can play the main website's channels on its own screen: a Mac, a
Raspberry Pi (4 or newer) with the desktop, or Debian / Ubuntu with a desktop.  It needs
the internet and about 7 GB free for the videos at 480p.

```bash
git clone https://github.com/bgencarelle/pytvProject.git
cd pytvProject
bash kiosk.sh
```

(No git yet?  Linux: `sudo apt install git`.  A Mac first needs
[Homebrew](../README.MD#watch-on-this-computer), which brings it.)

It installs PyTV, gets the channels and the videos, and plays.  It asks:

- *Picture size:* 480p suits a Pi.
- *The main server's address, its SSH port:* as you log in there.  Is the main server
  down right now?  Give the backup server's.
- *A name for this machine:* one of its own, e.g. `kiosk1`.
- *Get the latest by itself?*  Off unless you say so.
- *Log in there now?*  Yes: your login and your sudo password on the main
  server, this once.  From then on this computer has a key of its own.
- *A backup server?*  If you have one: it is asked when the main one is down, and it
  has to let this computer in once too.
- *Play by itself whenever this computer starts?*  Yes for a kiosk.  A Raspberry Pi's
  desktop then logs in without a password; on another computer, turn automatic login on
  in its settings.

The schedule comes first, then the videos.  If it breaks off, run `bash kiosk.sh`
again: it goes on where it was.

**After that,** `bash kiosk.sh` gets what is new and plays.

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

`i` shows what is playing: `(480p copy)`.
More: [autostart](#start-by-itself),
[updates](#get-the-latest-channels-from-the-main-server).

## Set up a backup server, step by step

You need a second server with Debian or Ubuntu, and your SSH login for the main
server.  Do all of this on the second server.

1. Install git:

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

4. Install PyTV and fetch the channels:

   ```bash
   bash sync.sh
   ```

5. Answer its questions.  For "What is this machine?", choose **a backup web
   server**.  Say yes when it offers to set up the web server.  That also turns on
   a firewall; SSH stays open.
6. Give it an address of its own.  The name must already point to this server:

   ```bash
   bash setup_server.sh --add-domain tv2.example.com --certbot
   ```

**Change channels only on the main server.**  Changes made on the backup are
replaced at its next update.

## Start by itself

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

## Get the latest channels from the main server

A kiosk runs the local player.  It needs the internet for its clock (chrony)
and to fetch changed channels.  Another PyTV web server can fetch them the
same way: rsync over SSH, nothing on the website.
Setting a kiosk up from nothing: [step by step](#set-up-a-kiosk-step-by-step).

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
put on any web space: [docs/entry_page.html](entry_page.html).

**When the main server is down**, a kiosk with a backup server asks that one.  It
takes the backup's channels only if they are not older than its own, and videos it
lacks.  A main server that answers but refuses (you took the machine off) is not
"down".  Set it with `bash sync.sh`, *change the settings*.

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
