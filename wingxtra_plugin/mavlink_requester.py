from __future__ import annotations

import json
import logging
import socket
import time


REMOTE_EXECUTE_MESSAGE_TYPE = 1005
REMOTE_COMMAND_TELEMETRYCTRL = 108
REMOTE_COMMAND_MAVLINK = 6502
TELEMETRY_REQUEST_START = 1
TELEMETRY_REQUEST_RESUME = 3
TELEMETRY_ADJUST_RATE = 4


class MavlinkStreamRequester:
    def __init__(
        self,
        comm_host: str,
        comm_port: int,
        telemetry_rate_level: int = 2,
    ) -> None:
        self._logger = logging.getLogger(__name__)
        self._target = (comm_host, comm_port)
        self._telemetry_rate_level = telemetry_rate_level
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._last_sent: dict[int, float] = {}
        self._last_telemetry_refresh = 0.0
        self._profile = (
            (0, 1.0),    # HEARTBEAT
            (33, 0.5),   # GLOBAL_POSITION_INT
            (24, 1.0),   # GPS_RAW_INT
            (74, 0.7),   # VFR_HUD
            (30, 0.5),   # ATTITUDE
            (147, 1.5),  # BATTERY_STATUS
            (1, 1.0),    # SYS_STATUS
        )

    def maybe_refresh(self, now_s: float | None = None) -> None:
        now_s = time.monotonic() if now_s is None else float(now_s)

        if (now_s - self._last_telemetry_refresh) >= 12.0:
            self._send_remote_execute({"C": REMOTE_COMMAND_TELEMETRYCTRL, "Act": TELEMETRY_REQUEST_START})
            self._send_remote_execute({"C": REMOTE_COMMAND_TELEMETRYCTRL, "Act": TELEMETRY_REQUEST_RESUME})
            self._send_remote_execute(
                {
                    "C": REMOTE_COMMAND_TELEMETRYCTRL,
                    "Act": TELEMETRY_ADJUST_RATE,
                    "LVL": self._telemetry_rate_level,
                }
            )
            self._last_telemetry_refresh = now_s

        for message_id, period_s in self._profile:
            last_sent = self._last_sent.get(message_id, 0.0)
            if (now_s - last_sent) < period_s:
                continue
            self._send_remote_execute({"C": REMOTE_COMMAND_MAVLINK, "Act": message_id})
            self._last_sent[message_id] = now_s

    def _send_remote_execute(self, payload: dict) -> None:
        message = {
            "mt": REMOTE_EXECUTE_MESSAGE_TYPE,
            "ms": payload,
        }
        try:
            self._sock.sendto(
                json.dumps(message, separators=(",", ":")).encode("utf-8"),
                self._target,
            )
        except OSError as exc:
            self._logger.warning("Failed to request MAVLink stream on %s:%s: %s", *self._target, exc)
