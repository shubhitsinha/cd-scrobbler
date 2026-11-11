"""Settings: CD device, Last.fm and ListenBrainz accounts.

Secrets are read from / written to the system keyring only. They are shown
in password fields and never placed in the settings file or logs.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from cd_scrobbler import config, credentials as cred, disc, net
from cd_scrobbler.services import AuthError
from cd_scrobbler.services.lastfm import TOKEN_NOT_AUTHORIZED, LastFm, valid_key
from cd_scrobbler.services.listenbrainz import ListenBrainz, valid_token
from cd_scrobbler.ui import link_label, message, plain_label
from cd_scrobbler.ui.tasks import TaskRunner

log = logging.getLogger(__name__)


def _secret_field(value: str | None, max_len: int = 128) -> QLineEdit:
    w = QLineEdit(value or "")
    w.setEchoMode(QLineEdit.EchoMode.Password)
    w.setMaxLength(max_len)
    w.setInputMethodHints(
        Qt.InputMethodHint.ImhHiddenText | Qt.InputMethodHint.ImhNoPredictiveText
        | Qt.InputMethodHint.ImhSensitiveData
    )
    return w


class SettingsDialog(QDialog):
    def __init__(self, settings: config.Settings, tasks: TaskRunner, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(560)
        self.settings = settings
        self._tasks = tasks
        self._http = net.new_session()

        try:
            cred._get_backend()
            keyring_ok = True
        except cred.InsecureKeyringError:
            keyring_ok = False

        layout = QVBoxLayout(self)

        # Device
        dev_box = QGroupBox("CD drive")
        f = QFormLayout(dev_box)
        self.device = QLineEdit(settings.device)
        self.device.setPlaceholderText(f"Default ({disc.default_device()})")
        f.addRow("Device:", self.device)
        layout.addWidget(dev_box)

        # Playback
        play_box = QGroupBox("Playback")
        f = QVBoxLayout(play_box)
        self.autoplay = QCheckBox("Start playing when a disc is inserted (plays from the first track to the end)")
        self.autoplay.setChecked(settings.autoplay)
        self.ask_release = QCheckBox("Ask which edition when MusicBrainz finds several")
        self.ask_release.setChecked(settings.ask_release)
        self.ask_release.setToolTip(
            "When off, the first MusicBrainz match is used. An edition you picked "
            "earlier for a disc is still remembered. Change it any time with "
            "Disc → Choose release."
        )
        f.addWidget(self.autoplay)
        f.addWidget(self.ask_release)
        layout.addWidget(play_box)

        # Keyring
        layout.addWidget(plain_label("Secret storage: " + cred.backend_description()))

        # Last.fm
        lf_box = QGroupBox("Last.fm")
        f = QFormLayout(lf_box)
        self.lf_enabled = QCheckBox("Scrobble to Last.fm")
        self.lf_enabled.setChecked(settings.lastfm_enabled)
        f.addRow(self.lf_enabled)
        f.addRow(link_label(
            "Create a free API account at ",
            "https://www.last.fm/api/account/create",
            "\nand paste its API key and shared secret below.",
        ))
        self.lf_key = _secret_field(cred.get_secret(cred.LASTFM_API_KEY) if keyring_ok else "", 32)
        self.lf_secret = _secret_field(cred.get_secret(cred.LASTFM_API_SECRET) if keyring_ok else "", 32)
        f.addRow("API key:", self.lf_key)
        f.addRow("Shared secret:", self.lf_secret)
        row = QHBoxLayout()
        self.lf_status = plain_label()
        self.lf_connect = QPushButton("Connect account…")
        self.lf_connect.clicked.connect(self._lastfm_connect)
        self.lf_disconnect = QPushButton("Disconnect")
        self.lf_disconnect.clicked.connect(self._lastfm_disconnect)
        row.addWidget(self.lf_status, 1)
        row.addWidget(self.lf_connect)
        row.addWidget(self.lf_disconnect)
        f.addRow(row)
        layout.addWidget(lf_box)

        # ListenBrainz
        lb_box = QGroupBox("ListenBrainz")
        f = QFormLayout(lb_box)
        self.lb_enabled = QCheckBox("Submit listens to ListenBrainz")
        self.lb_enabled.setChecked(settings.listenbrainz_enabled)
        f.addRow(self.lb_enabled)
        f.addRow(link_label("Find your user token at ", "https://listenbrainz.org/settings/"))
        self.lb_token = _secret_field(cred.get_secret(cred.LISTENBRAINZ_TOKEN) if keyring_ok else "", 64)
        f.addRow("User token:", self.lb_token)
        row = QHBoxLayout()
        self.lb_status = plain_label()
        self.lb_check = QPushButton("Verify token")
        self.lb_check.clicked.connect(self._lb_verify)
        row.addWidget(self.lb_status, 1)
        row.addWidget(self.lb_check)
        f.addRow(row)
        layout.addWidget(lb_box)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if not keyring_ok:
            for w in (self.lf_key, self.lf_secret, self.lb_token, self.lf_connect, self.lb_check,
                      self.lf_disconnect):
                w.setEnabled(False)
            layout.insertWidget(0, plain_label(
                "No secure keyring is available, so account settings are disabled.\n"
                "Install/unlock KWallet or GNOME Keyring and restart the app."
            ))
        self._refresh_status()

    # --- status -----------------------------------------------------------

    def _refresh_status(self) -> None:
        has_session = bool(cred.get_secret(cred.LASTFM_SESSION_KEY)) if self.lf_connect.isEnabled() else False
        self.lf_status.setText(
            f"Connected as {self.settings.lastfm_username}" if has_session and self.settings.lastfm_username
            else ("Connected" if has_session else "Not connected")
        )
        self.lf_disconnect.setEnabled(has_session)
        if self.settings.listenbrainz_username and self.lb_token.text():
            self.lb_status.setText(f"Token for {self.settings.listenbrainz_username}")

    # --- Last.fm desktop auth ---------------------------------------------

    def _lastfm_credentials(self) -> tuple[str, str] | None:
        key, secret = self.lf_key.text().strip(), self.lf_secret.text().strip()
        if not (valid_key(key) and valid_key(secret)):
            message(self, "Last.fm", "The API key and shared secret must each be 32 hexadecimal characters.")
            return None
        return key, secret

    def _lastfm_connect(self) -> None:
        creds = self._lastfm_credentials()
        if not creds:
            return
        key, secret = creds
        try:
            cred.set_secret(cred.LASTFM_API_KEY, key)
            cred.set_secret(cred.LASTFM_API_SECRET, secret)
        except Exception as exc:
            message(self, "Keyring", f"Could not store credentials: {exc}", QMessageBox.Icon.Warning)
            return
        client = LastFm(self._http, key, secret)
        self.lf_connect.setEnabled(False)
        self.lf_status.setText("Requesting authorisation…")
        self._tasks.run(client.get_token, lambda tok: self._lastfm_got_token(client, tok), self._lastfm_error)

    def _lastfm_got_token(self, client: LastFm, token) -> None:
        if isinstance(token, Exception):
            return self._lastfm_error(token)
        url = client.auth_url(token)
        QDesktopServices.openUrl(QUrl(url))
        box = QMessageBox(QMessageBox.Icon.Information, "Connect Last.fm",
                          "Your browser has opened Last.fm. Approve access for this application, "
                          "then click Continue.\n\nIf the browser did not open, visit:\n" + url,
                          QMessageBox.StandardButton.NoButton, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.addButton("Continue", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        if box.exec() == QMessageBox.StandardButton.Cancel:
            self.lf_connect.setEnabled(True)
            self._refresh_status()
            return
        self.lf_status.setText("Finishing…")
        self._tasks.run(lambda: client.get_session(token), lambda r: self._lastfm_got_session(client, token, r),
                        lambda e: self._lastfm_session_error(client, token, e))

    def _lastfm_session_error(self, client: LastFm, token: str, exc: BaseException) -> None:
        if isinstance(exc, AuthError) and exc.code == TOKEN_NOT_AUTHORIZED:
            # Token not yet authorised; let the user try again.
            self._lastfm_got_token(client, token)
            return
        self._lastfm_error(exc)

    def _lastfm_got_session(self, client, token, result) -> None:
        if isinstance(result, Exception):
            return self._lastfm_session_error(client, token, result)
        username, session_key = result
        try:
            cred.set_secret(cred.LASTFM_SESSION_KEY, session_key)
        except Exception as exc:
            return self._lastfm_error(exc)
        self.settings.lastfm_username = username
        self.lf_enabled.setChecked(True)
        self.lf_connect.setEnabled(True)
        self._refresh_status()

    def _lastfm_error(self, exc) -> None:
        self.lf_connect.setEnabled(True)
        self._refresh_status()
        message(self, "Last.fm", f"Could not connect: {exc}", QMessageBox.Icon.Warning)

    def _lastfm_disconnect(self) -> None:
        cred.delete_secret(cred.LASTFM_SESSION_KEY)
        self.settings.lastfm_username = ""
        self._refresh_status()

    # --- ListenBrainz -----------------------------------------------------

    def _lb_verify(self) -> None:
        token = self.lb_token.text().strip()
        if not valid_token(token):
            message(self, "ListenBrainz", "That doesn't look like a ListenBrainz user token.")
            return
        client = ListenBrainz(self._http, token)
        self.lb_check.setEnabled(False)
        self.lb_status.setText("Checking…")

        def done(name):
            self.lb_check.setEnabled(True)
            if isinstance(name, Exception):
                self.lb_status.setText("Verification failed")
                message(self, "ListenBrainz", str(name), QMessageBox.Icon.Warning)
                return
            self.settings.listenbrainz_username = name
            self.lb_status.setText(f"Valid token for {name}")

        self._tasks.run(client.validate, done, done)

    # --- save -------------------------------------------------------------

    def _save(self) -> None:
        dev = self.device.text().strip()
        if dev:
            try:
                dev = disc.validate_device(dev)
            except ValueError as exc:
                message(self, "CD drive", str(exc), QMessageBox.Icon.Warning)
                return
        self.settings.device = dev

        if self.lf_key.isEnabled():
            key, secret = self.lf_key.text().strip(), self.lf_secret.text().strip()
            if (key or secret) and not (valid_key(key) and valid_key(secret)):
                message(self, "Last.fm", "The API key and shared secret must each be 32 hexadecimal characters.")
                return
            token = self.lb_token.text().strip()
            if token and not valid_token(token):
                message(self, "ListenBrainz", "That doesn't look like a ListenBrainz user token.")
                return
            try:
                if key != (cred.get_secret(cred.LASTFM_API_KEY) or ""):
                    # A session key is bound to the API key that created it.
                    cred.delete_secret(cred.LASTFM_SESSION_KEY)
                    self.settings.lastfm_username = ""
                cred.set_secret(cred.LASTFM_API_KEY, key)
                cred.set_secret(cred.LASTFM_API_SECRET, secret)
                cred.set_secret(cred.LISTENBRAINZ_TOKEN, token)
            except Exception as exc:
                message(self, "Keyring", f"Could not store credentials: {exc}", QMessageBox.Icon.Warning)
                return
            if not token:
                self.settings.listenbrainz_username = ""

        self.settings.lastfm_enabled = self.lf_enabled.isChecked()
        self.settings.listenbrainz_enabled = self.lb_enabled.isChecked()
        self.settings.autoplay = self.autoplay.isChecked()
        self.settings.ask_release = self.ask_release.isChecked()
        config.save(self.settings)
        self.accept()
