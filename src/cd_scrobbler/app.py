"""Entry point."""

from __future__ import annotations

import fcntl
import logging
import logging.handlers
import os
import sys

from cd_scrobbler import APP_ID, APP_NAME, __version__, credentials, paths


def _setup_logging() -> None:
    log_path = paths.state_dir() / "cd-scrobbler.log"
    handler = logging.handlers.RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=2)
    os.chmod(log_path, 0o600)
    handler.addFilter(credentials.redactor)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    console = logging.StreamHandler()
    console.addFilter(credentials.redactor)
    level = logging.DEBUG if os.environ.get("CD_SCROBBLER_DEBUG") else logging.INFO
    logging.basicConfig(level=level, handlers=[handler, console])


def _single_instance_lock():
    """Two running copies would scrobble every track twice; prevent that."""
    lock_path = paths.state_dir() / "instance.lock"
    fh = open(lock_path, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def main() -> int:
    os.umask(0o077)
    _setup_logging()
    log = logging.getLogger(APP_ID)
    log.info("%s %s starting", APP_NAME, __version__)

    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setDesktopFileName(APP_ID)

    lock = _single_instance_lock()
    if lock is None:
        from cd_scrobbler.ui import message

        message(None, APP_NAME, f"{APP_NAME} is already running.")
        return 1

    try:
        from cd_scrobbler.ui.main_window import MainWindow
        from cd_scrobbler.store import Store
    except ImportError as exc:
        from cd_scrobbler.ui import message

        message(None, APP_NAME, f"A required component is missing: {exc}\n\nSee README.md for dependencies.")
        return 1

    store = Store(paths.data_dir() / "cd-scrobbler.sqlite3")
    window = MainWindow(store)
    window.show()
    rc = app.exec()
    lock.close()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
