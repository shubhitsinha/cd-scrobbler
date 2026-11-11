"""Reading the physical disc: drive status, TOC / Disc ID, and CD-Text."""

from __future__ import annotations

import fcntl
import logging
import os
import re
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass, field

from cd_scrobbler.models import DiscToc, TocTrack, clean_text

log = logging.getLogger(__name__)

# <linux/cdrom.h>
_CDROM_DRIVE_STATUS = 0x5326
_CDROMEJECT = 0x5309
_CDROM_LOCKDOOR = 0x5329
_CDSL_CURRENT = 0x7FFFFFFF
CDS_NO_INFO, CDS_NO_DISC, CDS_TRAY_OPEN, CDS_DRIVE_NOT_READY, CDS_DISC_OK = range(5)


class DiscReadError(Exception):
    pass


def validate_device(path: str) -> str:
    """Return a canonical device path, or raise ValueError."""
    if not path or not path.startswith("/dev/") or "\0" in path:
        raise ValueError("Device must be a path under /dev/")
    real = os.path.realpath(path)
    if not real.startswith("/dev/"):
        raise ValueError("Device must resolve to a path under /dev/")
    try:
        st = os.stat(real)
    except OSError as exc:
        raise ValueError(f"Device not accessible: {exc.strerror}") from None
    if not stat.S_ISBLK(st.st_mode):
        raise ValueError("Device is not a block device")
    return real


def default_device() -> str:
    try:
        import discid

        return discid.get_default_device()
    except Exception:  # library missing or no drive
        return "/dev/cdrom"


def drive_status(device: str) -> int:
    """Cheap status check that doesn't spin up the disc."""
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return CDS_NO_INFO
    try:
        return fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, _CDSL_CURRENT)
    except OSError:
        return CDS_NO_INFO
    finally:
        os.close(fd)


class EjectError(Exception):
    pass


def _tray_released(device: str, wait_s: float) -> bool:
    end = time.monotonic() + wait_s
    while True:
        if drive_status(device) in (CDS_TRAY_OPEN, CDS_NO_DISC):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.25)


def eject(device: str) -> None:
    """Open the tray. Blocking (the tray takes a moment); call off the GUI thread.

    Unlocks the door first: after playback the drive can be left with medium
    removal prevented, and some drives then silently ignore a bare eject
    command. This mirrors what util-linux's `eject` does.
    """
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        raise EjectError(f"Can't open {device}: {exc.strerror}") from None
    try:
        try:
            fcntl.ioctl(fd, _CDROM_LOCKDOOR, 0)
        except OSError as exc:
            log.info("Door unlock not supported/failed: %s", exc.strerror)
        try:
            fcntl.ioctl(fd, _CDROMEJECT)
        except OSError as exc:
            log.info("CDROMEJECT failed: %s", exc.strerror)
    finally:
        os.close(fd)
    if _tray_released(device, 5):
        return

    # Fallback: util-linux eject tries several other methods (SCSI, etc.).
    exe = shutil.which("eject", path="/usr/bin:/bin")
    if exe:
        log.info("Eject ioctl had no effect; trying %s", exe)
        try:
            subprocess.run([exe, device], capture_output=True, timeout=20, check=False,
                           stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("eject command failed: %s", type(exc).__name__)
        if _tray_released(device, 5):
            return
    raise EjectError("The drive did not open. Is another program using the disc?")


def read_toc(device: str) -> DiscToc:
    try:
        import discid
    except (ImportError, OSError):
        raise DiscReadError("libdiscid is not installed (see README)") from None

    try:
        d = discid.read(device, features=[])
    except discid.DiscError as exc:
        raise DiscReadError(str(exc)) from None
    tracks = tuple(TocTrack(t.number, t.offset, t.sectors) for t in d.tracks)
    if not tracks:
        raise DiscReadError("No audio tracks on disc")
    return DiscToc(
        disc_id=d.id,
        first_track=d.first_track_num,
        last_track=d.last_track_num,
        tracks=tracks,
        toc_string=d.toc_string,
    )


@dataclass
class CdText:
    album_title: str = ""
    album_artist: str = ""
    titles: dict[int, str] = field(default_factory=dict)
    artists: dict[int, str] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.album_title or self.album_artist or self.titles or self.artists)


_SECTION_DISC = re.compile(r"^CD-TEXT for Disc:")
_SECTION_TRACK = re.compile(r"^CD-TEXT for Track\s+(\d{1,2}):")
_FIELD = re.compile(r"^\t(TITLE|PERFORMER): ?(.*)$")
_LANGUAGE = re.compile(r"^Language \d+")


def parse_cd_info(output: str) -> CdText:
    """Parse the CD-Text sections of `cd-info` output (first language block only)."""
    result = CdText()
    current: int | None = None
    languages_seen = 0
    for line in output.splitlines():
        if _LANGUAGE.match(line):
            languages_seen += 1
            if languages_seen > 1:
                break
            current = None
            continue
        if _SECTION_DISC.match(line):
            current = 0
            continue
        m = _SECTION_TRACK.match(line)
        if m:
            n = int(m.group(1))
            current = n if 1 <= n <= 99 else None
            continue
        m = _FIELD.match(line)
        if m and current is not None:
            key, value = m.group(1), clean_text(m.group(2))
            if not value:
                continue
            if current == 0:
                if key == "TITLE":
                    result.album_title = value
                else:
                    result.album_artist = value
            else:
                (result.titles if key == "TITLE" else result.artists)[current] = value
            continue
        if not line.startswith("\t"):
            current = None
    return result


def read_cdtext(device: str) -> CdText:
    exe = shutil.which("cd-info")
    if not exe:
        log.info("cd-info not installed; CD-Text unavailable")
        return CdText()
    try:
        proc = subprocess.run(
            [
                exe,
                "--no-header",
                "--no-device-info",
                "--no-disc-mode",
                "--no-analyze",
                "--no-ioctl",
                "--no-vcd",
                "--quiet",
                f"--cdrom-device={device}",
            ],
            capture_output=True,
            timeout=30,
            check=False,
            stdin=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("cd-info failed: %s", type(exc).__name__)
        return CdText()
    text = proc.stdout[: 1024 * 1024].decode("utf-8", errors="replace")
    return parse_cd_info(text)
