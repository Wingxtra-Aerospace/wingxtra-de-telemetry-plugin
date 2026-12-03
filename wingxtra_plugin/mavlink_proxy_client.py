from __future__ import annotations

import logging
import socket
import time
from typing import Any

from .mavlink_sniffer import MavlinkSniffer


class MavlinkProxyClient:
    def __init__(
        self,
        target_host: str,
        target_port: int,
        local_host: str = "0.0.0.0",
        local_port: int = 0,
        keepalive_interval_s: float = 2.0,
        poll_timeout_s: float = 0.05,
        sock: socket.socket | None = None,
    ) -> None:
        self._logger = logging.getLogger(__name__)
        self._target = (str(target_host), int(target_port))
        self._keepalive_interval_s = max(0.25, float(keepalive_interval_s))
        self._decoder = MavlinkSniffer(port=target_port, open_socket=False)
        self._last_keepalive_at = 0.0
        self._sock = sock

        if self._sock is None:
            try:
                self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._sock.bind((local_host, int(local_port)))
            except OSError as exc:
                self._logger.warning(
                    "MAVLink proxy client disabled for %s:%s: %s",
                    target_host,
                    target_port,
                    exc,
                )
                if self._sock is not None:
                    self._sock.close()
                self._sock = None

    def poll(self, timeout_s: float | None = None) -> dict[str, Any]:
        if self._sock is None:
            return self._decoder.poll(0.0)

        budget = max(0.0, float(timeout_s if timeout_s is not None else 0.05))
        self._maybe_keepalive()
        deadline = time.time() + budget

        while True:
            remaining = deadline - time.time()
            if remaining < 0:
                break
            try:
                self._sock.settimeout(min(0.2, remaining))
                payload, _ = self._sock.recvfrom(65535)
            except socket.timeout:
                break
            except BlockingIOError:
                break

            if payload:
                self._decoder.ingest_udp_payload(payload)

        return self._decoder.poll(0.0)

    def _maybe_keepalive(self) -> None:
        now = time.time()
        if (now - self._last_keepalive_at) < self._keepalive_interval_s:
            return
        try:
            self._sock.sendto(b"wx", self._target)
            self._last_keepalive_at = now
        except OSError as exc:
            self._logger.debug("MAVLink proxy keepalive failed: %s", exc)
