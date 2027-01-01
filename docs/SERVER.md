# A website on a server

People then watch your channels in their browser, at your own address.

## Set up the website, step by step

You need:

- A server with Debian or Ubuntu.  You can log in to it with SSH and use `sudo`.
- A domain name, such as `tv.example.com`, that already points to the server.

**Is anything else running on that server?**  The setup installs a web server
(nginx) and turns on a firewall.  SSH stays open, but other programs may need
ports of their own.  Step 5 with `--dry-run` at the end shows everything first
and changes nothing.

Do all of this on the server, as your normal user:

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

4. Install PyTV and everything it needs:

   ```bash
   bash bootstrap.sh
   ```

5. Set up the website, with your own domain name.  It may ask for an email
   address, for the certificate that makes `https` work:

   ```bash
   bash setup_server.sh --domain tv.example.com --setup-always --certbot
   ```

6. Get the link to your setup page.  Keep it to yourself: anyone who has it can
   change your channels.

   ```bash
   .venv/bin/python configure.py --show-link
   ```

7. Send your videos.  Run this on your own computer:

   ```bash
   rsync -a --progress "My videos" you@tv.example.com:pytvProject/movies/library/
   ```

8. Open the setup page's link, make a channel, add the videos and press **Save**.
   [How to do that](SETUP_PAGE.md).
9. Open `https://tv.example.com`.  Your channel is on.

PyTV now makes smaller copies of the videos by itself.  That can take hours, and
the channels play meanwhile.

**To change your channels later,** open the same link again, from any computer.  If
you lost it, repeat step 6.  The README shows
[how to edit channels](../README.MD#edit-your-channels).

**To update the server later,** run `bash bootstrap.sh` again.

## What the server setup does

`setup_server.sh` installs the browser player as a service, gently
hardened, in the same style as videoInterleaving's `setup_nginx.sh` – and
both can share one server without needing each other:

```bash
bash bootstrap.sh                                      # installs PyTV; as your normal user
bash setup_server.sh --domain tv.example.com --movies movies
sudo certbot --nginx -d tv.example.com                 # HTTPS, once DNS points here
```

* `pytv-web` (systemd) runs `web_player.py` as your user on
  `127.0.0.1:8180` (all interfaces with `--no-nginx`), sandboxed (`NoNewPrivileges`, `ProtectSystem=full`, …),
  restarts on failure, logs to `pytv-web.log` (rotated).
* nginx site `/etc/nginx/sites-available/pytv` – its own file, never
  `default_server`; GET/HEAD only, version hidden, remote control off
  (unless you make a remote key – see [Remotes](REMOTES.md#remotes)).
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
* ufw: installed if missing, then opens Nginx Full, videoInterleaving's
  telnet (2323) and SSH, and is turned on.  It asks which SSH port to keep
  open and suggests the one sshd uses (`--ssh-port 2222` answers ahead).
  This does not move SSH itself; if sshd listens on another port than the
  one you chose, ufw stays off so you are not locked out.  PyTV's port
  (8180) is opened with `--no-nginx` only.  Ports that earlier versions
  opened are listed with the command that closes them.
  `--no-ufw-enable` only adds the rules (as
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
  `--no-hardening` skips both, and the next.  SSH password/root-login settings are left
  for you to change once key login works.

* the botswarm jails (`utilities/setup_fail2ban.sh`): one request by a known
  scanning tool (Censys, masscan, python-requests …) is a day's ban, two for
  things like `/wp-login.php` or `/.env` within 10 min a week's, on ports 80
  and 443.  It offers to except the address you are logged in from
  (`--ignore-ip ADDRESS` answers ahead); jails that are there already, say
  from videoInterleaving, are left as they are.  Unban with
  `sudo fail2ban-client set botswarm-bots unbanip <IP>` (or
  `botswarm-scanners`).

## Backups

`backup.sh` runs on Linux only.  **On a Mac,** open the setup page and use **Look &
fonts**, then **Copy channels**.  That saves your channels and settings as one file,
without the videos and the remote key.  You can keep a server's backup file on any
computer.

**Every night by itself:** this backs up the settings each night, without the videos.
The last 14 stay.  Backups you make yourself are never deleted:

```bash
sudo bash backup.sh --nightly on
```

It says where the backups go.  Copy one to another computer now and then.  To stop, use
`off` instead of `on`.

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
