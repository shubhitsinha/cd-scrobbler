import hashlib
import json

import pytest

from cd_scrobbler import net
from cd_scrobbler.models import PlayedTrack
from cd_scrobbler.services import AuthError, TemporaryError
from cd_scrobbler.services.lastfm import LastFm, sign
from cd_scrobbler.services.listenbrainz import ListenBrainz
from cd_scrobbler.store import QueuedScrobble

KEY = "a" * 32
SECRET = "b" * 32
TOKEN = "0123abcd-0123-4567-89ab-0123456789ab"

T = PlayedTrack(title="Song", artist="Artist", album="Album", album_artist="Various Artists",
                track_number=3, duration_s=200, recording_mbid="", release_mbid="")


def q(i, ts=1_700_000_000):
    return QueuedScrobble(i, "x", ts, T, "pending", 0, "")


class FakeResp:
    def __init__(self, status, body, headers=None):
        self.status_code = status
        self._body = json.dumps(body).encode() if not isinstance(body, bytes) else body
        self.headers = headers or {}
        self.is_redirect = False

    def iter_content(self, n):
        yield self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_signature_matches_spec():
    params = {"method": "auth.getSession", "api_key": KEY, "token": "tok", "format": "json"}
    expected = hashlib.md5(f"api_key{KEY}methodauth.getSessiontokentok{SECRET}".encode()).hexdigest()
    assert sign(params, SECRET) == expected


def test_lastfm_rejects_bad_keys():
    with pytest.raises(AuthError):
        LastFm(FakeSession(), "short", SECRET)


def test_lastfm_https_and_post_only():
    s = FakeSession(FakeResp(200, {"nowplaying": {}}))
    LastFm(s, KEY, SECRET, "s" * 32).now_playing(T)
    method, url, kw = s.calls[0]
    assert method == "POST" and url.startswith("https://")
    assert "params" not in kw  # secrets never in URL
    data = kw["data"]
    assert data["sk"] == "s" * 32 and "api_sig" in data
    assert data["albumArtist"] == "Various Artists"
    assert kw["allow_redirects"] is False


def test_lastfm_scrobble_ignored_and_daily_limit():
    body = {"scrobbles": {"@attr": {"accepted": 1, "ignored": 2}, "scrobble": [
        {"ignoredMessage": {"code": "0"}},
        {"ignoredMessage": {"code": "3"}},
        {"ignoredMessage": {"code": "5"}},
    ]}}
    s = FakeSession(FakeResp(200, body))
    r = LastFm(s, KEY, SECRET, "s" * 32).scrobble([q(1), q(2), q(3)])
    assert r.sent == [1]
    assert list(r.ignored) == [2]
    assert not r.failed  # 3 stays pending
    data = s.calls[0][2]["data"]
    assert data["timestamp[2]"] == "1700000000"


def test_lastfm_auth_error():
    s = FakeSession(FakeResp(403, {"error": 9, "message": "Invalid session key"}))
    with pytest.raises(AuthError):
        LastFm(s, KEY, SECRET, "s" * 32).scrobble([q(1)])


def test_lastfm_offline_is_temporary():
    import requests

    s = FakeSession(requests.ConnectionError("down"))
    with pytest.raises(TemporaryError):
        LastFm(s, KEY, SECRET, "s" * 32).scrobble([q(1)])


def test_lastfm_bad_entry_isolated():
    s = FakeSession(
        FakeResp(400, {"error": 6, "message": "Invalid parameters"}),
        FakeResp(200, {"scrobbles": {"scrobble": {"ignoredMessage": {"code": "0"}}}}),
        FakeResp(400, {"error": 6, "message": "Invalid parameters"}),
    )
    r = LastFm(s, KEY, SECRET, "s" * 32).scrobble([q(1), q(2)])
    assert r.sent == [1] and list(r.failed) == [2]


def test_listenbrainz_payload():
    s = FakeSession(FakeResp(200, {"status": "ok"}))
    lb = ListenBrainz(s, TOKEN)
    lb.scrobble([q(1)])
    method, url, kw = s.calls[0]
    assert url == "https://api.listenbrainz.org/1/submit-listens"
    assert kw["headers"]["Authorization"] == f"Token {TOKEN}"
    body = json.loads(kw["data"])
    assert body["listen_type"] == "single"
    listen = body["payload"][0]
    assert listen["listened_at"] == 1_700_000_000
    assert listen["track_metadata"]["artist_name"] == "Artist"
    assert listen["track_metadata"]["additional_info"]["duration_ms"] == 200_000


def test_listenbrainz_now_playing_has_no_timestamp():
    s = FakeSession(FakeResp(200, {"status": "ok"}))
    ListenBrainz(s, TOKEN).now_playing(T)
    body = json.loads(s.calls[0][2]["data"])
    assert body["listen_type"] == "playing_now"
    assert "listened_at" not in body["payload"][0]


def test_listenbrainz_errors():
    with pytest.raises(AuthError):
        ListenBrainz(FakeSession(FakeResp(401, {"error": "bad token"})), TOKEN).now_playing(T)
    with pytest.raises(TemporaryError):
        ListenBrainz(FakeSession(FakeResp(503, b"")), TOKEN).now_playing(T)
    with pytest.raises(TemporaryError):
        ListenBrainz(FakeSession(FakeResp(429, b"")), TOKEN).now_playing(T)


def test_net_refuses_http():
    with pytest.raises(ValueError):
        net.request(FakeSession(), "GET", "http://example.com/")


def test_net_size_cap():
    s = FakeSession(FakeResp(200, b"x" * 100))
    with pytest.raises(net.NetworkError):
        net.request(s, "GET", "https://example.com/", limit=10)


def test_net_redirect_to_http_refused():
    r = FakeResp(302, b"", {"Location": "http://evil.example/"})
    r.is_redirect = True
    with pytest.raises(ValueError):
        net.request(FakeSession(r), "GET", "https://example.com/", follow_redirects=True)


@pytest.mark.parametrize("token", ["abc", "a" * 32, "Ab-12_x.Z" * 5, "x" * 300])
def test_lastfm_token_formats_accepted(token):
    s = FakeSession(FakeResp(200, {"token": token}))
    assert LastFm(s, KEY, SECRET).get_token() == token


@pytest.mark.parametrize("token", [None, 123, "", "has space", "tab\there", "ü" * 10, "x" * 600])
def test_lastfm_bad_token_rejected_without_leaking(token):
    s = FakeSession(FakeResp(200, {"token": token}))
    with pytest.raises(TemporaryError) as e:
        LastFm(s, KEY, SECRET).get_token()
    if isinstance(token, str) and token:
        assert token not in str(e.value)


def test_lastfm_session():
    s = FakeSession(FakeResp(200, {"session": {"name": "me", "key": "k3y-value.1", "subscriber": 0}}))
    assert LastFm(s, KEY, SECRET).get_session("tok") == ("me", "k3y-value.1")
