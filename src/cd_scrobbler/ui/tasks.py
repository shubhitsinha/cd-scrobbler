"""Run blocking work (disk, network) off the GUI thread and deliver results back to it."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

log = logging.getLogger(__name__)


class TaskRunner(QObject):
    _done = Signal(object, object, object)  # callback, result, exception

    def __init__(self, parent=None):
        super().__init__(parent)
        self._done.connect(self._deliver)

    def run(
        self,
        fn: Callable[[], Any],
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> None:
        def worker():
            try:
                result = fn()
            except Exception as exc:  # delivered to on_error in the GUI thread
                self._done.emit(on_error, None, exc)
            else:
                self._done.emit(on_done, result, None)

        threading.Thread(target=worker, daemon=True).start()

    def _deliver(self, callback, result, exc) -> None:
        if callback is None:
            if exc is not None:
                log.warning("Background task failed: %s", exc)
            return
        callback(exc if exc is not None else result)
