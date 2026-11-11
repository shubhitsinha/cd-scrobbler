"""Main application window."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QFont, QIcon, QKeySequence, QPixmap
from PySide6.QtNetwork import QNetworkInformation
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QMainWindow,
    QStyle,
    QTableWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cd_scrobbler import APP_NAME, config, credentials as cred, disc, metadata, musicbrainz, net
from cd_scrobbler.disc import CdText
from cd_scrobbler.models import Album, DiscToc, PlayedTrack, ReleaseCandidate
from cd_scrobbler.player import PAUSED, PLAYING, STOPPED, Player
from cd_scrobbler.rules import PlayTracker
from cd_scrobbler.scrobbler import (
    AUTH_FAILED, DISABLED, LASTFM, LISTENBRAINZ, NOT_CONNECTED, OFFLINE, OK, ScrobbleManager,
)
from cd_scrobbler.services.lastfm import LastFm
from cd_scrobbler.services.listenbrainz import ListenBrainz
from cd_scrobbler.store import PENDING, Store
from cd_scrobbler.ui import plain_label
from cd_scrobbler.ui.cover import CoverLabel, CoverViewer
from cd_scrobbler.ui.dialogs import (
    RenameListDialog, ReleaseChooser, ScrobbleLogDialog, TrackEditor, _item, fmt_duration,
)
from cd_scrobbler.ui.seek_slider import SeekSlider
from cd_scrobbler.ui.settings_dialog import SettingsDialog
from cd_scrobbler.ui.tasks import TaskRunner

log = logging.getLogger(__name__)

MB_RETRY_MS = 60_000
SERVICE_NAMES = {LASTFM: "Last.fm", LISTENBRAINZ: "ListenBrainz"}


@dataclass
class LoadedDisc:
    toc: DiscToc
    cdtext: CdText
    candidates: list[ReleaseCandidate] | None  # None = MusicBrainz unreachable


class _Bridge(QObject):
    """Carries callbacks from the scrobble worker thread into the GUI thread."""

    status = Signal(str, str, str)
    queue_changed = Signal()


def build_clients(settings: config.Settings, http) -> dict[str, object | None]:
    clients: dict[str, object | None] = {LASTFM: None, LISTENBRAINZ: None}
    try:
        if settings.lastfm_enabled:
            key = cred.get_secret(cred.LASTFM_API_KEY)
            secret = cred.get_secret(cred.LASTFM_API_SECRET)
            sk = cred.get_secret(cred.LASTFM_SESSION_KEY)
            if key and secret and sk:
                clients[LASTFM] = LastFm(http, key, secret, sk)
        if settings.listenbrainz_enabled:
            token = cred.get_secret(cred.LISTENBRAINZ_TOKEN)
            if token:
                clients[LISTENBRAINZ] = ListenBrainz(http, token)
    except cred.InsecureKeyringError as exc:
        log.warning("%s", exc)
    except Exception as exc:  # malformed stored credential
        log.warning("Could not create scrobble client: %s", exc)
    return clients


class MainWindow(QMainWindow):
    def __init__(self, store: Store):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon.fromTheme("media-optical-audio"))
        self.resize(860, 640)

        self.store = store
        self.settings = config.load()
        self.tasks = TaskRunner(self)
        self.http = net.new_session()

        # Disc state
        self.loaded: LoadedDisc | None = None
        self.loading = False
        self.base_album: Album | None = None  # before user renames
        self.album: Album | None = None  # with user renames
        self.per_track_album: dict[int, tuple[str, str]] = {}
        self.current: PlayedTrack | None = None
        self._cover_thumb: QPixmap | None = None
        self._autoplay_this_load = False
        self._cover_full: QPixmap | None = None
        self._last_drive_status = -1
        self._drive_was_empty = False  # seen empty since startup / last load
        self._suppress_autoload = False

        # Scrobbling
        self.bridge = _Bridge()
        self.bridge.status.connect(self._on_service_status)
        self.bridge.queue_changed.connect(self._update_service_warning)
        self.manager = ScrobbleManager(store, self.bridge.status.emit, self.bridge.queue_changed.emit)
        self.tracker = PlayTracker(self.manager.scrobble)
        self._service_state: dict[str, tuple[str, str]] = {}

        # Playback
        self.player = Player(self)
        self.player.track_started.connect(self._on_track_started)
        self.player.state_changed.connect(self._on_player_state)
        self.player.error.connect(lambda m: self.statusBar().showMessage(m, 8000))

        self._build_ui()
        self._build_menus()

        self._tick = QTimer(self)
        self._tick.setInterval(500)
        self._tick.timeout.connect(self._on_tick)
        self._tick.start()

        self._drive_timer = QTimer(self)
        self._drive_timer.setInterval(2000)
        self._drive_timer.timeout.connect(self._poll_drive)
        self._drive_timer.start()

        self._mb_retry = QTimer(self)
        self._mb_retry.setInterval(MB_RETRY_MS)
        self._mb_retry.timeout.connect(self._retry_musicbrainz)

        self._setup_network_watch()
        self._apply_settings()
        self.manager.start()
        self._update_service_warning()
        self._show_no_disc()
        QTimer.singleShot(0, self._poll_drive)

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)

        header = QHBoxLayout()
        self.cover = CoverLabel()
        self.cover.clicked.connect(self._show_cover_viewer)
        self.cover.setFixedSize(160, 160)
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover.setStyleSheet("QLabel { border: 1px solid palette(mid); }")
        header.addWidget(self.cover)
        info = QVBoxLayout()
        self.album_label = plain_label()
        f = QFont(self.album_label.font())
        f.setPointSizeF(f.pointSizeF() * 1.6)
        f.setBold(True)
        self.album_label.setFont(f)
        self.album_label.setWordWrap(True)
        self.artist_label = plain_label()
        f2 = QFont(self.artist_label.font())
        f2.setPointSizeF(f2.pointSizeF() * 1.2)
        self.artist_label.setFont(f2)
        self.source_label = plain_label()
        self.source_label.setStyleSheet("color: palette(placeholder-text);")
        info.addStretch()
        info.addWidget(self.album_label)
        info.addWidget(self.artist_label)
        info.addWidget(self.source_label)
        info.addStretch()
        header.addLayout(info, 1)
        root.addLayout(header)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "Title", "Artist", "Length"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(self._on_row_activated)
        root.addWidget(self.table, 1)

        self.now_label = plain_label()
        f3 = QFont(self.now_label.font())
        f3.setBold(True)
        self.now_label.setFont(f3)
        root.addWidget(self.now_label)

        pos_row = QHBoxLayout()
        self.elapsed = plain_label("0:00")
        self.slider = SeekSlider()
        self.slider.setEnabled(False)
        self.slider.seek_requested.connect(self._seek_to)
        self.slider.preview.connect(lambda s: self.elapsed.setText(fmt_duration(s)))
        self.total = plain_label("0:00")
        pos_row.addWidget(self.elapsed)
        pos_row.addWidget(self.slider, 1)
        pos_row.addWidget(self.total)
        root.addLayout(pos_row)

        controls = QHBoxLayout()
        style = self.style()

        def button(icon_name: str, fallback: QStyle.StandardPixmap, tip: str, slot) -> QToolButton:
            b = QToolButton()
            b.setIcon(QIcon.fromTheme(icon_name, style.standardIcon(fallback)))
            b.setToolTip(tip)
            b.setIconSize(b.iconSize() * 1.5)
            b.clicked.connect(slot)
            controls.addWidget(b)
            return b

        self.btn_prev = button("media-skip-backward", QStyle.StandardPixmap.SP_MediaSkipBackward, "Previous", self.player.previous)
        self.btn_play = button("media-playback-start", QStyle.StandardPixmap.SP_MediaPlay, "Play / Pause", self._play_pause)
        self.btn_stop = button("media-playback-stop", QStyle.StandardPixmap.SP_MediaStop, "Stop", self.player.stop)
        self.btn_next = button("media-skip-forward", QStyle.StandardPixmap.SP_MediaSkipForward, "Next", self.player.next)
        controls.addSpacing(16)
        self.btn_eject = button("media-eject", QStyle.StandardPixmap.SP_DriveCDIcon, "Eject", self._eject)
        controls.addSpacing(16)
        self.scrobble_label = plain_label()
        controls.addWidget(self.scrobble_label, 1)
        root.addLayout(controls)

        self.setCentralWidget(central)

        self.scrobble_box = QCheckBox("Scrobble")
        self.scrobble_box.setToolTip("Send what you play to Last.fm and ListenBrainz")
        self.scrobble_box.toggled.connect(self._on_scrobble_toggled)
        # Shown only when a service needs attention; hover for details.
        self.service_warning = plain_label()
        self.service_warning.setVisible(False)
        self.autoplay_box = QCheckBox("Auto-play")
        self.autoplay_box.setToolTip("Start playing when a disc is inserted while the app is open")
        self.autoplay_box.toggled.connect(self._on_autoplay_toggled)
        sb = self.statusBar()
        sb.addPermanentWidget(self.scrobble_box)
        sb.addPermanentWidget(self.service_warning)
        sb.addPermanentWidget(self.autoplay_box)

    def _build_menus(self) -> None:
        mb = self.menuBar()
        m_disc = mb.addMenu("&Disc")
        self.act_edit = QAction("&Edit track info…", self, shortcut=QKeySequence("Ctrl+E"))
        self.act_edit.triggered.connect(lambda: self._edit_tracks())
        self.act_album_artist = QAction("Set all track artists to &album artist…", self)
        self.act_album_artist.triggered.connect(lambda: self._edit_tracks(all_artists_to_album_artist=True))
        self.act_release = QAction("Choose &release…", self)
        self.act_release.triggered.connect(self._choose_release)
        self.act_refresh = QAction("&Reload disc", self, shortcut=QKeySequence("F5"))
        self.act_refresh.triggered.connect(self._reload_disc)
        act_eject = QAction("E&ject", self, shortcut=QKeySequence("Ctrl+J"))
        act_eject.triggered.connect(self._eject)
        act_quit = QAction("&Quit", self, shortcut=QKeySequence.StandardKey.Quit)
        act_quit.triggered.connect(self.close)
        for a in (self.act_edit, self.act_album_artist, self.act_release, self.act_refresh, act_eject):
            m_disc.addAction(a)
        m_disc.addSeparator()
        m_disc.addAction(act_quit)

        m_play = mb.addMenu("&Playback")
        act_pp = QAction("Play / &Pause", self, shortcut=QKeySequence(Qt.Key.Key_Space))
        act_pp.triggered.connect(self._play_pause)
        act_next = QAction("&Next", self, shortcut=QKeySequence("Ctrl+Right"))
        act_next.triggered.connect(self.player.next)
        act_prev = QAction("P&revious", self, shortcut=QKeySequence("Ctrl+Left"))
        act_prev.triggered.connect(self.player.previous)
        act_stop = QAction("&Stop", self)
        act_stop.triggered.connect(self.player.stop)
        for a in (act_pp, act_prev, act_next, act_stop):
            m_play.addAction(a)

        m_tools = mb.addMenu("&Tools")
        act_renames = QAction("&Rename list…", self)
        act_renames.triggered.connect(self._rename_list)
        act_log = QAction("Scrobble &log…", self)
        act_log.triggered.connect(self._scrobble_log)
        act_flush = QAction("Send queued scrobbles &now", self)
        act_flush.triggered.connect(self.manager.wake)
        act_settings = QAction("&Settings…", self, shortcut=QKeySequence.StandardKey.Preferences)
        act_settings.triggered.connect(self._open_settings)
        for a in (act_renames, act_log, act_flush):
            m_tools.addAction(a)
        m_tools.addSeparator()
        m_tools.addAction(act_settings)
        self._update_disc_actions()

    def _update_disc_actions(self) -> None:
        has = self.album is not None
        self.act_edit.setEnabled(has)
        self.act_album_artist.setEnabled(has)
        self.act_release.setEnabled(bool(self.loaded and self.loaded.candidates and len(self.loaded.candidates) > 1))
        for b in (self.btn_play, self.btn_prev, self.btn_next, self.btn_stop):
            b.setEnabled(has)

    # ------------------------------------------------------- network / settings

    def _setup_network_watch(self) -> None:
        if QNetworkInformation.loadBackendByFeatures(QNetworkInformation.Feature.Reachability):
            ni = QNetworkInformation.instance()
            ni.reachabilityChanged.connect(self._on_reachability)

    def _on_reachability(self, reachability) -> None:
        if reachability == QNetworkInformation.Reachability.Online:
            self.manager.wake()
            if self.loaded and self.loaded.candidates is None:
                self._retry_musicbrainz()

    def _apply_settings(self) -> None:
        self.manager.set_active(self.settings.scrobbling)
        for box, value in ((self.scrobble_box, self.settings.scrobbling),
                           (self.autoplay_box, self.settings.autoplay)):
            with QSignalBlocker(box):
                box.setChecked(value)
        clients = build_clients(self.settings, self.http)
        self.manager.configure(LASTFM, self.settings.lastfm_enabled, clients[LASTFM])
        self.manager.configure(LISTENBRAINZ, self.settings.listenbrainz_enabled, clients[LISTENBRAINZ])

    def device(self) -> str:
        return self.settings.device or disc.default_device()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(config.Settings(**vars(self.settings)), self.tasks, self)
        if dlg.exec():
            old_device = self.device()
            self.settings = dlg.settings
            self._apply_settings()
            if self.device() != old_device:
                self._unload_disc()
                self._last_drive_status = -1
                self._drive_was_empty = False
        else:
            # Connect/Disconnect inside the dialog take effect immediately
            # (the session key is already in the keyring), even on Cancel.
            if dlg.settings.lastfm_username != self.settings.lastfm_username:
                self.settings.lastfm_username = dlg.settings.lastfm_username
                config.save(self.settings)
            self._apply_settings()

    def _on_scrobble_toggled(self, on: bool) -> None:
        self.settings.scrobbling = on
        config.save(self.settings)
        self.manager.set_active(on)
        if on and self.current is not None and self.player.state == PLAYING:
            self.manager.now_playing(self.current)
        self._update_service_warning()

    def _on_autoplay_toggled(self, on: bool) -> None:
        self.settings.autoplay = on
        config.save(self.settings)

    def _on_service_status(self, service: str, state: str, msg: str) -> None:
        self._service_state[service] = (state, msg)
        if state == AUTH_FAILED:
            name = SERVICE_NAMES[service]
            self.statusBar().showMessage(f"{name}: {msg}. Reconnect in Settings.", 10000)
        self._update_service_warning()

    def _update_service_warning(self) -> None:
        """Short warning next to "Scrobble" only when a service needs attention."""
        counts = self.store.counts()
        problems, details = [], []
        for service in (LASTFM, LISTENBRAINZ):
            state, msg = self._service_state.get(service, (DISABLED, ""))
            name = SERVICE_NAMES[service]
            queued = counts.get(service, {}).get(PENDING, 0)
            short = {OFFLINE: "offline", AUTH_FAILED: "login needed",
                     NOT_CONNECTED: "not connected"}.get(state)
            if short:
                problems.append(f"{name} {short}" + (f" · {queued} queued" if queued else ""))
            details.append(f"{name}: " + {
                OK: "connected", OFFLINE: "offline, will retry automatically",
                AUTH_FAILED: "login needed (Tools → Settings)",
                NOT_CONNECTED: "not connected yet (Tools → Settings)",
            }.get(state, "not used") + (f", {queued} queued" if queued else "")
              + (f"\n    {msg}" if msg and state != OK else ""))
        self.service_warning.setText("⚠ " + "; ".join(problems) if problems else "")
        self.service_warning.setToolTip("\n".join(details))
        self.service_warning.setVisible(bool(problems))
        self.scrobble_box.setToolTip(
            ("Send what you play to Last.fm and ListenBrainz" if self.settings.scrobbling
             else "Scrobbling is paused: plays are not sent or queued")
            + "\n\n" + "\n".join(details)
        )

    # ---------------------------------------------------------------- disc

    def _poll_drive(self) -> None:
        status = disc.drive_status(self.device())
        if status == self._last_drive_status:
            return
        self._last_drive_status = status
        if status == disc.CDS_DISC_OK:
            if self.loaded is None and not self.loading and not self._suppress_autoload:
                # Auto-play only for a disc inserted while the app is open:
                # the drive must have been seen empty first. A disc already
                # in the drive at startup (or after changing drives) just loads.
                inserted, self._drive_was_empty = self._drive_was_empty, False
                self._load_disc(autoplay=inserted)
        elif status in (disc.CDS_NO_DISC, disc.CDS_TRAY_OPEN):
            self._drive_was_empty = True
            self._suppress_autoload = False
            if self.loaded is not None:
                self._unload_disc()
            self._show_no_disc("Tray open" if status == disc.CDS_TRAY_OPEN else "No disc")

    def _reload_disc(self) -> None:
        self._unload_disc()
        self._suppress_autoload = False
        self._load_disc(autoplay=False)

    def _load_disc(self, autoplay: bool = True) -> None:
        """autoplay: allow the auto-play setting to start playback (disc
        inserted, or already in the drive at startup), but not for a manual
        reload."""
        device = self.device()
        self._autoplay_this_load = autoplay
        self.loading = True
        self.album_label.setText("Reading disc…")
        self.artist_label.setText("")
        self.source_label.setText("")

        def work() -> LoadedDisc:
            toc = disc.read_toc(device)
            cdtext = disc.read_cdtext(device)
            try:
                candidates = musicbrainz.lookup_disc(self.http, toc)
            except net.NetworkError:
                candidates = None
            return LoadedDisc(toc, cdtext, candidates)

        self.tasks.run(work, self._on_disc_loaded, self._on_disc_error)

    def _on_disc_error(self, exc: BaseException) -> None:
        self.loading = False
        self._suppress_autoload = True  # don't hammer an unreadable disc
        log.info("Disc read failed: %s", exc)
        if "audio" in str(exc).lower():  # e.g. a DVD/Blu-ray or data disc
            self._show_no_disc("Not an audio CD")
        else:
            self._show_no_disc(f"Can't read disc: {exc}")

    def _on_disc_loaded(self, loaded: LoadedDisc) -> None:
        self.loading = False
        self.loaded = loaded
        self.player.load(self.device(), loaded.toc.tracks)
        self._select_metadata(ask=True)  # may show the edition chooser first
        if loaded.candidates is None:
            self._mb_retry.start()
        if (self._autoplay_this_load and self.settings.autoplay and self.loaded is loaded
                and self.album and self.album.tracks and self.player.state == STOPPED):
            self.player.play_track(self.album.tracks[0].number)  # plays through to the end

    def _retry_musicbrainz(self) -> None:
        loaded = self.loaded
        if loaded is None or loaded.candidates is not None:
            self._mb_retry.stop()
            return

        def work():
            return musicbrainz.lookup_disc(self.http, loaded.toc)

        def done(candidates):
            if self.loaded is not loaded:
                return  # disc changed meanwhile
            self._mb_retry.stop()
            loaded.candidates = candidates
            self._select_metadata(ask=True)

        self.tasks.run(work, done, lambda exc: None)

    def _select_metadata(self, ask: bool) -> None:
        loaded = self.loaded
        assert loaded is not None
        cdtext_album = metadata.from_cdtext(loaded.toc, loaded.cdtext)
        album = cdtext_album
        cands = loaded.candidates or []
        chosen: ReleaseCandidate | None = None
        if len(cands) == 1:
            chosen = cands[0]
        elif len(cands) > 1:
            remembered = self.store.get_release_choice(loaded.toc.disc_id)
            chosen = next((c for c in cands if c.release_mbid == remembered), None)
            if chosen is None and ask and self.settings.ask_release:
                chosen = self._ask_release(cands)
            if chosen is None:
                chosen = cands[0]
        if chosen is not None:
            album = metadata.fill_gaps(chosen.album, cdtext_album)
        self.base_album = album
        self._apply_overrides()
        self._update_disc_actions()
        self._cover_full = None
        if album.release_mbid:
            mbid, group = album.release_mbid, album.release_group_mbid
            self.tasks.run(lambda: musicbrainz.fetch_cover(self.http, mbid, group),
                           lambda data: self._set_cover(mbid, data), lambda e: None)
        else:
            self._set_cover("", None)

    def _ask_release(self, cands: list[ReleaseCandidate]) -> ReleaseCandidate | None:
        dlg = ReleaseChooser(cands, self)
        if dlg.exec():
            chosen = dlg.chosen()
            if chosen is not None and self.loaded is not None:
                self.store.set_release_choice(self.loaded.toc.disc_id, chosen.release_mbid)
            return chosen
        return None

    def _choose_release(self) -> None:
        if self.loaded and self.loaded.candidates and len(self.loaded.candidates) > 1:
            chosen = self._ask_release(self.loaded.candidates)
            if chosen is not None:
                self._select_metadata(ask=False)

    def _apply_overrides(self) -> None:
        if self.loaded is None or self.base_album is None:
            return
        overrides = self.store.get_overrides(self.loaded.toc.disc_id)
        self.album, self.per_track_album = metadata.apply_overrides(self.base_album, overrides)
        self._render_album()

    def _set_cover(self, mbid: str, data) -> None:
        if self.album is None or (mbid and self.album.release_mbid != mbid):
            return
        pix = QPixmap()
        if isinstance(data, bytes) and pix.loadFromData(data):
            self._cover_thumb = pix
            self.cover.setPixmap(pix.scaled(self.cover.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
            self.cover.set_clickable(True)
        else:
            self._clear_cover("media-optical-audio")

    def _clear_cover(self, icon: str) -> None:
        self._cover_thumb = self._cover_full = None
        self.cover.set_clickable(False)
        self.cover.setPixmap(QIcon.fromTheme(icon).pixmap(96, 96))

    def _show_cover_viewer(self) -> None:
        album = self.album
        if album is None or self._cover_thumb is None:
            return
        viewer = CoverViewer(f"{album.title} — {album.artist}", self._cover_full or self._cover_thumb, self)
        viewer.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        viewer.show()
        if self._cover_full is not None:
            viewer.set_full_size(self._cover_full)
            return
        mbid, group = album.release_mbid, album.release_group_mbid

        def done(data) -> None:
            pix = QPixmap()
            ok = isinstance(data, bytes) and pix.loadFromData(data)
            if ok and self.album is not None and self.album.release_mbid == mbid:
                self._cover_full = pix
            try:
                viewer.set_full_size(pix if ok else None)
            except RuntimeError:
                pass  # viewer was closed before the download finished

        self.tasks.run(lambda: musicbrainz.fetch_cover(self.http, mbid, group, size=1200),
                       done, lambda e: done(None))

    def _render_album(self) -> None:
        album = self.album
        if album is None:
            return
        self.album_label.setText(album.title)
        self.artist_label.setText(album.artist + (f"  ·  {album.date}" if album.date else ""))
        source = {
            "musicbrainz": "Metadata: MusicBrainz",
            "cdtext": "Metadata: CD-Text",
            "none": "No metadata found. Use Disc → Edit track info to name the tracks",
        }[album.source]
        if self.loaded and self.loaded.candidates is None:
            source += " (MusicBrainz unreachable, will retry)"
        if any(t.overridden for t in album.tracks):
            source += " · includes your renames"
        self.source_label.setText(source)

        self.table.setRowCount(0)
        for t in album.tracks:
            r = self.table.rowCount()
            self.table.insertRow(r)
            for col, text in enumerate([str(t.number), t.title, t.artist, fmt_duration(t.duration_s)]):
                self.table.setItem(r, col, _item(text))
        self._highlight_current()

    def _show_no_disc(self, why: str = "No disc") -> None:
        if self.loaded is not None:
            return
        self.album_label.setText(why)
        self.artist_label.setText("Insert an audio CD")
        self.source_label.setText("")
        self.table.setRowCount(0)
        self._clear_cover("media-optical")
        self._update_disc_actions()

    def _unload_disc(self) -> None:
        self._mb_retry.stop()
        self.player.unload()
        self.tracker.stop()
        self.loaded = None
        self.album = self.base_album = None
        self.per_track_album = {}
        self.current = None
        self.now_label.setText("")
        self.scrobble_label.setText("")
        self._show_no_disc()

    def _eject(self) -> None:
        if getattr(self, "_ejecting", False):
            return
        self.player.stop()
        device = self.device()
        self._unload_disc()
        self._suppress_autoload = True
        self._ejecting = True
        self.btn_eject.setEnabled(False)
        self.statusBar().showMessage("Ejecting…")

        def done(result) -> None:
            self._ejecting = False
            self.btn_eject.setEnabled(True)
            if isinstance(result, Exception):
                self.statusBar().showMessage(f"Eject failed: {result}", 8000)
            else:
                self.statusBar().clearMessage()

        self.tasks.run(lambda: disc.eject(device), done, done)

    def _edit_tracks(self, all_artists_to_album_artist: bool = False) -> None:
        if not (self.loaded and self.base_album and self.album):
            return
        dlg = TrackEditor(self.store, self.loaded.toc.disc_id, self.base_album, self.album,
                          self.per_track_album, self,
                          all_artists_to_album_artist=all_artists_to_album_artist)
        if dlg.exec():
            self._apply_overrides()
            # The track already playing keeps the names it started with for
            # its scrobble; Now Playing is refreshed with the new names.
            if self.player.current_track is not None and self.album:
                pt = metadata.played_track(self.album, self.per_track_album, self.player.current_track)
                if pt:
                    self._show_now_playing(pt)
                    self.manager.now_playing(pt)

    def _rename_list(self) -> None:
        RenameListDialog(self.store, self).exec()
        self._apply_overrides()

    def _scrobble_log(self) -> None:
        ScrobbleLogDialog(self.store, self.manager.resubmit, self).exec()
        self._update_service_warning()

    # ------------------------------------------------------------ playback

    def _on_row_activated(self, index) -> None:
        if self.album and 0 <= index.row() < len(self.album.tracks):
            self.player.play_track(self.album.tracks[index.row()].number)

    def _play_pause(self) -> None:
        if self.player.state == STOPPED:
            rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
            if rows and self.album:
                self.player.play_track(self.album.tracks[rows[0].row()].number)
                return
        self.player.toggle_pause()

    def _on_track_started(self, number: int) -> None:
        if self.album is None:
            return
        pt = metadata.played_track(self.album, self.per_track_album, number)
        if pt is None:
            return
        self.current = pt
        self.tracker.start(pt)
        self.manager.now_playing(pt)
        self._show_now_playing(pt)
        self.slider.set_length(pt.duration_s)
        self.slider.setEnabled(True)
        self.total.setText(fmt_duration(pt.duration_s))
        self._highlight_current()

    def _seek_to(self, seconds: int) -> None:
        self.player.seek(seconds)
        self.elapsed.setText(fmt_duration(seconds))

    def _show_now_playing(self, pt: PlayedTrack) -> None:
        self.now_label.setText(f"{pt.track_number}. {pt.title} — {pt.artist}")

    def _on_player_state(self, state: str) -> None:
        icon = "media-playback-pause" if state == PLAYING else "media-playback-start"
        fallback = QStyle.StandardPixmap.SP_MediaPause if state == PLAYING else QStyle.StandardPixmap.SP_MediaPlay
        self.btn_play.setIcon(QIcon.fromTheme(icon, self.style().standardIcon(fallback)))
        if state == PAUSED:
            self.tracker.pause()
        elif state == PLAYING:
            if self.tracker.session is not None and self.tracker.session._resumed_at is None:
                self.tracker.resume()
                if self.current:
                    self.manager.now_playing(self.current)
        elif state == STOPPED:
            self.tracker.stop()
            self.current = None
            self.now_label.setText("")
            self.scrobble_label.setText("")
            self.slider.set_position(0)
            self.slider.setEnabled(False)
            self.elapsed.setText("0:00")
            self._highlight_current()

    def _highlight_current(self) -> None:
        cur = self.player.current_track
        for r in range(self.table.rowCount()):
            item0 = self.table.item(r, 0)
            is_cur = item0 is not None and item0.text() == str(cur)
            for c in range(self.table.columnCount()):
                it = self.table.item(r, c)
                if it:
                    f = it.font()
                    f.setBold(is_cur)
                    it.setFont(f)

    def _on_tick(self) -> None:
        self.tracker.check()
        if self.player.state == STOPPED or self.current is None:
            return
        pos = self.player.position_s()
        if not self.slider.isSliderDown():
            self.slider.set_position(int(pos))
            self.elapsed.setText(fmt_duration(pos))
        played, threshold, done = self.tracker.progress()
        if not self.current.scrobblable:
            text = "Not scrobbling: add track info (Ctrl+E)"
        elif not self.settings.scrobbling:
            text = "Scrobbling off (play is kept in the log)"
        elif not (self.settings.lastfm_enabled or self.settings.listenbrainz_enabled):
            text = "No services set up (Tools → Settings)"
        elif threshold is None:
            text = "Not scrobbling: track is 30 seconds or shorter"
        elif done:
            text = "Scrobbled ✓"
        else:
            text = f"Scrobbles in {fmt_duration(max(0, threshold - played))}"
        self.scrobble_label.setText(text)

    # --------------------------------------------------------------- close

    def closeEvent(self, event) -> None:
        self.tracker.check()
        self.player.shutdown()
        self.manager.shutdown()
        super().closeEvent(event)
