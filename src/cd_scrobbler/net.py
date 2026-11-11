"""Hardened HTTP helpers.

* HTTPS only, certificate verification always on (requests default, never disabled).
* Explicit timeouts on every request.
* Response bodies are size-capped while streaming.
* Redirects are not followed unless the caller opts in, and then only to HTTPS.
"""

from __future__ import annotations

import json
import logging
from urllib.parse import urlsplit

import requests

from cd_scrobbler import APP_ID, __version__

log = logging.getLogger(__name__)

USER_AGENT = f"{APP_ID}/{__version__} ( desktop CD player and scrobbler )"
TIMEOUT = (10, 30)  # connect, read
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 5

# Quiet urllib3's debug logging, which can include full URLs.
logging.getLogger("urllib3").setLevel(logging.WARNING)


class NetworkError(Exception):
    """Transport-level failure: offline, DNS, TLS, timeout, 5xx. Retryable."""


class HTTPStatusError(Exception):
    def __init__(self, status: int, body: object):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


def _check_https(url: str) -> None:
    if urlsplit(url).scheme != "https":
        raise ValueError(f"refusing non-HTTPS URL: {urlsplit(url).netloc}")


def new_session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    s.trust_env = True  # honour system proxy settings / CA bundle env vars
    return s


def _read_capped(resp: requests.Response, limit: int) -> bytes:
    length = resp.headers.get("Content-Length")
    if length and length.isdigit() and int(length) > limit:
        raise NetworkError("response too large")
    buf = bytearray()
    for chunk in resp.iter_content(64 * 1024):
        buf += chunk
        if len(buf) > limit:
            raise NetworkError("response too large")
    return bytes(buf)


def request(
    session: requests.Session,
    method: str,
    url: str,
    *,
    limit: int = MAX_JSON_BYTES,
    follow_redirects: bool = False,
    **kwargs,
) -> tuple[int, bytes, requests.structures.CaseInsensitiveDict]:
    _check_https(url)
    for _ in range(MAX_REDIRECTS + 1):
        try:
            resp = session.request(
                method, url, timeout=TIMEOUT, stream=True, allow_redirects=False, **kwargs
            )
        except requests.RequestException as exc:
            raise NetworkError(type(exc).__name__) from None
        with resp:
            if follow_redirects and resp.is_redirect:
                nxt = requests.compat.urljoin(url, resp.headers.get("Location", ""))
                _check_https(nxt)
                url = nxt
                continue
            try:
                body = _read_capped(resp, limit)
            except requests.RequestException as exc:
                raise NetworkError(type(exc).__name__) from None
            return resp.status_code, body, resp.headers
    raise NetworkError("too many redirects")


def request_json(session: requests.Session, method: str, url: str, **kwargs) -> tuple[int, object]:
    status, body, _ = request(session, method, url, **kwargs)
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        data = None
    if status >= 500 or status == 429:
        raise NetworkError(f"HTTP {status}")
    return status, data
