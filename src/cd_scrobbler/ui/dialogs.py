"""Dialogs: release chooser, track editor, rename list, scrobble log."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from cd_scrobbler.models import MAX_FIELD_LEN, Album, Override, ReleaseCandidate, clean_text
from cd_scrobbler.store import FAILED, IGNORED, PENDING, SENT, SKIPPED, UNSENT, Store
from cd_scrobbler.ui import message, plain_label


def _item(text: str, editable: bool = False) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
    if editable:
        flags |= Qt.ItemFlag.ItemIsEditable
    it.setFlags(flags)
    return it


def fmt_duration(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True)
    return t


class ReleaseChooser(QDialog):
    def __init__(self, candidates: list[ReleaseCandidate], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Choose release")
        self.resize(820, 360)
        self.candidates = candidates
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label(
            "MusicBrainz lists several releases containing this disc. "
            "Pick the one you own; your choice is remembered."
        ))
        self.table = _table(["Title", "Artist", "Date", "Country", "Label", "Cat. no.", "Barcode", "Disc"])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for c in candidates:
            r = self.table.rowCount()
            self.table.insertRow(r)
            disc = f"{c.medium_position}/{c.medium_count} {c.format}".strip()
            for col, text in enumerate(
                [c.title, c.artist, c.date, c.country, c.label, c.catalog_number, c.barcode, disc]
            ):
                self.table.setItem(r, col, _item(text))
        self.table.selectRow(0)
        self.table.doubleClicked.connect(self.accept)
        layout.addWidget(self.table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def chosen(self) -> ReleaseCandidate | None:
        rows = self.table.selectionModel().selectedRows()
        return self.candidates[rows[0].row()] if rows else None


class TrackEditor(QDialog):
    """Edit album and track names before (or during) playback.

    Saves to the permanent rename list. Only tracks whose values differ from the
    looked-up metadata are stored; tracks edited back to the original are removed.
    """

    def __init__(self, store: Store, disc_id: str, base: Album, current: Album,
                 per_track_album: dict[int, tuple[str, str]], parent=None,
                 all_artists_to_album_artist: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Edit track info")
        self.resize(720, 520)
        self._store = store
        self._disc_id = disc_id
        self._base = base
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label(
            "Changes are saved to your rename list and used for display and scrobbling "
            "whenever this disc is inserted."
        ))
        form = QFormLayout()
        self.album_title = QLineEdit(current.title)
        self.album_artist = QLineEdit(current.artist)
        for w in (self.album_title, self.album_artist):
            w.setMaxLength(MAX_FIELD_LEN)
        form.addRow("Album:", self.album_title)
        form.addRow("Album artist:", self.album_artist)
        layout.addLayout(form)

        self.table = _table(["#", "Title", "Artist"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for t in current.tracks:
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, _item(str(t.number)))
            self.table.setItem(r, 1, _item(t.title, editable=True))
            self.table.setItem(r, 2, _item(t.artist, editable=True))
        layout.addWidget(self.table)

        row = QHBoxLayout()
        fill = QPushButton("Set all track artists to album artist")
        fill.clicked.connect(self._fill_artists)
        revert = QPushButton("Revert to looked-up data")
        revert.clicked.connect(self._revert)
        row.addWidget(fill)
        row.addWidget(revert)
        row.addStretch()
        layout.addLayout(row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if all_artists_to_album_artist:
            self._fill_artists()  # pre-applied; nothing is saved until Save

    def _fill_artists(self) -> None:
        for r in range(self.table.rowCount()):
            self.table.item(r, 2).setText(self.album_artist.text())

    def _revert(self) -> None:
        self.album_title.setText(self._base.title)
        self.album_artist.setText(self._base.artist)
        for r, t in enumerate(self._base.tracks):
            self.table.item(r, 1).setText(t.title)
            self.table.item(r, 2).setText(t.artist)

    def _save(self) -> None:
        album = clean_text(self.album_title.text())
        album_artist = clean_text(self.album_artist.text())
        to_save: list[Override] = []
        to_delete: list[tuple[str, int]] = []
        for r, base_track in enumerate(self._base.tracks):
            title = clean_text(self.table.item(r, 1).text())
            artist = clean_text(self.table.item(r, 2).text())
            if not title or not artist:
                message(self, "Missing data", f"Track {base_track.number} needs a title and an artist.")
                return
            same = (title, artist, album, album_artist) == (
                base_track.title, base_track.artist, self._base.title, self._base.artist
            )
            if same:
                to_delete.append((self._disc_id, base_track.number))
            else:
                to_save.append(Override(self._disc_id, base_track.number, title, artist, album, album_artist))
        self._store.delete_overrides(to_delete)
        self._store.save_overrides(to_save)
        self.accept()


class RenameListDialog(QDialog):
    def __init__(self, store: Store, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Rename list")
        self.resize(900, 480)
        self._store = store
        layout = QVBoxLayout(self)
        self.table = _table(["Disc ID", "#", "Title", "Artist", "Album", "Album artist"])
        layout.addWidget(self.table)
        row = QHBoxLayout()
        delete = QPushButton("Delete selected")
        delete.clicked.connect(self._delete)
        row.addWidget(delete)
        row.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        layout.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        self._rows = self._store.all_overrides()
        self.table.setRowCount(0)
        for o in self._rows:
            r = self.table.rowCount()
            self.table.insertRow(r)
            for col, text in enumerate(
                [o.disc_id, str(o.track_number), o.title, o.artist, o.album, o.album_artist]
            ):
                self.table.setItem(r, col, _item(text))

    def _delete(self) -> None:
        rows = {i.row() for i in self.table.selectionModel().selectedRows()}
        keys = [(self._rows[r].disc_id, self._rows[r].track_number) for r in rows]
        if keys:
            self._store.delete_overrides(keys)
            self._reload()


_SERVICE_NAMES = {"lastfm": "Last.fm", "listenbrainz": "ListenBrainz"}
_STATUS_TEXT = {
    PENDING: "Queued",
    SENT: "Sent",
    FAILED: "Failed",
    IGNORED: "Rejected by service",
    SKIPPED: "Not sent (scrobbling was off)",
}


class ScrobbleLogDialog(QDialog):
    """History of plays. Anything that didn't get through (failed, rejected,
    or played while Scrobble was off) has a Submit button."""

    def __init__(self, store: Store, on_submit, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Scrobble log")
        self.resize(1040, 540)
        self._store = store
        self._on_submit = on_submit  # (ids | None) -> number queued
        layout = QVBoxLayout(self)
        self.summary = plain_label()
        layout.addWidget(self.summary)
        self.table = _table(["", "Played at", "Service", "Status", "Artist", "Title", "Album", "Note"])
        layout.addWidget(self.table)
        row = QHBoxLayout()
        self.submit_all = QPushButton()
        self.submit_all.clicked.connect(lambda: self._submit(None))
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self._reload)
        row.addWidget(self.submit_all)
        row.addWidget(refresh)
        row.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        layout.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        counts = self._store.counts()
        parts = []
        for service, c in sorted(counts.items()):
            parts.append(f"{_SERVICE_NAMES.get(service, service)}: " + ", ".join(
                f"{n} {_STATUS_TEXT.get(st, st).lower()}" for st, n in sorted(c.items())))
        self.summary.setText("; ".join(parts) or "No plays logged yet.")
        unsent = sum(c.get(st, 0) for c in counts.values() for st in UNSENT)
        self.submit_all.setText(f"Submit all unsent ({unsent})")
        self.submit_all.setEnabled(unsent > 0)

        self.table.setRowCount(0)
        for q in self._store.history():
            r = self.table.rowCount()
            self.table.insertRow(r)
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(q.listened_at))
            for col, text in enumerate([
                "", when, _SERVICE_NAMES.get(q.service, q.service), _STATUS_TEXT.get(q.status, q.status),
                q.track.artist, q.track.title, q.track.album, q.last_error,
            ]):
                self.table.setItem(r, col, _item(text))
            if q.status in UNSENT:
                btn = QPushButton("Submit")
                btn.setToolTip(f"Send this play to {_SERVICE_NAMES.get(q.service, q.service)} "
                               "with its original play time")
                btn.clicked.connect(lambda _=False, i=q.id: self._submit([i]))
                self.table.setCellWidget(r, 0, btn)

    def _submit(self, ids: list[int] | None) -> None:
        n = self._on_submit(ids)
        self._reload()
        if ids is None:
            message(self, "Submit", f"{n} play(s) queued for sending.")
