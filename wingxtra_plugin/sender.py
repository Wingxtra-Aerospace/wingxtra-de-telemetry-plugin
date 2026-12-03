from __future__ import annotations

import json
import logging
import socket
import time
from typing import Any
from urllib import error, request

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

    def send(self, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        req = request.Request(
            self._api_url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-API-Key": self._api_key,
            },
        )
        self._perform_request_with_retry(req)

    def _perform_request_with_retry(self, req: request.Request) -> None:
        last_exc: Exception | None = None
        for attempt in range(1, self._transient_retry_attempts + 1):
            try:
                with request.urlopen(req, timeout=self._timeout) as resp:
                    status = getattr(resp, "status", 200)
                    if status >= 400:
                        raise error.HTTPError(self._api_url, status, "HTTP error", hdrs=resp.headers, fp=None)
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
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, Exception):
            return _is_transient_request_error(reason)
        return True
    return False
