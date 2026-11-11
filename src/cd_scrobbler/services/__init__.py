"""Scrobble service clients."""

from __future__ import annotations

from dataclasses import dataclass, field


class AuthError(Exception):
    """Credentials missing or rejected; user action needed. Queue is kept."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class TemporaryError(Exception):
    """Server/network trouble; retry later."""


@dataclass
class BatchResult:
    """Outcome of submitting a batch. Ids not listed in any field stay pending."""

    sent: list[int] = field(default_factory=list)
    ignored: dict[int, str] = field(default_factory=dict)  # accepted by server but not counted
    failed: dict[int, str] = field(default_factory=dict)  # permanently rejected
