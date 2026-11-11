"""XDG locations for config and data, created with owner-only permissions."""

from __future__ import annotations

import os
from pathlib import Path

from cd_scrobbler import APP_ID


def _xdg(var: str, default: str) -> Path:
    value = os.environ.get(var, "")
    # XDG spec: relative paths must be ignored.
    base = Path(value) if value and os.path.isabs(value) else Path.home() / default
    return base / APP_ID


def _ensure_private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # mkdir's mode is masked by umask and not applied to existing dirs.
    os.chmod(path, 0o700)
    return path


def config_dir() -> Path:
    return _ensure_private_dir(_xdg("XDG_CONFIG_HOME", ".config"))


def data_dir() -> Path:
    return _ensure_private_dir(_xdg("XDG_DATA_HOME", ".local/share"))


def state_dir() -> Path:
    return _ensure_private_dir(_xdg("XDG_STATE_HOME", ".local/state"))
