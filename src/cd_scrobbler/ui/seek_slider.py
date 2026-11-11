"""Track position bar: click anywhere to jump there, or drag the handle."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QProxyStyle, QSlider, QStyle


class _ClickToPositionStyle(QProxyStyle):
    """Left-click on the groove moves the handle straight to the click point
    (instead of stepping a page towards it) and starts a drag from there."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_Slider_AbsoluteSetButtons:
            return Qt.MouseButton.LeftButton.value
        return super().styleHint(hint, option, widget, returnData)


class SeekSlider(QSlider):
    """Emits `seek_requested(seconds)` once per user action: on releasing a
    click/drag, or per arrow-key / scroll-wheel step. Playback updates via
    `set_position()` never trigger a seek and are ignored while dragging."""

    seek_requested = Signal(int)
    preview = Signal(int)  # handle position while dragging, for the time label

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        # No-argument QProxyStyle follows the app style without taking ownership of it.
        self._style = _ClickToPositionStyle()
        self.setStyle(self._style)
        # Without tracking, value() only changes when the user lets go, so
        # valueChanged fires exactly once per click or drag.
        self.setTracking(False)
        self.setSingleStep(5)
        self.setPageStep(15)
        self._mouse_active = False
        self.valueChanged.connect(self._on_value_changed)
        self.sliderMoved.connect(self.preview)

    def _on_value_changed(self, value: int) -> None:
        # Keyboard and scroll-wheel steps. Mouse actions are handled on release.
        if not self._mouse_active:
            self.seek_requested.emit(value)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._mouse_active = True
        super().mousePressEvent(event)
        if self._mouse_active:
            self.preview.emit(self.sliderPosition())

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if self._mouse_active and event.button() == Qt.MouseButton.LeftButton:
            self._mouse_active = False
            self.seek_requested.emit(self.value())  # exactly one seek per click/drag

    def set_position(self, seconds: int) -> None:
        if self.isSliderDown():
            return
        with QSignalBlocker(self):
            self.setValue(seconds)

    def set_length(self, seconds: int) -> None:
        with QSignalBlocker(self):
            self.setRange(0, max(0, seconds))
