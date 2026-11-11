"""MusicBrainz disc lookup and Cover Art Archive fetches."""

from __future__ import annotations

import logging
import re
import threading
import time
from urllib.parse import quote

from cd_scrobbler import net
from cd_scrobbler.models import Album, DiscToc, ReleaseCandidate, Track, clean_text

log = logging.getLogger(__name__)

API = "https://musicbrainz.org/ws/2"
COVER_ART = "https://coverartarchive.org"

_MBID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DISCID = re.compile(r"^[A-Za-z0-9._-]{28}$")


def valid_mbid(value: object) -> str:
    return value if isinstance(value, str) and _MBID.match(value) else ""


class _Throttle:
    """MusicBrainz allows ~1 request/second per client."""

    def __init__(self, interval: float = 1.1):
        self._interval = interval
        self._last = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            delay = self._last + self._interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._last = time.monotonic()


_throttle = _Throttle()


def _artist_credit(credit: object) -> tuple[str, tuple[str, ...]]:
    if not isinstance(credit, list):
        return "", ()
    name = ""
    ids: list[str] = []
    for part in credit[:50]:
        if not isinstance(part, dict):
            continue
        name += clean_text(part.get("name")) + (
            part.get("joinphrase") if isinstance(part.get("joinphrase"), str) else ""
        )
        artist = part.get("artist")
        if isinstance(artist, dict) and valid_mbid(artist.get("id")):
            ids.append(artist["id"])
    return clean_text(name), tuple(ids)


def _medium_for_disc(release: dict, disc_id: str) -> dict | None:
    media = release.get("media")
    if not isinstance(media, list):
        return None
    for medium in media:
        if not isinstance(medium, dict):
            continue
        discs = medium.get("discs")
        if isinstance(discs, list) and any(
            isinstance(d, dict) and d.get("id") == disc_id for d in discs
        ):
            return medium
    return None


def _parse_release(release: object, toc: DiscToc) -> ReleaseCandidate | None:
    if not isinstance(release, dict):
        return None
    mbid = valid_mbid(release.get("id"))
    medium = _medium_for_disc(release, toc.disc_id)
    if not mbid or medium is None:
        return None
    mb_tracks = medium.get("tracks")
    if not isinstance(mb_tracks, list):
        return None
    album_artist, _ = _artist_credit(release.get("artist-credit"))
    album_title = clean_text(release.get("title"))

    tracks: list[Track] = []
    for i, toc_track in enumerate(toc.tracks):
        mbt = mb_tracks[i] if i < len(mb_tracks) and isinstance(mb_tracks[i], dict) else {}
        recording = mbt.get("recording") if isinstance(mbt.get("recording"), dict) else {}
        artist, artist_ids = _artist_credit(mbt.get("artist-credit"))
        if not artist:
            artist, artist_ids = _artist_credit(recording.get("artist-credit"))
        tracks.append(
            Track(
                number=toc_track.number,
                title=clean_text(mbt.get("title")) or clean_text(recording.get("title")),
                artist=artist or album_artist,
                duration_s=toc_track.duration_s,
                recording_mbid=valid_mbid(recording.get("id")),
                artist_mbids=artist_ids,
            )
        )

    label = catno = ""
    label_info = release.get("label-info")
    if isinstance(label_info, list) and label_info and isinstance(label_info[0], dict):
        li = label_info[0]
        catno = clean_text(li.get("catalog-number"))
        if isinstance(li.get("label"), dict):
            label = clean_text(li["label"].get("name"))

    position = medium.get("position") if isinstance(medium.get("position"), int) else 1
    media = release.get("media") if isinstance(release.get("media"), list) else []
    date = clean_text(release.get("date"), 32)
    group = release.get("release-group")
    group_mbid = valid_mbid(group.get("id")) if isinstance(group, dict) else ""
    album = Album(
        title=album_title,
        artist=album_artist,
        tracks=tuple(tracks),
        source="musicbrainz",
        release_mbid=mbid,
        release_group_mbid=group_mbid,
        disc_number=position,
        date=date,
    )
    return ReleaseCandidate(
        release_mbid=mbid,
        title=album_title,
        artist=album_artist,
        date=date,
        country=clean_text(release.get("country"), 8),
        label=label,
        catalog_number=catno,
        barcode=clean_text(release.get("barcode"), 32),
        format=clean_text(medium.get("format"), 64),
        medium_position=position,
        medium_count=len(media),
        album=album,
    )


def parse_discid_response(data: object, toc: DiscToc) -> list[ReleaseCandidate]:
    if not isinstance(data, dict) or not isinstance(data.get("releases"), list):
        return []
    out = []
    for r in data["releases"][:100]:
        cand = _parse_release(r, toc)
        if cand is not None:
            out.append(cand)
    return out


def lookup_disc(session, toc: DiscToc) -> list[ReleaseCandidate]:
    """Return matching releases; [] if MusicBrainz doesn't know the disc.

    Raises net.NetworkError when MusicBrainz can't be reached.
    """
    if not _DISCID.match(toc.disc_id):
        return []
    _throttle.wait()
    url = f"{API}/discid/{quote(toc.disc_id, safe='')}"
    status, data = net.request_json(
        session,
        "GET",
        url,
        params={"inc": "recordings artist-credits labels release-groups", "fmt": "json", "cdstubs": "no"},
        headers={"Accept": "application/json"},
    )
    if status == 404:
        return []
    if status != 200:
        log.warning("MusicBrainz returned HTTP %s", status)
        return []
    return parse_discid_response(data, toc)


_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF8", b"RIFF")


COVER_SIZES = (250, 500, 1200)


def _fetch_image(session, url: str) -> tuple[int, bytes | None]:
    try:
        status, body, _ = net.request(
            session, "GET", url, limit=net.MAX_IMAGE_BYTES, follow_redirects=True
        )
    except (net.NetworkError, ValueError) as exc:
        log.info("Cover art download failed: %s", exc)
        return 0, None
    if status == 200 and body.startswith(_IMAGE_MAGIC):
        return status, body
    return status, None


def fetch_cover(session, release_mbid: str, release_group_mbid: str = "",
                size: int = 250) -> bytes | None:
    """Front cover image bytes, or None. Never raises for network issues.

    Tries the exact release (edition) first. Many editions have no artwork
    uploaded, so it then falls back to the release group, for which the Cover
    Art Archive picks a representative front cover from any edition.
    """
    if size not in COVER_SIZES:
        raise ValueError("unsupported cover size")
    tried = []
    for kind, mbid in (("release", release_mbid), ("release-group", release_group_mbid)):
        if not valid_mbid(mbid):
            continue
        status, body = _fetch_image(session, f"{COVER_ART}/{kind}/{mbid}/front-{size}")
        if body is not None:
            return body
        tried.append(f"{kind} HTTP {status}" if status else f"{kind} unreachable")
    log.info("No cover art found (%s)", ", ".join(tried) or "no MusicBrainz IDs")
    return None
