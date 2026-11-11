from cd_scrobbler.models import PlayedTrack
from cd_scrobbler.rules import PlayTracker, threshold_s


def track(duration, artist="A", title="T"):
    return PlayedTrack(title=title, artist=artist, album="Al", album_artist="A",
                       track_number=1, duration_s=duration)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(clock, wall=lambda: 1_700_000_000):
    fired = []
    tr = PlayTracker(lambda t, ts: fired.append((t, ts)), clock=clock, wall=wall)
    return tr, fired


def test_threshold():
    assert threshold_s(30) is None
    assert threshold_s(31) == 15.5
    assert threshold_s(300) == 150
    assert threshold_s(480) == 240
    assert threshold_s(1200) == 240


def test_scrobbles_at_half():
    c = Clock()
    tr, fired = make(c)
    tr.start(track(200))
    c.t += 99
    tr.check()
    assert not fired
    c.t += 1
    tr.check()
    assert len(fired) == 1
    assert fired[0][1] == 1_700_000_000  # start time, not threshold time
    c.t += 100
    tr.check()
    assert len(fired) == 1  # only once


def test_four_minute_cap():
    c = Clock()
    tr, fired = make(c)
    tr.start(track(1200))
    c.t += 239
    tr.check()
    assert not fired
    c.t += 1
    tr.check()
    assert fired


def test_pause_time_not_counted():
    c = Clock()
    tr, fired = make(c)
    tr.start(track(200))
    c.t += 60
    tr.pause()
    c.t += 1000
    tr.check()
    assert not fired
    tr.resume()
    c.t += 39
    tr.check()
    assert not fired
    c.t += 1
    tr.check()
    assert fired


def test_short_track_never_scrobbles():
    c = Clock()
    tr, fired = make(c)
    tr.start(track(30))
    c.t += 30
    tr.check()
    assert not fired


def test_unknown_artist_not_scrobbled():
    c = Clock()
    tr, fired = make(c)
    tr.start(track(100, artist="Unknown Artist"))
    c.t += 100
    tr.check()
    assert not fired


def test_new_track_checks_previous():
    c = Clock()
    tr, fired = make(c)
    tr.start(track(100, title="one"))
    c.t += 50
    tr.start(track(100, title="two"))  # skipped right at threshold
    assert [f[0].title for f in fired] == ["one"]


def test_stop_before_threshold():
    c = Clock()
    tr, fired = make(c)
    tr.start(track(100))
    c.t += 49
    tr.stop()
    c.t += 100
    tr.check()
    assert not fired
