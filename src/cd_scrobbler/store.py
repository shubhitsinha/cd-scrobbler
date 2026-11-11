"""SQLite persistence: rename list, remembered release choices, scrobble log/queue.

All SQL uses bound parameters. One short-lived connection per operation keeps
this safe to call from any thread.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from cd_scrobbler.models import MAX_FIELD_LEN, Override, PlayedTrack, clean_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS overrides (
    disc_id       TEXT    NOT NULL,
    track_number  INTEGER NOT NULL,
    title         TEXT    NOT NULL,
    artist        TEXT    NOT NULL,
    album         TEXT    NOT NULL,
    album_artist  TEXT    NOT NULL,
    updated_at    INTEGER NOT NULL,
    PRIMARY KEY (disc_id, track_number)
);
CREATE TABLE IF NOT EXISTS release_choice (
    disc_id       TEXT PRIMARY KEY,
    release_mbid  TEXT NOT NULL,
    updated_at    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS scrobbles (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    service       TEXT    NOT NULL,
    listened_at   INTEGER NOT NULL,
    track_json    TEXT    NOT NULL,
    status        TEXT    NOT NULL DEFAULT 'pending',
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT    NOT NULL DEFAULT '',
    created_at    INTEGER NOT NULL,
    sent_at       INTEGER
);
CREATE INDEX IF NOT EXISTS scrobbles_pending ON scrobbles (service, status, listened_at);
"""

PENDING, SENT, FAILED, IGNORED = "pending", "sent", "failed", "ignored"
SKIPPED = "skipped"  # played while the Scrobble switch was off; not sent
UNSENT = (FAILED, IGNORED, SKIPPED)  # can be submitted again from the log


@dataclass(frozen=True)
class QueuedScrobble:
    id: int
    service: str
    listened_at: int
    track: PlayedTrack
    status: str
    attempts: int
    last_error: str


def _track_to_json(t: PlayedTrack) -> str:
    d = asdict(t)
    d["artist_mbids"] = list(t.artist_mbids)
    return json.dumps(d, ensure_ascii=False)


def _track_from_json(s: str) -> PlayedTrack | None:
    try:
        d = json.loads(s)
        return PlayedTrack(
            title=clean_text(d["title"]),
            artist=clean_text(d["artist"]),
            album=clean_text(d["album"]),
            album_artist=clean_text(d["album_artist"]),
            track_number=int(d["track_number"]),
            duration_s=int(d["duration_s"]),
            disc_number=int(d.get("disc_number", 1)),
            recording_mbid=clean_text(d.get("recording_mbid", ""), 36),
            release_mbid=clean_text(d.get("release_mbid", ""), 36),
            artist_mbids=tuple(clean_text(x, 36) for x in d.get("artist_mbids", [])[:20]),
        )
    except (ValueError, KeyError, TypeError):
        return None


class Store:
    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        if not path.exists():
            # Create with owner-only permissions before SQLite opens it.
            fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        os.chmod(path, 0o600)
        with self._conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self._path, timeout=15)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                yield conn
        finally:
            conn.close()

    # --- rename list -----------------------------------------------------

    def get_overrides(self, disc_id: str) -> dict[int, Override]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT disc_id, track_number, title, artist, album, album_artist "
                "FROM overrides WHERE disc_id = ?",
                (disc_id,),
            ).fetchall()
        return {r[1]: Override(*r) for r in rows}

    def all_overrides(self) -> list[Override]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT disc_id, track_number, title, artist, album, album_artist "
                "FROM overrides ORDER BY album, disc_id, track_number"
            ).fetchall()
        return [Override(*r) for r in rows]

    def save_overrides(self, overrides: list[Override]) -> None:
        now = int(time.time())
        rows = []
        for o in overrides:
            if not (1 <= o.track_number <= 99):
                raise ValueError("track number out of range")
            vals = [clean_text(v, MAX_FIELD_LEN) for v in (o.title, o.artist, o.album, o.album_artist)]
            if not vals[0] or not vals[1]:
                raise ValueError("title and artist are required")
            rows.append((o.disc_id, o.track_number, *vals, now))
        with self._lock, self._conn() as c:
            c.executemany(
                "INSERT INTO overrides (disc_id, track_number, title, artist, album, "
                "album_artist, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(disc_id, track_number) DO UPDATE SET title=excluded.title, "
                "artist=excluded.artist, album=excluded.album, "
                "album_artist=excluded.album_artist, updated_at=excluded.updated_at",
                rows,
            )

    def delete_overrides(self, keys: list[tuple[str, int]]) -> None:
        with self._lock, self._conn() as c:
            c.executemany(
                "DELETE FROM overrides WHERE disc_id = ? AND track_number = ?", keys
            )

    # --- remembered release choice ---------------------------------------

    def get_release_choice(self, disc_id: str) -> str | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT release_mbid FROM release_choice WHERE disc_id = ?", (disc_id,)
            ).fetchone()
        return row[0] if row else None

    def set_release_choice(self, disc_id: str, release_mbid: str) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO release_choice (disc_id, release_mbid, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(disc_id) DO UPDATE SET release_mbid=excluded.release_mbid, "
                "updated_at=excluded.updated_at",
                (disc_id, release_mbid, int(time.time())),
            )

    # --- scrobble log / offline queue ------------------------------------

    def enqueue(self, service: str, listened_at: int, track: PlayedTrack,
                status: str = PENDING) -> int:
        if status not in (PENDING, SKIPPED):
            raise ValueError("invalid initial status")
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT INTO scrobbles (service, listened_at, track_json, status, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (service, listened_at, _track_to_json(track), status, int(time.time())),
            )
            return int(cur.lastrowid)

    def pending(self, service: str, limit: int) -> list[QueuedScrobble]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, service, listened_at, track_json, status, attempts, last_error "
                "FROM scrobbles WHERE service = ? AND status = ? "
                "ORDER BY listened_at, id LIMIT ?",
                (service, PENDING, limit),
            ).fetchall()
        out = []
        bad = []
        for r in rows:
            track = _track_from_json(r[3])
            if track is None:
                bad.append(r[0])
                continue
            out.append(QueuedScrobble(r[0], r[1], r[2], track, r[4], r[5], r[6]))
        for i in bad:
            self.mark(i, FAILED, "corrupt queue entry")
        return out

    def mark(self, scrobble_id: int, status: str, error: str = "") -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "UPDATE scrobbles SET status = ?, last_error = ?, attempts = attempts + 1, "
                "sent_at = CASE WHEN ? = 'sent' THEN ? ELSE sent_at END WHERE id = ?",
                (status, error[:500], status, int(time.time()), scrobble_id),
            )

    def note_attempt(self, ids: list[int], error: str) -> None:
        with self._lock, self._conn() as c:
            c.executemany(
                "UPDATE scrobbles SET attempts = attempts + 1, last_error = ? WHERE id = ?",
                [(error[:500], i) for i in ids],
            )

    def resubmit(self, ids: list[int] | None = None) -> int:
        """Queue unsent entries (failed, rejected, or played while scrobbling
        was off) for sending. ids=None means all of them."""
        marks = ",".join("?" * len(UNSENT))
        with self._lock, self._conn() as c:
            if ids is None:
                cur = c.execute(
                    f"UPDATE scrobbles SET status = ?, last_error = '' WHERE status IN ({marks})",
                    (PENDING, *UNSENT),
                )
                return cur.rowcount
            n = 0
            for i in ids:
                n += c.execute(
                    f"UPDATE scrobbles SET status = ?, last_error = '' "
                    f"WHERE id = ? AND status IN ({marks})",
                    (PENDING, i, *UNSENT),
                ).rowcount
            return n

    def retry_failed(self, service: str | None = None) -> int:
        with self._lock, self._conn() as c:
            if service:
                cur = c.execute(
                    "UPDATE scrobbles SET status = ? WHERE status = ? AND service = ?",
                    (PENDING, FAILED, service),
                )
            else:
                cur = c.execute(
                    "UPDATE scrobbles SET status = ? WHERE status = ?", (PENDING, FAILED)
                )
            return cur.rowcount

    def counts(self) -> dict[str, dict[str, int]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT service, status, COUNT(*) FROM scrobbles GROUP BY service, status"
            ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for service, status, n in rows:
            out.setdefault(service, {})[status] = n
        return out

    def history(self, limit: int = 500) -> list[QueuedScrobble]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, service, listened_at, track_json, status, attempts, last_error "
                "FROM scrobbles ORDER BY listened_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            track = _track_from_json(r[3])
            if track is not None:
                out.append(QueuedScrobble(r[0], r[1], r[2], track, r[4], r[5], r[6]))
        return out
