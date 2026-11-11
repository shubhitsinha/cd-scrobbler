"""Plain data types shared across the application."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

UNKNOWN_ARTIST = "Unknown Artist"
UNKNOWN_ALBUM = "Unknown Album"

# Upper bound for any single metadata text field we accept from any source.
MAX_FIELD_LEN = 1024


def clean_text(value: object, limit: int = MAX_FIELD_LEN) -> str:
    """Coerce untrusted input to a single-line, printable, bounded string."""
    if not isinstance(value, str):
        return ""
    out = "".join(ch if ch.isprintable() else " " for ch in value)
    return " ".join(out.split())[:limit]


@dataclass(frozen=True)
class TocTrack:
    number: int
    offset: int  # sectors, incl. 150-sector lead-in
    sectors: int

    @property
    def duration_s(self) -> int:
        return round(self.sectors / 75)


@dataclass(frozen=True)
class DiscToc:
    disc_id: str
    first_track: int
    last_track: int
    tracks: tuple[TocTrack, ...]
    toc_string: str = ""  # MusicBrainz "toc" parameter form


@dataclass(frozen=True)
class Track:
    number: int
    title: str
    artist: str
    duration_s: int
    recording_mbid: str = ""
    artist_mbids: tuple[str, ...] = ()
    overridden: bool = False


@dataclass(frozen=True)
class Album:
    title: str
    artist: str
    tracks: tuple[Track, ...]
    source: str  # "musicbrainz" | "cdtext" | "none"
    release_mbid: str = ""
    release_group_mbid: str = ""
    disc_number: int = 1
    date: str = ""

    def track(self, number: int) -> Track | None:
        for t in self.tracks:
            if t.number == number:
                return t
        return None


@dataclass(frozen=True)
class ReleaseCandidate:
    """One MusicBrainz release that contains the inserted disc."""

    release_mbid: str
    title: str
    artist: str
    date: str
    country: str
    label: str
    catalog_number: str
    barcode: str
    format: str
    medium_position: int
    medium_count: int
    album: Album = field(compare=False, repr=False)


@dataclass(frozen=True)
class Override:
    """User rename for one track, keyed by (disc_id, track_number)."""

    disc_id: str
    track_number: int
    title: str
    artist: str
    album: str
    album_artist: str


@dataclass(frozen=True)
class PlayedTrack:
    """Everything a scrobble service needs about one track play."""

    title: str
    artist: str
    album: str
    album_artist: str
    track_number: int
    duration_s: int
    disc_number: int = 1
    recording_mbid: str = ""
    release_mbid: str = ""
    artist_mbids: tuple[str, ...] = ()

    def without_mbids(self) -> "PlayedTrack":
        return replace(self, recording_mbid="", release_mbid="", artist_mbids=())

    @property
    def scrobblable(self) -> bool:
        return bool(self.title and self.artist and self.artist != UNKNOWN_ARTIST)
