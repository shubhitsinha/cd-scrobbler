# CD Scrobbler

A desktop audio CD player for Linux that scrobbles what you play to
**Last.fm** and **ListenBrainz** as each song plays.

* Track names come from **MusicBrainz** (looked up by Disc ID). If MusicBrainz
  doesn't know the disc, the app uses the disc's own **CD-Text**.
* When several MusicBrainz releases match a disc, you pick one and the app
  remembers your choice. To skip the question, untick *Ask which edition* in
  *Tools → Settings → Playback*; the first MusicBrainz match is then used.
  An edition you picked earlier for a disc is still used.
* **Scrobble** and **Auto-play** checkboxes at the bottom of the main window.
  *Scrobble* is a master switch: while it's off, nothing is sent. Plays are
  kept in the log as "not sent" so you can submit them later.
  A warning appears beside it only when a service is offline or needs you to
  log in again; hover over it for details.
* **Auto-play** (also in *Tools → Settings → Playback*, off by default): starts
  playing from track 1 to the end as soon as a disc is inserted and read.
  It only applies to a disc inserted while the app is open. A disc already
  in the drive when the app starts is loaded but not played.
* The **rename list** lets you set your own title, artist, album and album
  artist for any track (stored by Disc ID + track number). Renames win over
  every other source, for display and for scrobbling. Edit them before or
  during playback with *Disc → Edit track info* (Ctrl+E). To give every
  track the album artist, use *Disc → Set all track artists to album artist…*
  (or the button of that name in the editor), then click Save.
* Sends **Now Playing** to both services when a track starts or resumes.
* Scrobbles follow [Last.fm's rules](https://www.last.fm/api/scrobbling):
  the track must be longer than 30 s and played for half its length or
  4 minutes, whichever comes first. Paused time and skipping ahead don't count.
  The scrobble timestamp is the moment the track started.
* **Offline queue**: every scrobble is saved before it is sent. If you are
  offline it stays queued and is sent automatically once the network is back
  (retries back off from 30 s to 15 min). The queue survives restarts.
  *Tools → Scrobble log* shows the history. Any play that didn't get through
  (failed, rejected, or played while *Scrobble* was off) has a **Submit**
  button that sends it with its original play time.

## Authors

CD Scrobbler is co-authored by **shubhitsinha** and **Claude**, Anthropic's
AI model, working through Claude Code.

* **shubhitsinha** came up with the project, made the design and behaviour
  decisions, and reviewed and tested the app on real hardware.
* **Claude** wrote the code, tests and documentation under that direction.

Every commit Claude helped with ends with a `Co-Authored-By: Claude` line,
so the history shows who contributed what. See also [AUTHORS](AUTHORS).

## Install

Supported: EndeavourOS/Arch and Kubuntu/Ubuntu (Python ≥ 3.11).

1. System packages:

   ```sh
   # EndeavourOS / Arch
   sudo pacman -S --needed python python-gobject python-dbus gst-plugins-base \
       gst-plugins-good cdparanoia libdiscid libcdio

   # Kubuntu / Ubuntu
   sudo apt install python3-venv python3-gi python3-dbus gir1.2-gstreamer-1.0 \
       gstreamer1.0-plugins-base gstreamer1.0-plugins-good libdiscid0 \
       libcdio-utils libxcb-cursor0
   ```

   Your keys are stored in the desktop keyring. On KDE Plasma (EndeavourOS
   KDE, Kubuntu) that's **KWallet**, which is already installed and running,
   so you don't need to do anything. On GNOME it's GNOME Keyring, also built
   in. To confirm, run:

   ```sh
   busctl --user list | grep org.freedesktop.secrets
   ```

   If that prints a line, you're set. *Tools → Settings* in the app also shows
   which keyring it found, or warns you if it can't find one.

2. `./install.sh`. This installs for your user only and never uses sudo.

Your user must be able to read the CD drive. That's the default on both
distros: on Arch the `optical` group is managed by systemd-logind, and Ubuntu
uses the `cdrom` group.

## Set up the services

*Tools → Settings*:

* **Last.fm**: create a free API account at
  <https://www.last.fm/api/account/create>, paste the API key and shared
  secret, then click *Connect account…*. Your browser opens so you can approve
  access. The app never sees your Last.fm password.
* **ListenBrainz**: paste your user token from
  <https://listenbrainz.org/settings/> and click *Verify token*.

Scrobbles made while a service is enabled but not yet connected are queued
and sent once you connect.

## Security

* **Secrets** (Last.fm API key and secret, Last.fm session key, ListenBrainz
  token) live only in the system keyring (Secret Service / KWallet). If no
  secure keyring is available, the app refuses to store them. It never falls
  back to a plaintext file. Secrets are redacted from logs and never placed
  in URLs.
* All network traffic is HTTPS with certificate verification. Every request
  has a timeout and a cap on response size. Redirects are refused, except for
  cover art, where they must stay on HTTPS.
* Metadata from MusicBrainz and CD-Text is treated as untrusted: it is
  type-checked, length-limited, stripped of control characters, and always
  shown as plain text (never as HTML).
* Data files are created with owner-only permissions (`0700` directories,
  `0600` files). All SQL uses bound parameters. Subprocesses (`cd-info`) are
  run with argument lists, no shell, and a minimal environment.
* Only one instance can run at a time, so tracks are never double-scrobbled.

Files:

| What | Where |
|---|---|
| Settings (no secrets) | `~/.config/cd-scrobbler/settings.json` |
| Rename list, release choices, scrobble log/queue | `~/.local/share/cd-scrobbler/cd-scrobbler.sqlite3` |
| Log | `~/.local/state/cd-scrobbler/cd-scrobbler.log` |

## Notes

* Last.fm only accepts scrobbles up to 14 days old. Older queued scrobbles
  are marked *ignored* in the log. ListenBrainz accepts them.
* Tracks with no known artist (no MusicBrainz match, no CD-Text, no rename)
  aren't scrobbled. Name them with Ctrl+E first.
* When a track has a user rename, its MusicBrainz IDs aren't sent, so the
  services can't swap your names for MusicBrainz's.

## Development

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt -e '.[dev]'
.venv/bin/pytest
.venv/bin/pip-audit -r requirements.txt
.venv/bin/python -m cd_scrobbler
```
