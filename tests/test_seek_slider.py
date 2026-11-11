import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from cd_scrobbler.ui.seek_slider import SeekSlider


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def slider(app):
    s = SeekSlider()
    s.resize(400, 24)
    s.set_length(200)
    s.show()
    app.processEvents()
    s.requests = []
    s.seek_requested.connect(s.requests.append)
    return s


def mouse(app, w, kind, x):
    p = QPointF(x, w.height() / 2)
    btn = Qt.MouseButton.LeftButton
    buttons = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else btn
    app.sendEvent(w, QMouseEvent(kind, p, p, btn, buttons, Qt.KeyboardModifier.NoModifier))


def test_click_jumps_to_point_and_seeks_once(app, slider):
    slider.set_position(10)
    mouse(app, slider, QEvent.Type.MouseButtonPress, 300)  # ~75% across
    mouse(app, slider, QEvent.Type.MouseButtonRelease, 300)
    assert len(slider.requests) == 1
    assert 140 <= slider.requests[0] <= 160
    assert slider.value() == slider.requests[0]


def test_drag_seeks_once_on_release(app, slider):
    mouse(app, slider, QEvent.Type.MouseButtonPress, 100)
    for x in (150, 200, 250):
        mouse(app, slider, QEvent.Type.MouseMove, x)
    assert slider.requests == []  # nothing while dragging
    mouse(app, slider, QEvent.Type.MouseButtonRelease, 250)
    assert len(slider.requests) == 1 and 115 <= slider.requests[0] <= 135


def test_playback_updates_never_seek_and_dont_fight_drag(app, slider):
    slider.set_position(42)
    assert slider.value() == 42 and slider.requests == []
    mouse(app, slider, QEvent.Type.MouseButtonPress, 300)
    held = slider.sliderPosition()
    slider.set_position(5)  # playback tick during drag: ignored
    assert slider.sliderPosition() == held
    mouse(app, slider, QEvent.Type.MouseButtonRelease, 300)
    assert len(slider.requests) == 1


def test_wheel_seeks(app, slider):
    slider.set_position(100)
    p = QPointF(200, 12)
    app.sendEvent(slider, QWheelEvent(p, p, QPoint(0, 0), QPoint(0, 120),
                                      Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                      Qt.ScrollPhase.NoScrollPhase, False))
    assert len(slider.requests) == 1 and slider.requests[0] != 100
