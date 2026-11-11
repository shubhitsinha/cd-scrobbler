from cd_scrobbler.models import TocTrack
from cd_scrobbler.timeline import DiscTimeline

# Real TOC of the first tracks of the test disc (offsets include the 150-sector lead-in).
TL = DiscTimeline([
    TocTrack(2, 11923, 14826), TocTrack(1, 150, 11773), TocTrack(3, 26749, 17356),
])


def test_starts_and_lengths():
    assert TL.numbers == [1, 2, 3]
    assert TL.start_of(1) == 0
    assert round(TL.start_of(2), 2) == 156.97
    assert round(TL.start_of(3), 2) == 354.65
    assert round(TL.length_of(1), 2) == 156.97


def test_track_at():
    assert TL.track_at(0) == 1
    assert TL.track_at(-1) == 1
    assert TL.track_at(156.9) == 1
    assert TL.track_at(156.98) == 2  # track 2 starts at 156.9733s
    assert TL.track_at(354.66) == 3
    assert TL.track_at(TL.end_s - 0.01) == 3
    assert TL.track_at(TL.end_s) is None  # past last audio track


def test_neighbour():
    assert TL.neighbour(1, +1) == 2
    assert TL.neighbour(3, +1) is None
    assert TL.neighbour(1, -1) is None
    assert TL.neighbour(None, +1) is None


def test_empty():
    e = DiscTimeline([])
    assert e.track_at(0) is None and e.numbers == [] and 1 not in e
