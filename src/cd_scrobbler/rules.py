"""Last.fm scrobbling rules, applied to both services.

From https://www.last.fm/api/scrobbling:
  * The track must be longer than 30 seconds.
  * The track must have been played for at least half its duration,
    or for 4 minutes, whichever occurs earlier.
  * The scrobble timestamp is the time the track *started* playing (UTC).

"Played" means time actually spent playing: paused time and seeking forward
do not count.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from cd_scrobbler.models import PlayedTrack

MIN_TRACK_LENGTH_S = 30
MAX_THRESHOLD_S = 240


def threshold_s(duration_s: int) -> float | None:
    """Seconds of play needed to scrobble, or None if the track never qualifies."""
    if duration_s <= MIN_TRACK_LENGTH_S:
        return None
    return min(duration_s / 2, MAX_THRESHOLD_S)


@dataclass
class PlaySession:
    track: PlayedTrack
    started_at: int  # unix seconds, UTC
    played_s: float = 0.0
    scrobbled: bool = False
    _resumed_at: float | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.threshold = threshold_s(self.track.duration_s)


class PlayTracker:
    """Accumulates actual play time for the current track and decides when to scrobble.

    `clock` is a monotonic clock and `wall` a wall clock; both are injectable for tests.
    """

    def __init__(
        self,
        on_scrobble: Callable[[PlayedTrack, int], None],
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ):
        self._on_scrobble = on_scrobble
        self._clock = clock
        self._wall = wall
        self.session: PlaySession | None = None

    def start(self, track: PlayedTrack) -> None:
        """A new play of a track began (playing state)."""
        self.check()
        self.session = PlaySession(track=track, started_at=int(self._wall()))
        self.session._resumed_at = self._clock()

    def pause(self) -> None:
        s = self.session
        if s and s._resumed_at is not None:
            s.played_s += self._clock() - s._resumed_at
            s._resumed_at = None
            self.check()

    def resume(self) -> None:
        s = self.session
        if s and s._resumed_at is None:
            s._resumed_at = self._clock()

    def stop(self) -> None:
        self.pause()
        self.session = None

    def played_s(self) -> float:
        s = self.session
        if not s:
            return 0.0
        extra = self._clock() - s._resumed_at if s._resumed_at is not None else 0.0
        return s.played_s + extra

    def check(self) -> None:
        """Call periodically; fires on_scrobble once when the threshold is crossed."""
        s = self.session
        if not s or s.scrobbled or s.threshold is None:
            return
        if self.played_s() >= s.threshold:
            s.scrobbled = True
            if s.track.scrobblable:
                self._on_scrobble(s.track, s.started_at)

    def progress(self) -> tuple[float, float | None, bool]:
        """(played seconds, threshold seconds or None, already scrobbled)."""
        s = self.session
        if not s:
            return 0.0, None, False
        return self.played_s(), s.threshold, s.scrobbled
