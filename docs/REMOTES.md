# Keys and remote controls

## Keys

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
`/action?cmd=ch&n=N` and `/action?cmd=volume&level=0–100` (see [Remotes](#remotes)).

## Remotes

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
With `?debug`, keys `1`–`6` keep their sync-tuning meaning (see [Controls](#keys)).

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
