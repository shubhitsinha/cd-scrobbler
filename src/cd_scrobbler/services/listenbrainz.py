"""ListenBrainz API client (https://listenbrainz.readthedocs.io/)."""

from __future__ import annotations

import json
import logging
import re

from cd_scrobbler import APP_NAME, __version__, net
from cd_scrobbler.models import PlayedTrack
from cd_scrobbler.services import AuthError, BatchResult, TemporaryError
from cd_scrobbler.store import QueuedScrobble

log = logging.getLogger(__name__)

API = "https://api.listenbrainz.org/1"
MAX_BATCH = 100  # server max is 1000; keep requests modest
_TOKEN = re.compile(r"^[A-Za-z0-9-]{20,64}$")


def valid_token(value: str) -> bool:
    return bool(_TOKEN.match(value or ""))


def track_metadata(t: PlayedTrack) -> dict:
    info: dict[str, object] = {
        "media_player": APP_NAME,
        "submission_client": APP_NAME,
        "submission_client_version": __version__,
        "music_service_name": "CD",
        "duration_ms": t.duration_s * 1000,
        "tracknumber": t.track_number,
        "discnumber": t.disc_number,
    }
    if t.album_artist:
        info["release_artist_name"] = t.album_artist
    if t.recording_mbid:
        info["recording_mbid"] = t.recording_mbid
    if t.release_mbid:
        info["release_mbid"] = t.release_mbid
    if t.artist_mbids:
        info["artist_mbids"] = list(t.artist_mbids)
    md: dict[str, object] = {
        "artist_name": t.artist,
        "track_name": t.title,
        "additional_info": info,
    }
    if t.album:
        md["release_name"] = t.album
    return md


class ListenBrainz:
    def __init__(self, session, token: str):
        if not valid_token(token):
            raise AuthError("ListenBrainz token is malformed")
        self._http = session
        self._headers = {"Authorization": f"Token {token}", "Content-Type": "application/json"}

    def _post(self, payload: dict) -> None:
        try:
            status, data = net.request_json(
                self._http,
                "POST",
                f"{API}/submit-listens",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=self._headers,
            )
        except net.NetworkError as exc:
            raise TemporaryError(str(exc)) from None
        if status == 200:
            return
        err = data.get("error") if isinstance(data, dict) else None
        msg = f"ListenBrainz HTTP {status}: {err[:200] if isinstance(err, str) else ''}"
        if status in (401, 403):
            raise AuthError(msg)
        if status == 400:
            raise ValueError(msg)
        raise TemporaryError(msg)

    def validate(self) -> str:
        """Return the username for the token, or raise AuthError."""
        try:
            status, data = net.request_json(
                self._http, "GET", f"{API}/validate-token", headers=self._headers
            )
        except net.NetworkError as exc:
            raise TemporaryError(str(exc)) from None
        if status == 200 and isinstance(data, dict) and data.get("valid") is True:
            name = data.get("user_name")
            return name[:64] if isinstance(name, str) else ""
        raise AuthError("ListenBrainz rejected the token")

    def now_playing(self, t: PlayedTrack) -> None:
        self._post({"listen_type": "playing_now", "payload": [{"track_metadata": track_metadata(t)}]})

    def scrobble(self, batch: list[QueuedScrobble]) -> BatchResult:
        batch = batch[:MAX_BATCH]
        listen_type = "single" if len(batch) == 1 else "import"
        payload = {
            "listen_type": listen_type,
            "payload": [
                {"listened_at": b.listened_at, "track_metadata": track_metadata(b.track)}
                for b in batch
            ],
        }
        try:
            self._post(payload)
        except ValueError as exc:
            if len(batch) == 1:
                return BatchResult(failed={batch[0].id: str(exc)})
            result = BatchResult()
            for item in batch:
                r = self.scrobble([item])
                result.sent += r.sent
                result.failed.update(r.failed)
            return result
        return BatchResult(sent=[b.id for b in batch])
