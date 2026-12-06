from __future__ import annotations

import http.client
import json
import logging
import socket
import ssl
import time
from typing import Any
from urllib import error
from urllib.parse import urlsplit

_TRANSIENT_HTTP_STATUS_CODES = {429, 500, 502, 503, 504}


class TelemetrySender:
    def __init__(
        self,
        api_url: str,
        api_key: str,
        timeout_seconds: float = 3.0,
        transient_retry_attempts: int = 3,
    ) -> None:
        self._api_url = api_url
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._transient_retry_attempts = max(1, transient_retry_attempts)
        parts = urlsplit(api_url)
        self._https = parts.scheme == "https"
        self._host = parts.hostname or ""
        self._port = parts.port
        self._path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        self._ssl_context = ssl.create_default_context() if self._https else None
        self._connection: http.client.HTTPConnection | None = None

    def send(self, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-API-Key": self._api_key}
        self._perform_request_with_retry(body, headers)

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _connect(self) -> http.client.HTTPConnection:
        if self._https:
            return http.client.HTTPSConnection(
                self._host, self._port, timeout=self._timeout, context=self._ssl_context
            )
        return http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)

    def _post(self, body: bytes, headers: dict[str, str]) -> None:
        # One kept-alive connection: a new TLS context and handshake per send cost about a second of CPU on a Pi.
        for reused in (self._connection is not None, False):
            if self._connection is None:
                self._connection = self._connect()
            try:
                self._connection.request("POST", self._path, body=body, headers=headers)
                response = self._connection.getresponse()
                response.read()
            except (http.client.HTTPException, ConnectionError):
                self.close()
                if reused:
                    # The server closed the idle connection; send again on a fresh one.
                    continue
                raise
            except Exception:
                self.close()
                raise
            if response.will_close:
                self.close()
            if response.status >= 400:
                raise error.HTTPError(self._api_url, response.status, response.reason, hdrs=response.headers, fp=None)
            return

    def _perform_request_with_retry(self, body: bytes, headers: dict[str, str]) -> None:
        last_exc: Exception | None = None
        for attempt in range(1, self._transient_retry_attempts + 1):
            try:
                self._post(body, headers)
                return
            except Exception as exc:  # intentionally broad; retry only transient classes below
                if not _is_transient_request_error(exc) or attempt >= self._transient_retry_attempts:
                    raise
                last_exc = exc
                time.sleep(min(1.5, 0.35 * attempt))
        if last_exc is not None:
            raise last_exc


def send_loop(
    *,
    get_payload,
    sender: TelemetrySender,
    send_interval_seconds: float,
    offline_backoff_seconds: float,
) -> None:
    logger = logging.getLogger(__name__)
    failures = 0

    while True:
        payload = get_payload()
        try:
            sender.send(payload)
            failures = 0
            time.sleep(send_interval_seconds)
        except Exception as exc:  # intentionally broad for resilience
            failures += 1
            delay = min(30.0, offline_backoff_seconds * (2 ** min(failures, 8)))
            logger.warning("Send failed (%s). Retrying in %.1fs", exc, delay)
            time.sleep(delay)


def _is_transient_request_error(exc: Exception) -> bool:
    if isinstance(exc, error.HTTPError):
        return exc.code in _TRANSIENT_HTTP_STATUS_CODES
    if isinstance(exc, (TimeoutError, socket.timeout, ConnectionError)):
        return True
    if isinstance(exc, error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, Exception):
            return _is_transient_request_error(reason)
        return True
    return False
