"""Qt user interface."""

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QMessageBox, QWidget


def plain_label(text: str = "", parent: QWidget | None = None) -> QLabel:
    """A QLabel that never interprets text as HTML (metadata is untrusted)."""
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    return label


def link_label(before: str, url: str, after: str = "", parent: QWidget | None = None) -> QLabel:
    """A label with one clickable HTTPS link that opens in the default browser.

    Only for fixed text written in this codebase, never for metadata.
    """
    if not url.startswith("https://"):
        raise ValueError("link_label only accepts https:// URLs")
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setText(
        f'{html.escape(before)}<a href="{html.escape(url, quote=True)}">{html.escape(url)}</a>'
        f"{html.escape(after).replace(chr(10), '<br>')}"
    )
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    label.setOpenExternalLinks(True)  # opens via QDesktopServices → default browser
    label.setWordWrap(True)
    return label


def message(parent: QWidget | None, title: str, text: str,
            icon: QMessageBox.Icon = QMessageBox.Icon.Information) -> None:
    box = QMessageBox(icon, title, text, QMessageBox.StandardButton.Ok, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.exec()
