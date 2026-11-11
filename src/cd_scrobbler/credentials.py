"""Secret storage via the desktop keyring (Secret Service / KWallet).

Secrets are never written to disk by this application. If no secure keyring
backend is available we refuse to store anything rather than fall back to a
plaintext or "encrypted with a key on the same disk" file.
"""

from __future__ import annotations

import logging
import threading

import keyring
import keyring.errors
from keyring.backend import KeyringBackend

from cd_scrobbler import APP_ID

log = logging.getLogger(__name__)

SERVICE = APP_ID

LASTFM_API_KEY = "lastfm-api-key"
LASTFM_API_SECRET = "lastfm-api-secret"
LASTFM_SESSION_KEY = "lastfm-session-key"
LISTENBRAINZ_TOKEN = "listenbrainz-token"

ALL_KEYS = (LASTFM_API_KEY, LASTFM_API_SECRET, LASTFM_SESSION_KEY, LISTENBRAINZ_TOKEN)

# Backends that store secrets in an OS-managed, encrypted, per-user store.
_SECURE_BACKENDS = {
    "keyring.backends.SecretService.Keyring",
    "keyring.backends.libsecret.Keyring",
    "keyring.backends.kwallet.DBusKeyring",
    "keyring.backends.kwallet.DBusKeyringKWallet4",
}

_MAX_SECRET_LEN = 1024


class InsecureKeyringError(RuntimeError):
    pass


def _name(backend: KeyringBackend) -> str:
    cls = type(backend)
    return f"{cls.__module__}.{cls.__name__}"


def _secure_backend() -> KeyringBackend:
    backend = keyring.get_keyring()
    candidates = getattr(backend, "backends", None)
    if candidates is None:  # not a ChainerBackend
        candidates = [backend]
    for b in candidates:
        if _name(b) in _SECURE_BACKENDS:
            return b
    raise InsecureKeyringError(
        "No secure system keyring is available. Install and unlock KWallet "
        "or GNOME Keyring (any Secret Service provider). Found: "
        + ", ".join(_name(b) for b in candidates)
    )


_lock = threading.Lock()
_backend: KeyringBackend | None = None


def _get_backend() -> KeyringBackend:
    global _backend
    with _lock:
        if _backend is None:
            _backend = _secure_backend()
        return _backend


def backend_description() -> str:
    try:
        return _name(_get_backend())
    except InsecureKeyringError as exc:
        return str(exc)


def get_secret(key: str) -> str | None:
    if key not in ALL_KEYS:
        raise ValueError(f"unknown credential {key!r}")
    try:
        value = _get_backend().get_password(SERVICE, key)
    except keyring.errors.KeyringError as exc:
        log.warning("Keyring read failed for %s: %s", key, type(exc).__name__)
        return None
    redactor.add(value)
    return value or None


def set_secret(key: str, value: str) -> None:
    if key not in ALL_KEYS:
        raise ValueError(f"unknown credential {key!r}")
    value = value.strip()
    if not value:
        delete_secret(key)
        return
    if len(value) > _MAX_SECRET_LEN or any(c in value for c in "\r\n\0"):
        raise ValueError("credential value is malformed")
    redactor.add(value)
    _get_backend().set_password(SERVICE, key, value)


def delete_secret(key: str) -> None:
    if key not in ALL_KEYS:
        raise ValueError(f"unknown credential {key!r}")
    try:
        _get_backend().delete_password(SERVICE, key)
    except keyring.errors.PasswordDeleteError:
        pass


class RedactingFilter:
    """logging.Filter that removes any stored secret from log records."""

    def __init__(self) -> None:
        self._secrets: set[str] = set()
        self._lock = threading.Lock()

    def add(self, secret: str | None) -> None:
        if secret and len(secret) >= 6:
            with self._lock:
                self._secrets.add(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        with self._lock:
            secrets = list(self._secrets)
        if not secrets:
            return True
        msg = record.getMessage()
        changed = False
        for s in secrets:
            if s in msg:
                msg = msg.replace(s, "[REDACTED]")
                changed = True
        if changed:
            record.msg = msg
            record.args = ()
        return True


redactor = RedactingFilter()
