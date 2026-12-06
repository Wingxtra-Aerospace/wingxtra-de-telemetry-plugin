from __future__ import annotations

import logging
import math
import socket
import time
from dataclasses import dataclass, field
from typing import Any

from pymavlink import mavutil
from pymavlink.dialects.v20 import ardupilotmega as mavlink2


@dataclass
class MavlinkTelemetryState:
    position: dict[str, Any] = field(default_factory=dict)
    velocity: dict[str, Any] = field(default_factory=dict)
    battery: dict[str, Any] = field(default_factory=dict)
    attitude: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    mission: dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        for key in ("position", "velocity", "battery", "attitude", "state", "mission"):
            value = getattr(self, key)
            if value:
                payload[key] = dict(value)
        return payload


class MavlinkSniffer:
    def __init__(
        self,
        port: int,
        iface: str = "wlan0",
        poll_timeout_s: float = 0.05,
        state_ttl_s: float = 12.0,
        open_socket: bool = True,
    ) -> None:
        self._logger = logging.getLogger(__name__)
        self._port = port
        self._iface = iface
        self._poll_timeout_s = max(0.0, float(poll_timeout_s))
        self._state_ttl_s = max(0.0, float(state_ttl_s))
        self._parser = mavlink2.MAVLink(None)
        self._state = MavlinkTelemetryState()
        self._state_updated_at: dict[str, float] = {}
        self._section_ttl_s = {
            "position": self._state_ttl_s,
            "velocity": self._state_ttl_s,
            "attitude": self._state_ttl_s,
            "state": self._state_ttl_s,
            "battery": max(self._state_ttl_s, 45.0),
            "mission": self._state_ttl_s,
        }
        self._sock: socket.socket | None = None

        if not open_socket:
            return

        try:
            self._sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
            self._sock.bind((iface, 0))
        except OSError as exc:
            self._logger.warning(
                "MAVLink sniff disabled on iface=%s port=%s: %s",
                iface,
                port,
                exc,
            )
            if self._sock is not None:
                self._sock.close()
            self._sock = None

    def poll(self, timeout_s: float | None = None) -> dict[str, Any]:
        if self._sock is None:
            return self._current_payload()

        budget = self._poll_timeout_s if timeout_s is None else max(0.0, float(timeout_s))
        deadline = time.time() + budget

        while True:
            remaining = deadline - time.time()
            if remaining < 0:
                break
            try:
                self._sock.settimeout(min(0.2, remaining))
                packet = self._sock.recv(65535)
            except socket.timeout:
                break
            except BlockingIOError:
                break

            payload = _extract_udp_payload_for_port(packet, self._port)
            if payload is None:
                continue
            self.ingest_udp_payload(payload)

        return self._current_payload()

    def ingest_udp_payload(self, payload: bytes) -> dict[str, Any]:
        for byte in payload:
            try:
                message = self._parser.parse_char(bytes([byte]))
            except Exception:
                continue
            if message is None:
                continue
            self._update_from_message(message)
        return self._current_payload()

    def ingest_frames(self, frames: bytes) -> None:
        """Decode whole frames at once; byte-by-byte parsing is several times slower on a Pi."""
        try:
            messages = self._parser.parse_buffer(frames) or []
        except Exception:
            # A corrupt frame drops this batch; the parser resynchronises on the next one.
            self._parser = mavlink2.MAVLink(None)
            return
        for message in messages:
            self._update_from_message(message)

    def _update_from_message(self, message: Any) -> None:
        msg_type = getattr(message, "get_type", lambda: None)()
        if not msg_type or msg_type == "BAD_DATA":
            return

        if msg_type == "SYS_STATUS":
            battery: dict[str, Any] = {}
            voltage_battery = getattr(message, "voltage_battery", None)
            voltage_v = None
            if voltage_battery not in (None, 0xFFFF):
                voltage_v = float(voltage_battery) / 1000.0
                battery["voltage_v"] = voltage_v

            battery_remaining = getattr(message, "battery_remaining", None)
            normalized_remaining = _normalize_battery_remaining_pct(battery_remaining, voltage_v)
            if normalized_remaining is not None:
                battery["remaining_pct"] = normalized_remaining

            if battery:
                self._state.battery = {**self._state.battery, **battery}
                self._mark_updated("battery")
            return

        if msg_type == "BATTERY_STATUS":
            battery: dict[str, Any] = {}
            voltages = getattr(message, "voltages", None) or []
            voltage_mv = next((value for value in voltages if value not in (None, 0xFFFF)), None)
            voltage_v = None
            if voltage_mv is not None:
                voltage_v = float(voltage_mv) / 1000.0
                battery["voltage_v"] = voltage_v

            battery_remaining = getattr(message, "battery_remaining", None)
            normalized_remaining = _normalize_battery_remaining_pct(battery_remaining, voltage_v)
            if normalized_remaining is not None:
                battery["remaining_pct"] = normalized_remaining

            if battery:
                self._state.battery = {**self._state.battery, **battery}
                self._mark_updated("battery")
            return

        if msg_type == "GLOBAL_POSITION_INT":
            lat = getattr(message, "lat", None)
            lon = getattr(message, "lon", None)
            if lat is not None and lon is not None:
                self._state.position = {
                    "lat": float(lat) / 1e7,
                    "lon": float(lon) / 1e7,
                    "alt_m": self._global_position_altitude_m(message),
                }
                self._mark_updated("position")

            vx = getattr(message, "vx", None)
            vy = getattr(message, "vy", None)
            if vx is not None and vy is not None:
                groundspeed = math.hypot(float(vx), float(vy)) / 100.0
                self._state.velocity = {"groundspeed_mps": groundspeed}
                self._mark_updated("velocity")

            heading = getattr(message, "hdg", None)
            if heading not in (None, 0xFFFF):
                self._state.attitude = {"yaw_deg": float(heading) / 100.0}
                self._mark_updated("attitude")
            return

        if msg_type == "VFR_HUD":
            groundspeed = getattr(message, "groundspeed", None)
            if groundspeed is not None:
                self._state.velocity = {"groundspeed_mps": float(groundspeed)}
                self._mark_updated("velocity")

            heading = getattr(message, "heading", None)
            if heading is not None:
                self._state.attitude = {"yaw_deg": float(heading)}
                self._mark_updated("attitude")

            alt = getattr(message, "alt", None)
            if alt is not None and "alt_m" not in self._state.position:
                self._state.position = {**self._state.position, "alt_m": float(alt)}
                self._mark_updated("position")
            return

        if msg_type == "HEARTBEAT":
            vehicle_type = getattr(message, "type", None)
            autopilot_type = getattr(message, "autopilot", None)
            if vehicle_type == mavlink2.MAV_TYPE_GCS or autopilot_type == mavlink2.MAV_AUTOPILOT_INVALID:
                return
            mode = mavutil.mode_string_v10(message)
            if isinstance(mode, str) and mode.startswith("Mode("):
                mode = None
            base_mode = getattr(message, "base_mode", 0) or 0
            armed = bool(base_mode & mavlink2.MAV_MODE_FLAG_SAFETY_ARMED)
            self._state.state = {
                key: value
                for key, value in {
                    "mode": mode,
                    "armed": armed,
                }.items()
                if value is not None
            }
            self._mark_updated("state")
            return

        if msg_type == "MISSION_CURRENT":
            mission: dict[str, Any] = {}
            current_seq = getattr(message, "seq", None)
            total_count = getattr(message, "total", None)
            if current_seq is not None:
                mission["current_seq"] = int(current_seq)
            if total_count not in (None, 0xFFFF):
                mission["total_count"] = int(total_count)
            if mission:
                self._state.mission = {**self._state.mission, **mission}
                self._mark_updated("mission")
            return

        if msg_type == "MISSION_ITEM_REACHED":
            reached_seq = getattr(message, "seq", None)
            if reached_seq is not None:
                self._state.mission = {**self._state.mission, "reached_seq": int(reached_seq)}
                self._mark_updated("mission")
            return

    def _global_position_altitude_m(self, message: Any) -> float:
        relative_alt = getattr(message, "relative_alt", None)
        if relative_alt is not None:
            return float(relative_alt) / 1000.0

        alt = getattr(message, "alt", None)
        if alt is not None:
            return float(alt) / 1000.0

        return float(self._state.position.get("alt_m", 0.0))

    def _mark_updated(self, section: str) -> None:
        self._state_updated_at[section] = time.monotonic()

    def _current_payload(self) -> dict[str, Any]:
        if self._state_ttl_s <= 0:
            return self._state.to_payload()

        payload: dict[str, Any] = {}
        now_s = time.monotonic()
        for section in ("position", "velocity", "battery", "attitude", "state", "mission"):
            updated_at = self._state_updated_at.get(section)
            ttl_s = self._section_ttl_s.get(section, self._state_ttl_s)
            if updated_at is None or (now_s - updated_at) > ttl_s:
                continue
            value = getattr(self._state, section)
            if value:
                payload[section] = dict(value)
        return payload


def _normalize_battery_remaining_pct(raw_remaining: Any, voltage_v: float | None) -> int | None:
    if raw_remaining in (None, -1, 0xFF):
        return None

    try:
        remaining_pct = int(raw_remaining)
    except (TypeError, ValueError):
        return None

    if remaining_pct != 0 or voltage_v is None:
        return remaining_pct

    estimated_cells = max(1, min(12, round(voltage_v / 4.2)))
    healthy_voltage_threshold = estimated_cells * 3.85
    if voltage_v >= healthy_voltage_threshold:
        return None

    return remaining_pct


def _extract_udp_payload_for_port(packet: bytes, port: int) -> bytes | None:
    if len(packet) < 42:
        return None

    eth_proto = int.from_bytes(packet[12:14], "big")
    if eth_proto != 0x0800:
        return None

    ip_start = 14
    if len(packet) < ip_start + 20:
        return None

    ihl = (packet[ip_start] & 0x0F) * 4
    if packet[ip_start + 9] != 17:
        return None

    udp_start = ip_start + ihl
    if len(packet) < udp_start + 8:
        return None

    src = int.from_bytes(packet[udp_start : udp_start + 2], "big")
    dst = int.from_bytes(packet[udp_start + 2 : udp_start + 4], "big")
    if src != port and dst != port:
        return None

    udp_len = int.from_bytes(packet[udp_start + 4 : udp_start + 6], "big")
    payload_start = udp_start + 8
    payload_end = payload_start + max(0, udp_len - 8)
    if payload_end > len(packet):
        payload_end = len(packet)

    return packet[payload_start:payload_end]
