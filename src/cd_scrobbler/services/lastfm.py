"""Last.fm Scrobbling API 2.0 client (desktop auth flow)."""

from __future__ import annotations

import hashlib
import logging
import re
from urllib.parse import urlencode

from cd_scrobbler import net
from cd_scrobbler.models import PlayedTrack
from cd_scrobbler.services import AuthError, BatchResult, TemporaryError
from cd_scrobbler.store import QueuedScrobble

log = logging.getLogger(__name__)

API = "https://ws.audioscrobbler.com/2.0/"
AUTH_PAGE = "https://www.last.fm/api/auth/"
MAX_BATCH = 50

_HEX32 = re.compile(r"^[0-9a-fA-F]{32}$")

_AUTH_ERRORS = {4, 9, 10, 13, 14, 26}
TOKEN_NOT_AUTHORIZED = 14
_TEMP_ERRORS = {8, 11, 16, 29}
_IGNORED_DAILY_LIMIT = 5
_IGNORED_REASONS = {
    1: "artist ignored by Last.fm",
    2: "track ignored by Last.fm",
    3: "timestamp too old (Last.fm accepts up to 14 days)",
    4: "timestamp too new",
    5: "daily scrobble limit reached",
}


def _opaque_problem(value: object) -> str:
    """Check an opaque token/session key from Last.fm.

    Returns "" if acceptable, else a description that never includes the value
    itself. Any printable ASCII without whitespace is accepted: the value is
    only sent back to Last.fm (URL-encoded) or stored in the keyring.
    """
    if not isinstance(value, str):
        return f"expected text, got {type(value).__name__}"
    if not 1 <= len(value) <= 512:
        return f"unexpected length {len(value)}"
    if not all("!" <= ch <= "~" for ch in value):
        return "contains spaces or non-ASCII characters"
    return ""


def valid_key(value: str) -> bool:
    return bool(_HEX32.match(value or ""))


def sign(params: dict[str, str], secret: str) -> str:
    """api_sig: md5 of sorted name+value pairs followed by the shared secret."""
    payload = "".join(f"{k}{params[k]}" for k in sorted(params) if k not in ("format", "callback"))
    return hashlib.md5((payload + secret).encode("utf-8")).hexdigest()


def track_params(t: PlayedTrack, suffix: str = "") -> dict[str, str]:
    p = {
        f"artist{suffix}": t.artist,
        f"track{suffix}": t.title,
        f"duration{suffix}": str(t.duration_s),
        f"trackNumber{suffix}": str(t.track_number),
    }
    if t.album:
        p[f"album{suffix}"] = t.album
    if t.album_artist and t.album_artist != t.artist:
        p[f"albumArtist{suffix}"] = t.album_artist
    if t.recording_mbid:
        p[f"mbid{suffix}"] = t.recording_mbid
    return p


class LastFm:
    def __init__(self, session, api_key: str, api_secret: str, session_key: str | None = None):
        if not (valid_key(api_key) and valid_key(api_secret)):
            raise AuthError("Last.fm API key and secret must each be 32 hex characters")
        self._http = session
        self._key = api_key
        self._secret = api_secret
        self.session_key = session_key

    # --- transport -------------------------------------------------------

    def _call(self, method: str, params: dict[str, str], *, need_session: bool = True) -> dict:
        p = dict(params, method=method, api_key=self._key)
        if need_session:
            if not self.session_key:
                raise AuthError("Not connected to Last.fm")
            p["sk"] = self.session_key
        p["api_sig"] = sign(p, self._secret)
        p["format"] = "json"
        try:
            status, data = net.request_json(self._http, "POST", API, data=p)
        except net.NetworkError as exc:
            raise TemporaryError(str(exc)) from None
        if isinstance(data, dict) and "error" in data:
            code = data.get("error")
            msg = data.get("message") if isinstance(data.get("message"), str) else ""
            msg = f"Last.fm error {code}: {msg[:200]}"
            if code in _AUTH_ERRORS:
                raise AuthError(msg, code)
            if code in _TEMP_ERRORS:
                raise TemporaryError(msg)
            raise ValueError(msg)
        if status != 200 or not isinstance(data, dict):
            raise TemporaryError(f"Unexpected Last.fm response (HTTP {status})")
        return data

    # --- auth (desktop flow) ---------------------------------------------

    def get_token(self) -> str:
        data = self._call("auth.getToken", {}, need_session=False)
        token = data.get("token")
        problem = _opaque_problem(token)
        if problem:
            raise TemporaryError(f"Malformed token from Last.fm ({problem})")
        return token

    def auth_url(self, token: str) -> str:
        return AUTH_PAGE + "?" + urlencode({"api_key": self._key, "token": token})

    def get_session(self, token: str) -> tuple[str, str]:
        """Return (username, session_key) once the user approved the token."""
        data = self._call("auth.getSession", {"token": token}, need_session=False)
        sess = data.get("session")
        if not isinstance(sess, dict):
            raise TemporaryError("Malformed session from Last.fm")
        name, key = sess.get("name"), sess.get("key")
        problem = _opaque_problem(key) or ("" if isinstance(name, str) else "missing username")
        if problem:
            raise TemporaryError(f"Malformed session from Last.fm ({problem})")
        return name[:64], key

    # --- scrobbling ------------------------------------------------------

    def now_playing(self, t: PlayedTrack) -> None:
        self._call("track.updateNowPlaying", track_params(t))

    def scrobble(self, batch: list[QueuedScrobble]) -> BatchResult:
        batch = batch[:MAX_BATCH]
        try:
            return self._scrobble(batch)
        except ValueError as exc:
            # Permanent rejection. Isolate the bad entry by sending one by one.
            if len(batch) == 1:
                return BatchResult(failed={batch[0].id: str(exc)})
            result = BatchResult()
            for item in batch:
                r = self.scrobble([item])
                result.sent += r.sent
                result.ignored.update(r.ignored)
                result.failed.update(r.failed)
            return result

    def _scrobble(self, batch: list[QueuedScrobble]) -> BatchResult:
        params: dict[str, str] = {}
        for i, item in enumerate(batch):
            suffix = f"[{i}]"
            params.update(track_params(item.track, suffix))
            params[f"timestamp{suffix}"] = str(item.listened_at)
            params[f"chosenByUser{suffix}"] = "1"
        data = self._call("track.scrobble", params)

        scrobbles = data.get("scrobbles")
        entries = scrobbles.get("scrobble") if isinstance(scrobbles, dict) else None
        if isinstance(entries, dict):
            entries = [entries]
        result = BatchResult()
        if not isinstance(entries, list) or len(entries) != len(batch):
            # Response shape we don't understand: the request succeeded, so
            # treat it as accepted rather than risk duplicate scrobbles.
            result.sent = [b.id for b in batch]
            return result
        for item, entry in zip(batch, entries):
            code = 0
            if isinstance(entry, dict) and isinstance(entry.get("ignoredMessage"), dict):
                try:
                    code = int(entry["ignoredMessage"].get("code", 0))
                except (TypeError, ValueError):
                    code = 0
            if code == 0:
                result.sent.append(item.id)
            elif code == _IGNORED_DAILY_LIMIT:
                continue  # stays pending, retried later
            else:
                result.ignored[item.id] = _IGNORED_REASONS.get(code, f"ignored (code {code})")
        return result
