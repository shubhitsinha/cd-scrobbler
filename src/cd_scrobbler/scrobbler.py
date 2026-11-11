"""Background scrobble submission with a persistent offline queue.

Every scrobble is written to SQLite *before* any network attempt, so nothing
is lost if the network is down or the app is closed. A single worker thread
drains the queue and retries with exponential backoff.
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Callable, Protocol

from cd_scrobbler.models import PlayedTrack
from cd_scrobbler.services import AuthError, BatchResult, TemporaryError
from cd_scrobbler.store import FAILED, IGNORED, SENT, SKIPPED, QueuedScrobble, Store

log = logging.getLogger(__name__)

LASTFM = "lastfm"
LISTENBRAINZ = "listenbrainz"
SERVICES = (LASTFM, LISTENBRAINZ)

# Service states reported to the UI.
DISABLED, NOT_CONNECTED, OK, OFFLINE, AUTH_FAILED = (
    "disabled", "not connected", "ok", "offline", "auth failed",
)

BACKOFF_MIN_S = 30
BACKOFF_MAX_S = 15 * 60
IDLE_POLL_S = 10 * 60


class Client(Protocol):
    def now_playing(self, t: PlayedTrack) -> None: ...
    def scrobble(self, batch: list[QueuedScrobble]) -> BatchResult: ...


StatusCallback = Callable[[str, str, str], None]  # service, state, message


class ScrobbleManager:
    def __init__(self, store: Store, on_status: StatusCallback | None = None,
                 on_queue_changed: Callable[[], None] | None = None):
        self._store = store
        self._on_status = on_status or (lambda *a: None)
        self._on_queue_changed = on_queue_changed or (lambda: None)
        self._lock = threading.Lock()
        self._enabled: dict[str, bool] = {s: False for s in SERVICES}
        self._clients: dict[str, Client | None] = {s: None for s in SERVICES}
        self._blocked: set[str] = set()  # auth failures: wait for reconfigure
        self._active = True  # master switch: off = no new scrobbles / Now Playing
        self._jobs: queue.Queue = queue.Queue()
        self._backoff = BACKOFF_MIN_S
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="scrobbler", daemon=True)

    # --- control (any thread) ---------------------------------------------

    def start(self) -> None:
        self._thread.start()
        self.wake()

    def shutdown(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._jobs.put(("stop",))
        self._thread.join(timeout)

    def configure(self, service: str, enabled: bool, client: Client | None) -> None:
        with self._lock:
            self._enabled[service] = enabled
            self._clients[service] = client if enabled else None
            self._blocked.discard(service)
        if not enabled:
            self._on_status(service, DISABLED, "")
        elif client is None:
            self._on_status(service, NOT_CONNECTED, "Scrobbles are saved until you connect")
        else:
            self._on_status(service, OK, "")
        self.wake()

    def wake(self) -> None:
        """Try to flush now (e.g. network came back)."""
        self._backoff = BACKOFF_MIN_S
        self._jobs.put(("flush",))

    def set_active(self, active: bool) -> None:
        """Master switch. While off, plays are not scrobbled (not even queued).
        Scrobbles already queued from earlier plays are still delivered."""
        with self._lock:
            self._active = active

    def now_playing(self, track: PlayedTrack) -> None:
        with self._lock:
            if not self._active:
                return
        if track.scrobblable:
            self._jobs.put(("now_playing", track))

    def scrobble(self, track: PlayedTrack, started_at: int) -> None:
        if not track.scrobblable:
            return
        with self._lock:
            active = self._active
            targets = [s for s in SERVICES if self._enabled[s]]
        if not targets:
            return
        if not active:
            # Scrobble switch is off: keep a record in the log (not sent), so
            # it can be submitted later from the log if it was turned off by mistake.
            for service in targets:
                self._store.enqueue(service, started_at, track, status=SKIPPED)
            self._on_queue_changed()
            return
        for service in targets:
            self._store.enqueue(service, started_at, track)
        self._on_queue_changed()
        self._jobs.put(("flush",))

    def resubmit(self, ids: list[int] | None = None) -> int:
        """Send unsent log entries (failed / rejected / played while off). None = all."""
        n = self._store.resubmit(ids)
        if n:
            self._on_queue_changed()
            self.wake()
        return n

    # --- worker ------------------------------------------------------------

    def _client(self, service: str) -> Client | None:
        with self._lock:
            if service in self._blocked:
                return None
            return self._clients[service]

    def _run(self) -> None:
        timeout: float = IDLE_POLL_S
        while not self._stop.is_set():
            try:
                job = self._jobs.get(timeout=timeout)
            except queue.Empty:
                job = ("flush",)
            if job[0] == "stop":
                break
            try:
                if job[0] == "now_playing":
                    self._send_now_playing(job[1])
                    continue
                if self._flush_all():
                    self._backoff = BACKOFF_MIN_S
                    timeout = IDLE_POLL_S
                else:
                    timeout = self._backoff
                    self._backoff = min(self._backoff * 2, BACKOFF_MAX_S)
            except Exception:  # never let the worker die
                log.exception("Scrobble worker error")
                timeout = self._backoff

    def _send_now_playing(self, track: PlayedTrack) -> None:
        for service in SERVICES:
            client = self._client(service)
            if client is None:
                continue
            try:
                client.now_playing(track)
            except AuthError as exc:
                self._block(service, str(exc))
            except TemporaryError as exc:
                # Now Playing is ephemeral; not queued.
                self._on_status(service, OFFLINE, str(exc))
            except ValueError as exc:
                log.info("%s rejected now playing: %s", service, exc)

    def _block(self, service: str, message: str) -> None:
        with self._lock:
            self._blocked.add(service)
        self._on_status(service, AUTH_FAILED, message)

    def _flush_all(self) -> bool:
        """Return False if any service hit a temporary failure (back off)."""
        ok = True
        for service in SERVICES:
            client = self._client(service)
            if client is not None:
                ok = self._flush(service, client) and ok
        return ok

    def _flush(self, service: str, client: Client) -> bool:
        while not self._stop.is_set():
            batch = self._store.pending(service, 50)
            if not batch:
                self._on_status(service, OK, "")
                return True
            try:
                result = client.scrobble(batch)
            except AuthError as exc:
                self._store.note_attempt([b.id for b in batch], str(exc))
                self._block(service, str(exc))
                return True  # not a network problem; no backoff needed
            except TemporaryError as exc:
                self._store.note_attempt([b.id for b in batch], str(exc))
                self._on_status(service, OFFLINE, f"{len(batch)}+ scrobbles waiting: {exc}")
                return False
            for i in result.sent:
                self._store.mark(i, SENT)
            for i, why in result.ignored.items():
                self._store.mark(i, IGNORED, why)
            for i, why in result.failed.items():
                self._store.mark(i, FAILED, why)
            self._on_queue_changed()
            done = len(result.sent) + len(result.ignored) + len(result.failed)
            if done == 0:
                # e.g. Last.fm daily limit: nothing progressed, try later.
                self._on_status(service, OFFLINE, "Service deferred scrobbles; will retry")
                return False
        return True
