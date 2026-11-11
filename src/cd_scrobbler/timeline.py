"""Map between whole-disc playback time and (track, time-within-track).

The player streams the disc continuously from the start of the first audio
track, so GStreamer reports positions on a single disc-wide timeline.
"""

from __future__ import annotations

from bisect import bisect_right

from cd_scrobbler.models import TocTrack

SECTORS_PER_SECOND = 75


class DiscTimeline:
    def __init__(self, tracks: list[TocTrack] | tuple[TocTrack, ...]):
        self.tracks = sorted(tracks, key=lambda t: t.offset)
        base = self.tracks[0].offset if self.tracks else 0
        self._starts = [(t.offset - base) / SECTORS_PER_SECOND for t in self.tracks]
        self._numbers = [t.number for t in self.tracks]
        self.end_s = (
            (self.tracks[-1].offset + self.tracks[-1].sectors - base) / SECTORS_PER_SECOND
            if self.tracks else 0.0
        )

    @property
    def numbers(self) -> list[int]:
        return list(self._numbers)

    def __contains__(self, number: int) -> bool:
        return number in self._numbers

    def start_of(self, number: int) -> float:
        return self._starts[self._numbers.index(number)]

    def length_of(self, number: int) -> float:
        i = self._numbers.index(number)
        return self.tracks[i].sectors / SECTORS_PER_SECOND

    def track_at(self, disc_s: float) -> int | None:
        """Track playing at this disc position, or None past the last audio track."""
        if not self._starts or disc_s >= self.end_s:
            return None
        i = bisect_right(self._starts, max(0.0, disc_s)) - 1
        return self._numbers[max(i, 0)]

    def neighbour(self, number: int | None, step: int) -> int | None:
        if number not in self._numbers:
            return None
        i = self._numbers.index(number) + step
        return self._numbers[i] if 0 <= i < len(self._numbers) else None
