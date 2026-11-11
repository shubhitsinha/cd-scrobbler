"""Non-secret settings, stored as JSON. Secrets never go here (see credentials.py)."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from cd_scrobbler import paths

log = logging.getLogger(__name__)


@dataclass
class Settings:
    device: str = ""  # empty = libdiscid's default device
    lastfm_enabled: bool = False
    lastfm_username: str = ""
    listenbrainz_enabled: bool = False
    listenbrainz_username: str = ""
    scrobbling: bool = True  # master switch (main window "Scrobble" checkbox)
    autoplay: bool = False  # start playing as soon as a disc is inserted and read
    ask_release: bool = True  # ask which edition when MusicBrainz finds several

    @classmethod
    def from_dict(cls, raw: object) -> "Settings":
        s = cls()
        if not isinstance(raw, dict):
            return s
        for f in fields(cls):
            value = raw.get(f.name)
            # Only accept values of the declared type; ignore anything else.
            if isinstance(value, type(getattr(s, f.name))):
                if isinstance(value, str) and len(value) > 4096:
                    continue
                setattr(s, f.name, value)
        return s


def _path() -> Path:
    return paths.config_dir() / "settings.json"


def load() -> Settings:
    p = _path()
    try:
        with open(p, encoding="utf-8") as fh:
            return Settings.from_dict(json.load(fh))
    except FileNotFoundError:
        return Settings()
    except (OSError, ValueError) as exc:
        log.warning("Could not read settings (%s); using defaults", exc)
        return Settings()


def save(settings: Settings) -> None:
    p = _path()
    # Atomic write with 0600 permissions.
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".settings-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(asdict(settings), fh, indent=2)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
