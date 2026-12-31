# PyTV – A Time-Synchronized TV Emulator

PyTV is a multi-channel TV emulator that synchronizes playback using a shared, internal time source.  
It is conceived as a *self-portrait*: every frame is calculated from one fixed “birth” timestamp (`REFERENCE_START_TIME`) in **config.py**.

---

## The idea

PyTV is a television station, not a video player.

- Everything begins at one moment: 17 November 1978, 07:11 in New York.
- From that moment and the time now, PyTV works out what each channel is showing.
- So everyone on a channel sees the same thing at the same moment. It doesn't matter if they
  watch on a TV or a phone, or where in the world they are.
- Nobody can pause or rewind. You switch on, and join what is already on.
- After its last video, a channel starts again with the first.

The screens don't talk to each other. They only need the same channels and the right time.

This also means:

- If you add, remove or replace videos, that channel's schedule moves. What is on right now may jump.
- The starting moment is in `config.py`. It must be the same on every machine.

## Start here

PyTV plays your own videos as TV channels. What do you want to do?

- [Watch on this computer](#watch-on-this-computer): the best way to begin. The steps are just below.
- [Set up a kiosk](docs/KIOSK.md#set-up-a-kiosk-step-by-step): a screen that plays another PyTV server's channels.
- [Set up a website](docs/SERVER.md#set-up-the-website-step-by-step): people watch in their browser.
- [Set up a backup server](docs/KIOSK.md#set-up-a-backup-server-step-by-step): a second website with the same channels.

### Watch on this computer

You need:

- A Mac, or a computer with Debian, Ubuntu or Raspberry Pi OS and a desktop.
  A Raspberry Pi must be a 4 or newer.
- An internet connection, to install PyTV and to keep the clock right.
- A few videos. MP4 files are the safest choice.

**On a Mac, do this first:**

1. Open the Terminal app. You find it in Applications, under Utilities.
2. Install Homebrew, which gets the programs PyTV needs. The command is at the top of
   [Homebrew's website](https://brew.sh/). Copy it, paste it into Terminal and press Return.
   It also installs git.
3. At the end, Homebrew may show "Next steps" with a few commands. Run those too.
   Without them, PyTV can't find Homebrew.
4. Close Terminal and open it again. Then go on with step 2 below.

**On Linux, start here:**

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

4. Install PyTV and everything it needs. This takes a few minutes.
   If it asks for your password, nothing shows while you type.
   Wait for "Bootstrap Complete!":

   ```bash
   bash bootstrap.sh
   ```

5. Start the setup page, then open the link it shows in your browser:

   ```bash
   .venv/bin/python configure.py
   ```

6. On the setup page, press **home** and open the folder with your videos.
7. Press **+ channel**. It asks for a channel number: press **OK** to take the one it suggests.
   Then press the **+** button next to each video you want.
8. Press **Finish & close**, then **OK**, then **Copy into the library**.
   The page says "Saved and closed."
9. Start PyTV:

   ```bash
   bash runPytv.sh
   ```

The left and right arrow keys change the channel. The `q` key quits.
Next time, you only need steps 3 and 9.

A video may already be partway through when you start. That is [the idea](#the-idea).

## Everyday tasks

Run the commands below in the PyTV folder. In a new terminal window, go there first:

```bash
cd ~/pytvProject
```

### Edit your channels

You edit channels on the setup page, in your browser. It looks the same everywhere.
Only the way to open it differs.

**On this computer:**

1. Run this in the PyTV folder:

   ```bash
   .venv/bin/python configure.py
   ```

2. Open the link it shows.

**On your website:**

1. Log in to the server, with your own user name and address:

   ```bash
   ssh you@server
   ```

2. Go into the PyTV folder there:

   ```bash
   cd ~/pytvProject
   ```

3. Get the links to the setup page:

   ```bash
   .venv/bin/python configure.py --show-link
   ```

4. On your own computer, open the link that has your website's address in it. Bookmark it:
   it stays the same, so next time you don't need to log in. Keep it to yourself, because
   anyone who has it can change your channels.

If step 3 says "No always-on link yet", run it again without `--show-link`.
That page closes when you press **Finish & close**, or after 30 minutes without use.

**Now make your changes.** Press the channel's number on the right, then:

- **Add a video:** press **+** next to it on the left.
- **Remove a video:** press **✕** next to it. The file itself stays.
- **Rename the channel:** type in the **name** box, above its videos.
- **Change its number:** type another number in the box beside **Channel**, above its videos.
- **Remove the channel:** press **Remove channel**. Its videos stay.
- **Make a new channel:** press **+ channel**.

Nothing changes until you press **Save**. PyTV and open browsers then change over by themselves.
The [setup page guide](docs/SETUP_PAGE.md) explains everything else.

**Do you have more than one PyTV?** Each one has its own channels. A change on your computer
doesn't reach your website by itself. You can [copy channels over](docs/COPY_CHANNELS.md).
Don't edit on a kiosk or backup server, because its next update replaces your changes.
Edit on the main server instead.

### Add videos to an existing channel

1. Put the new videos in a folder inside `movies/library`.
   To send a folder from your own computer to a server, run this on your computer:

   ```bash
   rsync -a --progress "New videos" you@server:pytvProject/movies/library/
   ```

2. [Open the setup page](#edit-your-channels).
3. On the right, press the channel's number.
4. On the left, press **movies**, open **library**, and then the folder with the new videos.
5. Press **+** next to each new video. **+ folder** adds a whole folder.
6. Press **Save**.

The videos play in the order of their names. To put one in a certain place, give it a fitting
name first, such as `03 Beach.mp4`. Open players change over within seconds, and what is on may jump.
Kiosks and backup servers get the new videos with their next `bash sync.sh`.

### Updating channels: new videos sorted into folders

Do this when your channels were made with **Make channels from these folders…**, and new videos
have arrived in those same folders. An example is an interview project with one folder for each
question, and a number for each person:

```text
movies/library/Interviews/Marker 01/24_petra_Marker 1.mov
movies/library/Interviews/Marker 01/subs/24_petra_Marker 1.srt
movies/library/Interviews/Marker 02/24_petra_Marker 2.mov
```

**1. Put the files in place.** Skip this if they are already there. To send the whole project
from your own computer, run this there. Files that are already on the server aren't sent again:

```bash
rsync -a --progress "Interviews" you@server:pytvProject/movies/library/
```

**2. Update the channels:**

1. [Open the setup page](#edit-your-channels). Look up the numbers of the two channels you are
   updating: the one that goes question by question, and the one that goes person by person.
2. On the left, press **movies**, open **library**, and then the project's folder. You should see
   its folders (`Marker 01`, `Marker 02` and so on), not the videos.
3. Press **Make channels from these folders…**
4. Type your own channel numbers. The page suggests 1 and 2, which may be wrong for you:
   - **Every video, in folder order**: your question-by-question channel.
   - **Every video, in name order**: your person-by-person channel.

   If you don't have one of these channels, take away its tick.
5. Leave **A hidden channel per name** ticked if each person has a hidden channel. Otherwise take
   the tick away.
6. Read the list below. Each of the two channels should have its old number of videos plus the new ones.
7. Press **Add these channels**.
8. If you once renamed a person's hidden channel, there is now a second one with the old name.
   Press it, then press **Remove channel**.
9. To show real names on screen, open the **Channel looks** tab, press a channel, and fill in
   **Names and phrases**.
10. Press **Save**.

**Be careful:** this replaces the list of videos in those channels with what is in the folders.
A video you added from somewhere else is taken out, and one you removed comes back.
The channels keep their names and looks. Channels that follow them change too.

**3. Make the smaller copies.** A server set up with `setup_server.sh` starts this by itself after
the Save. To watch it, run this on the server. Ctrl-C stops the watching, not the work:

```bash
tail -f pytv-copies.log
```

Anywhere else, or if nothing starts, run it yourself. It only makes the copies that are missing,
so older videos aren't done again. It only looks at videos that are in a channel, so save first:

```bash
.venv/bin/python utilities/web_copies.py --auto
```

The new videos already play while the copies are being made.

**Are the new files still loose in one folder,** without a number, such as `petra_Marker 1.mov`?
Then open that folder on the setup page and press **Add a person…** instead. It sorts them in
for you: [how that works](docs/SETUP_PAGE.md#add-a-person-to-an-interview-project).
Don't use it for files that are already sorted into the folders.

### Remove a video from a channel

[Open the setup page](#edit-your-channels), press the channel's number, and press **✕** next to the video.
Then press **Save**. The file itself stays where it is.

### Convert a video

Do this if a video is an MKV, AVI or FLV file, or doesn't play in a browser.
Your original file isn't changed.

```bash
ffmpeg -i "old.avi" -c:v libx264 -crf 18 -pix_fmt yuv420p -c:a aac -b:a 192k -movflags +faststart "new.mp4"
```

- `old.avi` is your file, and `new.mp4` is the new one.
- The frame rate and the picture size stay the same.
- `-crf 18` looks almost like the original. A higher number, such as 23, makes a smaller file.

To convert every AVI file in a folder, go into that folder and run:

```bash
for f in *.avi; do ffmpeg -n -i "$f" -c:v libx264 -crf 18 -pix_fmt yuv420p -c:a aac -b:a 192k -movflags +faststart "${f%.avi}.mp4"; done
```

**Is an MKV file already H.264?** Then this is much faster, and nothing is lost:

```bash
ffmpeg -i "old.mkv" -c copy -sn -movflags +faststart "new.mp4"
```

To find out, run this. It prints `h264` or another name:

```bash
ffprobe -v error -select_streams v:0 -show_entries stream=codec_name -of csv=p=0 "old.mkv"
```

### Replace a video with a better version

**The new file has exactly the same name,** such as `beach.mp4`:

1. Keep the old file somewhere safe.
2. Put the new file in its place in `movies/library`.
3. Open the setup page and press **Save**. PyTV then measures the new file.

**The new file has another name,** such as `beach.mp4` instead of `beach.avi`:

1. Put it in `movies/library`, next to the old one.
2. On the setup page, press **✕** next to the old video and **+** next to the new one.
3. Press **Save**.

If the new video is longer or shorter, the channel's schedule moves.

### Make smaller copies for slow connections

A server set up with `setup_server.sh` does this by itself after each Save.
Anywhere else, run this. It can take hours, and you can stop it with Ctrl-C and go on later:

```bash
.venv/bin/python utilities/web_copies.py
```

[More about the copies](docs/COPIES.md), such as disk space and deleting originals.

### Watch in a browser

Start PyTV, then open this address on the same computer:

```text
http://localhost:8080/player
```

To let other people watch, [set up a website](docs/SERVER.md).

### Update PyTV

On a kiosk or a backup server, this also gets the newest channels:

```bash
bash sync.sh
```

On any other computer:

```bash
bash bootstrap.sh
```

### Start PyTV by itself

This starts PyTV whenever the desktop starts:

```bash
bash setup_autostart.sh
```

## If something isn't working

### The screen says "No channels yet"

Start the setup page and add videos to a channel. PyTV then plays them by itself.

```bash
.venv/bin/python configure.py
```

### The setup page has closed, or its link no longer works

The page closes when you finish, or after 30 minutes without use.
Start it again and open the new link:

```bash
.venv/bin/python configure.py
```

### There is no sound in the browser

Tap or click the picture once. Most browsers don't allow sound before that.

### A video doesn't play in the browser

Use an MP4 or MOV file with H.264 video, the most common kind.
MKV, AVI and FLV files usually need [converting](#convert-a-video) first.

### The screen says "Missing video"

PyTV can't find the video's file.

- If you moved or renamed it, put it back. PyTV's own copies are in `movies/library`.
- If you chose **Use them where they are**, the original must stay in its place.
- If this computer gets its videos from another PyTV server, fetch them again:

  ```bash
  bash sync.sh
  ```

### The picture stutters or breaks up

Press `q` to quit PyTV. Then run this check on the computer's own screen.
It looks for settings that suit the computer, and asks before it saves them.

```bash
bash machine_check.sh
```

Then start PyTV again:

```bash
bash runPytv.sh
```

### The download from another server stopped halfway

Run it again. It continues where it stopped.

```bash
bash sync.sh
```

### Why does a video start in the middle?

The programme runs on, whether or not anyone is watching. See [the idea](#the-idea).

### Why are two screens not in step?

Both screens need the same channels. A [kiosk](docs/KIOSK.md#set-up-a-kiosk-step-by-step) gets them from the main server.

Both computers also need the right time. Check it on each:

```bash
chronyc tracking
```

The line "System time" should show less than 0.001 seconds.
More about this: [keeping the clocks in step](docs/TECHNICAL.md#clock-sync-chrony).

## Keys

- **Left and right arrow, or Space:** change the channel
- **`i`:** show information
- **`c`:** captions on or off
- **`m`:** sound on or off
- **`+` and `-`:** volume
- **`f`:** full screen
- **`q`:** quit

[All keys and remote controls](docs/REMOTES.md)

## More pages

**Setting up**

- [Set up a kiosk or a backup server](docs/KIOSK.md)
- [Set up a website, and back it up](docs/SERVER.md)
- [Copy channels to another machine by hand](docs/COPY_CHANNELS.md)

**Using it**

- [The setup page](docs/SETUP_PAGE.md): every button and setting
- [Smaller copies](docs/COPIES.md): sizes, quality and disk space
- [The browser player](docs/BROWSER.md): links, and web pages as channels
- [Guide channels and fonts](docs/GUIDES.md)
- [Remote controls and keys](docs/REMOTES.md)

**How it works**

- [Technical details](docs/TECHNICAL.md): the scheduler, settings, clocks and tests
- [Keeping screens in step](docs/SYNC.md): measurements

## License

TBD
