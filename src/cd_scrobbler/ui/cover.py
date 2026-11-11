"""Album cover widgets: a clickable thumbnail and an enlarged viewer."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QSizePolicy, QVBoxLayout

from cd_scrobbler.ui import plain_label


class CoverLabel(QLabel):
    """Thumbnail that emits `clicked` when it's showing real artwork."""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._clickable = False

    def set_clickable(self, clickable: bool) -> None:
        self._clickable = clickable
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)
        self.setToolTip("Click to enlarge" if clickable else "")

    def mouseReleaseEvent(self, event) -> None:
        if (self._clickable and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class CoverViewer(QDialog):
    """Resizable window showing the cover as large as fits."""

    def __init__(self, title: str, pixmap: QPixmap, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)  # window titles are always plain text
        self._source = pixmap
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self._image = QLabel()
        self._image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._image.setMinimumSize(200, 200)
        layout.addWidget(self._image, 1)
        self._status = plain_label("Loading full-size image…")
        self._status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._status)

        screen = self.screen().availableGeometry() if self.screen() else None
        side = 700 if screen is None else max(300, min(700, int(min(screen.width(), screen.height()) * 0.8)))
        self.resize(QSize(side, side + 30))
        self._rescale()

    def set_full_size(self, pixmap: QPixmap | None) -> None:
        if pixmap is not None and not pixmap.isNull():
            self._source = pixmap
            self._status.setText(f"{pixmap.width()} × {pixmap.height()}")
        else:
            self._status.setText("Full-size image unavailable; showing thumbnail")
        self._rescale()

    def _rescale(self) -> None:
        if self._source.isNull():
            return
        self._image.setPixmap(self._source.scaled(
            self._image.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._rescale()
