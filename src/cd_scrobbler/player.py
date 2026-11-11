"""Gapless audio CD playback through GStreamer.

The CD source runs in *continuous* mode: the whole disc is one stream, read by
a single source element that never closes the drive between tracks. (Opening a
new source per track, as playbin's cdda:// URIs do, re-opens and re-seeks the
drive at every track change and causes an audible ~170 ms dropout.)

Track changes are detected from the playback position using the disc's TOC,
so they line up with what is actually heard rather than with what the reader
has buffered ahead.
"""

from __future__ import annotations

import logging

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402
from PySide6.QtCore import QObject, QTimer, Signal  # noqa: E402

from cd_scrobbler.models import TocTrack  # noqa: E402
from cd_scrobbler.timeline import DiscTimeline  # noqa: E402

log = logging.getLogger(__name__)

STOPPED, PLAYING, PAUSED = "stopped", "playing", "paused"
_CONTINUOUS = 1  # GstAudioCdSrcMode
_SOURCES = ("cdparanoiasrc", "cdiocddasrc")


def _make(factory: str) -> Gst.Element:
    el = Gst.ElementFactory.make(factory, None)
    if el is None:
        raise RuntimeError(f"GStreamer element '{factory}' is unavailable")
    return el


class Player(QObject):
    track_started = Signal(int)  # a new play of this track number began
    state_changed = Signal(str)
    error = Signal(str)
    finished = Signal()  # end of the last track

    def __init__(self, parent=None):
        super().__init__(parent)
        Gst.init(None)
        self._pipeline = Gst.Pipeline.new("cd-player")
        self._src = None
        for name in _SOURCES:
            self._src = Gst.ElementFactory.make(name, "cdsrc")
            if self._src is not None:
                break
        if self._src is None:
            raise RuntimeError("No GStreamer CD audio source (install gst-plugins-base / cdparanoia)")
        self._src.set_property("mode", _CONTINUOUS)
        chain = [self._src, _make("audioconvert"), _make("audioresample"), _make("autoaudiosink")]
        for el in chain:
            self._pipeline.add(el)
        for a, b in zip(chain, chain[1:]):
            if not a.link(b):
                raise RuntimeError("Could not build the audio pipeline")

        self._timeline = DiscTimeline([])
        self._device = "/dev/cdrom"
        self.state = STOPPED
        self.current_track: int | None = None
        self._running = False  # pipeline is out of NULL
        self._pending_seek: float | None = None  # seek to do once prerolled
        self._awaiting_seek = False  # a flushing seek hasn't completed yet
        self._seek_hold = 0.0  # track position to report until that seek completes
        self._announce: int | None = None  # track_started to emit once audio is ready

        self._bus = self._pipeline.get_bus()
        # Poll from the Qt loop (no GLib main loop needed). Also drives
        # position-based track-change detection.
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    # --- configuration ----------------------------------------------------

    def load(self, device: str, tracks: list[TocTrack] | tuple[TocTrack, ...]) -> None:
        self.stop()
        self._device = device
        self._timeline = DiscTimeline(tracks)

    def unload(self) -> None:
        self.stop()
        self._timeline = DiscTimeline([])

    # --- transport --------------------------------------------------------

    def play_track(self, number: int) -> None:
        if number not in self._timeline:
            return
        target = self._timeline.start_of(number)
        self.current_track = number
        self._announce = number
        if not self._running:
            self._src.set_property("device", self._device)
            self._pending_seek = target
            self._running = True
            if self._pipeline.set_state(Gst.State.PAUSED) == Gst.StateChangeReturn.FAILURE:
                self.stop()
                self.error.emit("Could not start playback. Is the disc readable?")
                return
        else:
            self._seek_disc(target, hold=0.0)
            self._pipeline.set_state(Gst.State.PLAYING)
        self._set_state(PLAYING)

    def toggle_pause(self) -> None:
        if self.state == PLAYING:
            self._pipeline.set_state(Gst.State.PAUSED)
            self._set_state(PAUSED)
        elif self.state == PAUSED:
            self._pipeline.set_state(Gst.State.PLAYING)
            self._set_state(PLAYING)
        elif self._timeline.numbers:
            self.play_track(self.current_track or self._timeline.numbers[0])

    def stop(self) -> None:
        self._pipeline.set_state(Gst.State.NULL)
        self._running = False
        self._pending_seek = None
        self._awaiting_seek = False
        self._announce = None
        self.current_track = None
        self._set_state(STOPPED)

    def next(self) -> None:
        n = self._timeline.neighbour(self.current_track, +1)
        if n is not None:
            self.play_track(n)

    def previous(self) -> None:
        if self.current_track is None:
            return
        if self.position_s() > 3:
            self.play_track(self.current_track)  # restart, like most players
            return
        n = self._timeline.neighbour(self.current_track, -1)
        self.play_track(n if n is not None else self.current_track)

    def seek(self, seconds: float) -> None:
        """Seek within the current track."""
        if self.state == STOPPED or self.current_track is None or self._pending_seek is not None:
            return
        length = self._timeline.length_of(self.current_track)
        seconds = min(max(0.0, seconds), max(0.0, length - 0.5))
        self._seek_disc(self._timeline.start_of(self.current_track) + seconds, hold=seconds)

    def position_s(self) -> float:
        """Position within the current track, in seconds."""
        if self.current_track is None or self._pending_seek is not None:
            return 0.0
        if self._awaiting_seek:
            # Until the seek lands, GStreamer still reports the old position;
            # report the destination so the UI doesn't bounce back.
            return self._seek_hold
        return max(0.0, self._disc_position() - self._timeline.start_of(self.current_track))

    def shutdown(self) -> None:
        self._timer.stop()
        self._pipeline.set_state(Gst.State.NULL)

    # --- internals --------------------------------------------------------

    def _disc_position(self) -> float:
        ok, pos = self._pipeline.query_position(Gst.Format.TIME)
        return pos / Gst.SECOND if ok and pos >= 0 else 0.0

    def _seek_disc(self, seconds: float, hold: float = 0.0) -> None:
        ok = self._pipeline.seek_simple(
            Gst.Format.TIME,
            Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
            int(seconds * Gst.SECOND),
        )
        self._awaiting_seek = bool(ok)
        self._seek_hold = hold
        if not ok:
            log.warning("Seek to %.1fs failed", seconds)

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.state_changed.emit(state)

    def _poll(self) -> None:
        while (msg := self._bus.pop()) is not None:
            t = msg.type
            if t == Gst.MessageType.ASYNC_DONE:
                if self._pending_seek is not None:
                    # First preroll after starting: jump to the requested track.
                    target, self._pending_seek = self._pending_seek, None
                    self._seek_disc(target)
                    if self.state == PLAYING:
                        self._pipeline.set_state(Gst.State.PLAYING)
                else:
                    self._awaiting_seek = False
            elif t == Gst.MessageType.EOS:
                self.stop()
                self.finished.emit()
                return
            elif t == Gst.MessageType.ERROR:
                err, _debug = msg.parse_error()
                text = err.message if err else "unknown"
                log.warning("GStreamer error: %s", text)
                self.stop()
                self.error.emit(f"Playback error: {text}")
                return

        if self.state == STOPPED or self._pending_seek is not None or self._awaiting_seek:
            return
        if self._announce is not None:
            n, self._announce = self._announce, None
            self.track_started.emit(n)
            return
        if self.state != PLAYING:
            return
        detected = self._timeline.track_at(self._disc_position())
        if detected is None:
            # Past the last audio track (e.g. into a data track on an enhanced CD).
            self.stop()
            self.finished.emit()
        elif detected != self.current_track:
            self.current_track = detected
            self.track_started.emit(detected)
