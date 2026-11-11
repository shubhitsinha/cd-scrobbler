import os
import stat
import threading
import time

import pytest

from cd_scrobbler import credentials, metadata, musicbrainz
from cd_scrobbler.disc import CdText, parse_cd_info
from cd_scrobbler.models import DiscToc, Override, PlayedTrack, TocTrack
from cd_scrobbler.scrobbler import LASTFM, LISTENBRAINZ, ScrobbleManager
from cd_scrobbler.services import AuthError, BatchResult, TemporaryError
from cd_scrobbler.store import FAILED, IGNORED, PENDING, SENT, Store

DISC_ID = "lwHl8fGzJyLXQR33ug60E8jhf4k-"
TOC = DiscToc(DISC_ID, 1, 2, (TocTrack(1, 150, 15000), TocTrack(2, 15150, 1500)))
MBID = "11111111-2222-3333-4444-555555555555"
REC = "aaaaaaaa-2222-3333-4444-555555555555"
ART = "bbbbbbbb-2222-3333-4444-555555555555"


def mb_release(mbid=MBID, title="Album", disc=DISC_ID):
    return {
        "id": mbid, "title": title, "date": "1999", "country": "GB",
        "artist-credit": [{"name": "Band", "joinphrase": "", "artist": {"id": ART}}],
        "label-info": [{"catalog-number": "CAT1", "label": {"name": "Lbl"}}],
        "media": [{
            "position": 1, "format": "CD", "discs": [{"id": disc}],
            "tracks": [
                {"title": "First <b>Song</b>", "recording": {"id": REC},
                 "artist-credit": [{"name": "Band", "joinphrase": " feat. ", "artist": {"id": ART}},
                                   {"name": "Guest", "joinphrase": ""}]},
                {"title": "", "recording": {"id": "not-an-mbid", "title": ""}},
            ],
        }],
    }


def test_musicbrainz_parse():
    cands = musicbrainz.parse_discid_response({"releases": [mb_release(), "junk", {"id": "x"}]}, TOC)
    assert len(cands) == 1
    c = cands[0]
    assert c.label == "Lbl" and c.catalog_number == "CAT1"
    t1, t2 = c.album.tracks
    assert t1.title == "First <b>Song</b>"  # stored verbatim; UI renders as plain text
    assert t1.artist == "Band feat. Guest"
    assert t1.recording_mbid == REC and t1.duration_s == 200
    assert t2.artist == "Band" and t2.recording_mbid == ""


def test_musicbrainz_skips_release_without_this_disc():
    assert musicbrainz.parse_discid_response({"releases": [mb_release(disc="other")]}, TOC) == []


CD_INFO = """CD-ROM Track List (1 - 2)
  #: MSF       LSN    Type   Green? Copy?
Language 0 'English':
CD-TEXT for Disc:
\tTITLE: Text Album
\tPERFORMER: Text Artist
CD-TEXT for Track  1:
\tTITLE: One\x07
\tPERFORMER: Someone
CD-TEXT for Track  2:
\tTITLE: Two
Language 1 'German':
CD-TEXT for Disc:
\tTITLE: Deutsch
"""


def test_cd_info_parse():
    ct = parse_cd_info(CD_INFO)
    assert ct.album_title == "Text Album" and ct.album_artist == "Text Artist"
    assert ct.titles == {1: "One", 2: "Two"}
    assert ct.artists == {1: "Someone"}
    album = metadata.from_cdtext(TOC, ct)
    assert album.source == "cdtext"
    assert album.tracks[1].artist == "Text Artist"


def test_no_cdtext_placeholder_not_scrobblable():
    album = metadata.from_cdtext(TOC, CdText())
    assert album.source == "none"
    pt = metadata.played_track(album, {}, 1)
    assert pt.title == "Track 1" and not pt.scrobblable
    assert pt.album == ""  # placeholder album not sent


def test_overrides_win_and_drop_mbids(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    album = musicbrainz.parse_discid_response({"releases": [mb_release()]}, TOC)[0].album
    store.save_overrides([Override(DISC_ID, 1, "Song (Live)", "Band", "Album - Deluxe", "Band")])
    renamed, per = metadata.apply_overrides(album, store.get_overrides(DISC_ID))
    assert renamed.title == "Album - Deluxe"
    pt1 = metadata.played_track(renamed, per, 1)
    assert pt1.title == "Song (Live)" and pt1.album == "Album - Deluxe"
    assert pt1.recording_mbid == "" and pt1.release_mbid == ""
    pt2 = metadata.played_track(renamed, per, 2)
    assert pt2.album == "Album" and pt2.release_mbid == MBID


def test_store_permissions_and_injection(tmp_path):
    p = tmp_path / "db.sqlite3"
    store = Store(p)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    evil = "x'); DROP TABLE overrides; --"
    store.save_overrides([Override(evil, 1, evil, evil, evil, evil)])
    assert store.get_overrides(evil)[1].title == evil
    with pytest.raises(ValueError):
        store.save_overrides([Override("d", 1, "", "a", "b", "c")])


def test_release_choice(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    assert store.get_release_choice(DISC_ID) is None
    store.set_release_choice(DISC_ID, MBID)
    store.set_release_choice(DISC_ID, REC)
    assert store.get_release_choice(DISC_ID) == REC


# --- scrobble manager ------------------------------------------------------

T = PlayedTrack(title="Song", artist="Artist", album="A", album_artist="Artist",
                track_number=1, duration_s=200)


class FakeClient:
    def __init__(self):
        self.mode = "ok"
        self.sent = []
        self.now = []
        self.event = threading.Event()

    def now_playing(self, t):
        self.now.append(t)

    def scrobble(self, batch):
        try:
            if self.mode == "offline":
                raise TemporaryError("offline")
            if self.mode == "auth":
                raise AuthError("bad")
            self.sent += [b.id for b in batch]
            return BatchResult(sent=[b.id for b in batch])
        finally:
            self.event.set()


def wait_for(pred, timeout=3):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_offline_queue_then_flush(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    lf, lb = FakeClient(), FakeClient()
    lf.mode = "offline"
    m = ScrobbleManager(store)
    m.configure(LASTFM, True, lf)
    m.configure(LISTENBRAINZ, True, lb)
    m.start()
    try:
        m.scrobble(T, 1_700_000_000)
        assert wait_for(lambda: store.counts().get(LISTENBRAINZ, {}).get(SENT) == 1)
        assert wait_for(lambda: lf.event.is_set())
        assert store.counts()[LASTFM] == {PENDING: 1}
        # Network back.
        lf.mode = "ok"
        m.wake()
        assert wait_for(lambda: store.counts()[LASTFM] == {SENT: 1})
        assert store.history()[0].listened_at == 1_700_000_000
    finally:
        m.shutdown()


def test_queue_survives_restart(tmp_path):
    p = tmp_path / "db.sqlite3"
    store = Store(p)
    m = ScrobbleManager(store)
    m.configure(LASTFM, True, None)  # enabled, not yet logged in
    m.scrobble(T, 1_700_000_000)
    assert Store(p).counts()[LASTFM] == {PENDING: 1}


def test_disabled_service_not_queued(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    m = ScrobbleManager(store)
    m.configure(LASTFM, False, None)
    m.configure(LISTENBRAINZ, False, None)
    m.scrobble(T, 1)
    assert store.counts() == {}


def test_auth_failure_keeps_queue(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    c = FakeClient()
    c.mode = "auth"
    statuses = []
    m = ScrobbleManager(store, on_status=lambda *a: statuses.append(a))
    m.configure(LASTFM, True, c)
    m.start()
    try:
        m.scrobble(T, 1)
        assert wait_for(lambda: any(s[1] == "auth failed" for s in statuses))
        assert store.counts()[LASTFM] == {PENDING: 1}
    finally:
        m.shutdown()


def test_mark_statuses(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    a = store.enqueue(LASTFM, 1, T)
    b = store.enqueue(LASTFM, 2, T)
    store.mark(a, IGNORED, "too old")
    store.mark(b, FAILED, "bad")
    assert store.pending(LASTFM, 10) == []
    assert store.retry_failed() == 1
    assert [x.id for x in store.pending(LASTFM, 10)] == [b]


# --- credentials -------------------------------------------------------------

def test_insecure_keyring_refused(monkeypatch):
    import keyring.backends.fail

    monkeypatch.setattr(credentials, "_backend", None)
    monkeypatch.setattr(credentials.keyring, "get_keyring", lambda: keyring.backends.fail.Keyring())
    with pytest.raises(credentials.InsecureKeyringError):
        credentials.set_secret(credentials.LISTENBRAINZ_TOKEN, "x" * 36)


def test_redactor():
    import logging

    f = credentials.RedactingFilter()
    f.add("supersecretvalue")
    rec = logging.LogRecord("x", logging.INFO, "", 0, "token=%s", ("supersecretvalue",), None)
    f.filter(rec)
    assert "supersecretvalue" not in rec.getMessage()


# --- cover art ---------------------------------------------------------------

GROUP = "cccccccc-2222-3333-4444-555555555555"


def test_release_group_parsed():
    rel = mb_release()
    rel["release-group"] = {"id": GROUP}
    album = musicbrainz.parse_discid_response({"releases": [rel]}, TOC)[0].album
    assert album.release_group_mbid == GROUP


def test_cover_falls_back_to_release_group(monkeypatch):
    calls = []

    def fake_request(session, method, url, **kw):
        calls.append(url)
        if "/release-group/" in url:
            return 200, b"\xff\xd8\xff\xe0jpeg", {}
        return 404, b"<!doctype html>", {}

    monkeypatch.setattr(musicbrainz.net, "request", fake_request)
    assert musicbrainz.fetch_cover(None, MBID, GROUP, size=1200) == b"\xff\xd8\xff\xe0jpeg"
    assert calls == [
        f"https://coverartarchive.org/release/{MBID}/front-1200",
        f"https://coverartarchive.org/release-group/{GROUP}/front-1200",
    ]


def test_cover_prefers_release_and_rejects_non_images(monkeypatch):
    monkeypatch.setattr(musicbrainz.net, "request", lambda *a, **k: (200, b"\x89PNG\r\n\x1a\nxx", {}))
    assert musicbrainz.fetch_cover(None, MBID, GROUP).startswith(b"\x89PNG")
    monkeypatch.setattr(musicbrainz.net, "request", lambda *a, **k: (200, b"<html>", {}))
    assert musicbrainz.fetch_cover(None, MBID, GROUP) is None
    with pytest.raises(ValueError):
        musicbrainz.fetch_cover(None, MBID, GROUP, size=999)


def test_master_switch_off_records_but_does_not_send(tmp_path):
    from cd_scrobbler.store import SKIPPED

    store = Store(tmp_path / "db.sqlite3")
    c = FakeClient()
    m = ScrobbleManager(store)
    m.configure(LASTFM, True, None)  # not connected yet: pending stays pending
    m.scrobble(T, 1)  # played while on → queued
    m.set_active(False)
    m.scrobble(T, 2)  # played while off → kept in the log, not queued
    m.now_playing(T)
    assert all(job[0] != "now_playing" for job in list(m._jobs.queue))
    assert store.counts()[LASTFM] == {PENDING: 1, SKIPPED: 1}
    m.configure(LASTFM, True, c)
    m.start()
    try:
        # Only the play made while on is delivered.
        assert wait_for(lambda: store.counts()[LASTFM] == {SENT: 1, SKIPPED: 1})
        assert c.now == []
        # The user submits the skipped one from the log.
        skipped = [q.id for q in store.history() if q.status == SKIPPED]
        assert m.resubmit(skipped) == 1
        assert wait_for(lambda: store.counts()[LASTFM] == {SENT: 2})
        assert sorted(q.listened_at for q in store.history()) == [1, 2]  # original play times kept
    finally:
        m.shutdown()


def test_resubmit_only_touches_unsent(tmp_path):
    from cd_scrobbler.store import SKIPPED

    store = Store(tmp_path / "db.sqlite3")
    ids = {s: store.enqueue(LASTFM, 1, T) for s in (SENT, FAILED, IGNORED, PENDING)}
    ids[SKIPPED] = store.enqueue(LASTFM, 1, T, status=SKIPPED)
    for s in (SENT, FAILED, IGNORED):
        store.mark(ids[s], s, "x")
    assert store.resubmit([ids[SENT]]) == 0  # never re-send something already sent
    assert store.resubmit(list(ids.values())) == 3
    assert store.counts()[LASTFM] == {SENT: 1, PENDING: 4}
