"""Combine MusicBrainz data, CD-Text and the user's rename list into final metadata.

Priority per field: user rename > MusicBrainz > CD-Text > placeholder.
"""

from __future__ import annotations

from dataclasses import replace

from cd_scrobbler.disc import CdText
from cd_scrobbler.models import (
    UNKNOWN_ALBUM,
    UNKNOWN_ARTIST,
    Album,
    DiscToc,
    Override,
    PlayedTrack,
    Track,
)


def from_cdtext(toc: DiscToc, cdtext: CdText) -> Album:
    album_artist = cdtext.album_artist
    tracks = tuple(
        Track(
            number=t.number,
            title=cdtext.titles.get(t.number) or f"Track {t.number}",
            artist=cdtext.artists.get(t.number) or album_artist or UNKNOWN_ARTIST,
            duration_s=t.duration_s,
        )
        for t in toc.tracks
    )
    return Album(
        title=cdtext.album_title or UNKNOWN_ALBUM,
        artist=album_artist or UNKNOWN_ARTIST,
        tracks=tracks,
        source="none" if cdtext.empty else "cdtext",
    )


def apply_overrides(album: Album, overrides: dict[int, Override]) -> tuple[Album, dict[int, tuple[str, str]]]:
    """Return the album with track renames applied, plus per-track (album, album_artist).

    Album title / album artist are stored per track in the rename list, so they
    can in principle differ between tracks; the album header uses the values
    from the first overridden track.
    """
    per_track_album: dict[int, tuple[str, str]] = {}
    tracks = []
    for t in album.tracks:
        o = overrides.get(t.number)
        if o:
            tracks.append(replace(t, title=o.title, artist=o.artist, overridden=True))
            per_track_album[t.number] = (o.album, o.album_artist)
        else:
            tracks.append(t)
            per_track_album[t.number] = (album.title, album.artist)
    title, artist = album.title, album.artist
    first = next((overrides[t.number] for t in album.tracks if t.number in overrides), None)
    if first:
        title, artist = first.album, first.album_artist
    return replace(album, tracks=tuple(tracks), title=title, artist=artist), per_track_album


def played_track(album: Album, per_track_album: dict[int, tuple[str, str]], number: int) -> PlayedTrack | None:
    t = album.track(number)
    if t is None:
        return None
    alb, alb_artist = per_track_album.get(number, (album.title, album.artist))
    pt = PlayedTrack(
        title=t.title,
        artist=t.artist,
        album="" if alb == UNKNOWN_ALBUM else alb,
        album_artist="" if alb_artist == UNKNOWN_ARTIST else alb_artist,
        track_number=t.number,
        duration_s=t.duration_s,
        disc_number=album.disc_number,
        recording_mbid=t.recording_mbid,
        release_mbid=album.release_mbid,
        artist_mbids=t.artist_mbids,
    )
    # A user rename must win: don't send MBIDs that would let a service
    # replace the user's names with MusicBrainz's.
    return pt.without_mbids() if t.overridden else pt


def fill_gaps(album: Album, fallback: Album) -> Album:
    """Fill empty MusicBrainz track titles/artists from CD-Text."""
    tracks = []
    for t in album.tracks:
        fb = fallback.track(t.number)
        if fb and (not t.title or not t.artist):
            t = replace(t, title=t.title or fb.title, artist=t.artist or fb.artist)
        tracks.append(t)
    return replace(album, tracks=tuple(tracks))
