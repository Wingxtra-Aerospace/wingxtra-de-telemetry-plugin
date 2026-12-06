from __future__ import annotations

import logging
import socket
import time
from typing import Any

from .mavlink_sniffer import MavlinkSniffer

# HEARTBEAT, SYS_STATUS, GLOBAL_POSITION_INT, MISSION_CURRENT, MISSION_ITEM_REACHED, VFR_HUD, BATTERY_STATUS
TELEMETRY_MESSAGE_IDS = frozenset({0, 1, 33, 42, 46, 74, 147})


def telemetry_frames(data: bytes) -> bytes:
    """Keep only the frames the telemetry decoder uses; decoding the router's full stream in Python costs a core."""
    kept = bytearray()
    i = 0
    while i < len(data):
        if data[i] == 0xFD and i + 10 <= len(data):
            size = 12 + data[i + 1] + (13 if data[i + 2] & 0x01 else 0)
            message_id = data[i + 7] | data[i + 8] << 8 | data[i + 9] << 16
        elif data[i] == 0xFE and i + 6 <= len(data):
            size = 8 + data[i + 1]
            message_id = data[i + 5]
        else:
            i += 1
            continue
        if message_id in TELEMETRY_MESSAGE_IDS:
            kept += data[i : i + size]
        i += size
    return bytes(kept)


class MavlinkEndpointClient:
    """Receive MAVLink from a router endpoint that sends to this UDP port, as FlightOS endpoints do."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 14572,
        poll_timeout_s: float = 0.2,
        state_ttl_s: float = 12.0,
        sock: socket.socket | None = None,
    ) -> None:
        self._logger = logging.getLogger(__name__)
        self._poll_timeout_s = max(0.0, float(poll_timeout_s))
        self._decoder = MavlinkSniffer(port=port, state_ttl_s=state_ttl_s, open_socket=False)
        self._sock = sock
        if self._sock is None:
            try:
                self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._sock.bind((host, int(port)))
            except OSError as exc:
                self._logger.warning("MAVLink endpoint disabled on %s:%s: %s", host, port, exc)
                if self._sock is not None:
                    self._sock.close()
                self._sock = None

    def poll(self, timeout_s: float | None = None) -> dict[str, Any]:
        if self._sock is None:
            return self._decoder.poll(0.0)
        budget = self._poll_timeout_s if timeout_s is None else max(0.0, float(timeout_s))
        deadline = time.time() + budget
        while True:
            remaining = deadline - time.time()
            if remaining < 0:
                break
            try:
                self._sock.settimeout(min(0.2, remaining))
                payload, _ = self._sock.recvfrom(65535)
            except (socket.timeout, BlockingIOError):
                break
            frames = telemetry_frames(payload)
            if frames:
                self._decoder.ingest_frames(frames)
        return self._decoder.poll(0.0)

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None
