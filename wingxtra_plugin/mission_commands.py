from __future__ import annotations

import json
import logging
import socket
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib import error, parse, request

_TRANSIENT_HTTP_STATUS_CODES = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class MissionCommandExecutionResult:
    ok: bool
    detail: str
    provider: str
    response_status: int | None = None


class MissionCommandExecutor:
    def __init__(
        self,
        *,
        drone_id: str,
        execution_mode: str = "dry_run",
        allowed_scope: str = "sitl",
        allowed_drones: tuple[str, ...] = (),
        mavlink_connection: str = "",
        timeout_seconds: float = 20.0,
        source_system: int = 255,
        pickup_only: bool = True,
    ) -> None:
        self.drone_id = drone_id
        self.execution_mode = execution_mode.strip().lower() or "dry_run"
        self.allowed_scope = allowed_scope.strip().lower() or "sitl"
        self.allowed_drones = allowed_drones
        self.mavlink_connection = mavlink_connection.strip()
        self.timeout_seconds = timeout_seconds
        self.source_system = source_system
        self.pickup_only = pickup_only
        self._logger = logging.getLogger(__name__)

    def execute(self, item: dict[str, Any]) -> MissionCommandExecutionResult:
        target_drone_id = str(item.get("drone_id") or "")
        if target_drone_id != self.drone_id:
            return MissionCommandExecutionResult(
                ok=False,
                detail=f"Command targets {target_drone_id or 'unknown drone'}, but this bridge is {self.drone_id}.",
                provider="mission-command-bridge",
            )
        if not self._is_allowed(target_drone_id):
            return MissionCommandExecutionResult(
                ok=False,
                detail=f"Drone {target_drone_id} is outside this command bridge safety scope.",
                provider="mission-command-bridge",
            )
        sequence = item.get("sequence")
        if not isinstance(sequence, list) or not sequence:
            return MissionCommandExecutionResult(
                ok=False,
                detail="Mission command queue item has no executable sequence.",
                provider="mission-command-bridge",
            )

        if self.execution_mode != "mavlink":
            return MissionCommandExecutionResult(
                ok=True,
                detail=f"Dry-run accepted {len(sequence)} command step(s) for {target_drone_id}.",
                provider="mission-command-bridge:dry-run",
                response_status=202,
            )

        if not self.mavlink_connection:
            return MissionCommandExecutionResult(
                ok=False,
                detail="MISSION_COMMAND_MAVLINK_CONNECTION is required when execution mode is mavlink.",
                provider="mission-command-bridge:mavlink",
            )

        try:
            self._execute_mavlink_sequence(item)
        except Exception as exc:  # intentionally broad; a failed command must be reported to Fleet
            return MissionCommandExecutionResult(
                ok=False,
                detail=f"MAVLink command execution failed: {exc}",
                provider="mission-command-bridge:mavlink",
            )

        return MissionCommandExecutionResult(
            ok=True,
            detail=f"MAVLink launch sequence sent to {target_drone_id}.",
            provider="mission-command-bridge:mavlink",
            response_status=202,
        )

    def _is_allowed(self, drone_id: str) -> bool:
        if self.allowed_drones:
            return drone_id in self.allowed_drones
        if self.allowed_scope == "all":
            return True
        if self.allowed_scope == "sitl":
            return "SITL" in drone_id.upper()
        return False

    def _execute_mavlink_sequence(self, item: dict[str, Any]) -> None:
        from pymavlink import mavutil

        master = self._connect_master(mavutil)
        try:
            sequence = item["sequence"]
            for step in sequence:
                command = str(step.get("command") or "").upper()
                if command == "UPLOAD_MISSION":
                    mission = step.get("mission") if isinstance(step.get("mission"), dict) else {}
                    self._upload_mission(master, item, mission, sequence)
                elif command == "SET_MODE":
                    self._set_mode(master, str(step.get("mode") or ""))
                elif command == "ARM":
                    self._arm(master, bool(step.get("armed", True)))
                elif command == "TAKEOFF":
                    self._takeoff(master, float(step.get("altitude_m") or 80.0))
                elif command == "START_MISSION":
                    self._start_mission(master)
                else:
                    raise RuntimeError(f"Unsupported command step: {command or 'unknown'}")
        finally:
            self._safe_close_master(master)

    def _connect_master(self, mavutil: Any) -> Any:
        last_exc: Exception | None = None
        for attempt in range(1, 4):
            master = mavutil.mavlink_connection(
                self.mavlink_connection,
                source_system=self.source_system,
                autoreconnect=False,
            )
            try:
                self._wait_for_target_heartbeat(master, mavutil)
                if not master.target_system:
                    raise RuntimeError("No MAVLink heartbeat received from target system.")
                return master
            except Exception as exc:
                last_exc = exc
                self._safe_close_master(master)
                if attempt >= 3:
                    break
                time.sleep(min(1.5, 0.5 * attempt))
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("No MAVLink heartbeat received from target system.")

    def _wait_for_target_heartbeat(self, master: Any, mavutil: Any) -> None:
        deadline = time.monotonic() + self.timeout_seconds
        while time.monotonic() < deadline:
            self._send_gcs_heartbeat(master, mavutil)
            remaining = max(0.1, min(1.0, deadline - time.monotonic()))
            msg = master.recv_match(type="HEARTBEAT", blocking=True, timeout=remaining)
            if msg is None:
                continue
            vehicle_type = getattr(msg, "type", None)
            autopilot_type = getattr(msg, "autopilot", None)
            if autopilot_type == mavutil.mavlink.MAV_AUTOPILOT_INVALID:
                continue
            if vehicle_type == mavutil.mavlink.MAV_TYPE_GCS:
                continue
            return
        raise RuntimeError("No MAVLink heartbeat received from target system.")

    def _send_gcs_heartbeat(self, master: Any, mavutil: Any) -> None:
        try:
            master.mav.heartbeat_send(
                mavutil.mavlink.MAV_TYPE_GCS,
                mavutil.mavlink.MAV_AUTOPILOT_INVALID,
                0,
                0,
                0,
            )
        except Exception:
            return

    def _safe_close_master(self, master: Any) -> None:
        try:
            close = getattr(master, "close", None)
            if callable(close):
                close()
        except Exception:
            pass
        try:
            port = getattr(master, "port", None)
            close = getattr(port, "close", None)
            if callable(close):
                close()
        except Exception:
            pass

    def _upload_mission(
        self,
        master: Any,
        item: dict[str, Any],
        mission: dict[str, Any],
        sequence: list[dict[str, Any]],
    ) -> None:
        from pymavlink import mavutil

        current_lat, current_lng = self._current_position(master)
        items = _build_upload_mission_items(
            mavutil,
            master,
            item=item,
            mission=mission,
            sequence=sequence,
            current_lat=current_lat,
            current_lng=current_lng,
            pickup_only=self.pickup_only,
        )
        self._logger.info(
            "Uploading %s mission item(s) for %s on %s: %s",
            len(items),
            str(item.get("mission_leg") or mission.get("mission_leg") or "PICKUP").upper(),
            self.drone_id,
            _summarize_mission_item_types(items),
        )

        master.mav.mission_clear_all_send(master.target_system, master.target_component)
        time.sleep(0.3)
        master.mav.mission_count_send(master.target_system, master.target_component, len(items))
        requested: set[int] = set()
        deadline = time.monotonic() + self.timeout_seconds
        while len(requested) < len(items):
            remaining = max(0.1, deadline - time.monotonic())
            msg = master.recv_match(type=["MISSION_REQUEST_INT", "MISSION_REQUEST"], blocking=True, timeout=remaining)
            if msg is None:
                raise RuntimeError("Timed out waiting for mission item request.")
            seq = int(getattr(msg, "seq", -1))
            if seq < 0 or seq >= len(items):
                raise RuntimeError(f"Autopilot requested invalid mission seq {seq}.")
            master.mav.send(items[seq])
            requested.add(seq)

        ack = master.recv_match(type="MISSION_ACK", blocking=True, timeout=self.timeout_seconds)
        if ack is None:
            raise RuntimeError("Timed out waiting for mission upload acknowledgement.")
        ack_type = int(getattr(ack, "type", 0))
        if ack_type != mavutil.mavlink.MAV_MISSION_ACCEPTED:
            raise RuntimeError(f"Mission upload rejected with MAVLink mission ack {ack_type}.")
        first_real_item_seq = 1 if len(items) > 1 else 0
        self._set_current_mission_item(master, first_real_item_seq)
        self._logger.info(
            "Mission upload accepted for %s with %s item(s). Current item set to seq %s.",
            self.drone_id,
            len(items),
            first_real_item_seq,
        )

    def _current_position(self, master: Any) -> tuple[float | None, float | None]:
        msg = master.recv_match(type="GLOBAL_POSITION_INT", blocking=True, timeout=3)
        if msg is None:
            return None, None
        lat = _coerce_float(getattr(msg, "lat", None))
        lon = _coerce_float(getattr(msg, "lon", None))
        if lat is None or lon is None:
            return None, None
        return lat / 1e7, lon / 1e7

    def _set_mode(self, master: Any, mode: str) -> None:
        from pymavlink import mavutil

        if not mode:
            raise RuntimeError("SET_MODE command is missing mode.")
        target_mode = mode.upper()
        mapping = master.mode_mapping()
        mode_id = mapping.get(target_mode) if mapping else None
        if mode_id is None:
            raise RuntimeError(f"Autopilot does not expose mode {mode}.")
        master.set_mode(mode_id)
        deadline = time.monotonic() + self.timeout_seconds
        while time.monotonic() < deadline:
            remaining = max(0.1, min(1.0, deadline - time.monotonic()))
            msg = master.recv_match(type="HEARTBEAT", blocking=True, timeout=remaining)
            if msg is None:
                continue
            if mavutil.mode_string_v10(msg).upper() == target_mode:
                return
        raise RuntimeError(f"Timed out waiting for vehicle mode {target_mode}.")

    def _arm(self, master: Any, armed: bool) -> None:
        from pymavlink import mavutil

        master.mav.command_long_send(
            master.target_system,
            master.target_component,
            mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM,
            0,
            1 if armed else 0,
            0,
            0,
            0,
            0,
            0,
            0,
        )
        self._wait_for_arm_result(master, armed)

    def _wait_for_arm_result(self, master: Any, armed: bool) -> None:
        from pymavlink import mavutil

        deadline = time.monotonic() + self.timeout_seconds
        last_status_text: str | None = None
        while time.monotonic() < deadline:
            remaining = max(0.1, min(1.0, deadline - time.monotonic()))
            msg = master.recv_match(type=["COMMAND_ACK", "STATUSTEXT", "HEARTBEAT"], blocking=True, timeout=remaining)
            if msg is None:
                continue
            message_type = msg.get_type()
            if message_type == "STATUSTEXT":
                text = getattr(msg, "text", None)
                if isinstance(text, str) and text.strip():
                    last_status_text = text.strip()
                continue
            if message_type == "COMMAND_ACK" and int(getattr(msg, "command", -1)) == mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM:
                result = int(getattr(msg, "result", -1))
                if result not in {
                    mavutil.mavlink.MAV_RESULT_ACCEPTED,
                    mavutil.mavlink.MAV_RESULT_IN_PROGRESS,
                }:
                    action = "Arm" if armed else "Disarm"
                    detail = f"{action} command rejected (ACK {result})"
                    if last_status_text:
                        detail = f"{detail}: {last_status_text}"
                    raise RuntimeError(detail)
                continue
            if message_type == "HEARTBEAT":
                is_armed = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
                if is_armed == armed:
                    return
        desired = "armed" if armed else "disarmed"
        if last_status_text:
            raise RuntimeError(f"Timed out waiting for vehicle to become {desired}: {last_status_text}")
        raise RuntimeError(f"Timed out waiting for vehicle to become {desired}.")

    def _set_current_mission_item(self, master: Any, seq: int) -> None:
        target_seq = max(0, int(seq))
        master.mav.mission_set_current_send(master.target_system, master.target_component, target_seq)
        deadline = time.monotonic() + self.timeout_seconds
        while time.monotonic() < deadline:
            remaining = max(0.1, min(1.0, deadline - time.monotonic()))
            msg = master.recv_match(type=["MISSION_CURRENT", "MISSION_ITEM_REACHED"], blocking=True, timeout=remaining)
            if msg is None:
                continue
            current_seq = int(getattr(msg, "seq", -1))
            if current_seq == target_seq:
                return
        raise RuntimeError(f"Timed out waiting for mission current item {target_seq}.")

    def _takeoff(self, master: Any, altitude_m: float) -> None:
        from pymavlink import mavutil

        master.mav.command_long_send(
            master.target_system,
            master.target_component,
            mavutil.mavlink.MAV_CMD_NAV_TAKEOFF,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            altitude_m,
        )
        time.sleep(0.5)

    def _start_mission(self, master: Any) -> None:
        from pymavlink import mavutil

        master.mav.command_long_send(
            master.target_system,
            master.target_component,
            mavutil.mavlink.MAV_CMD_MISSION_START,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
        )
        time.sleep(0.2)


class MissionCommandPoller:
    def __init__(
        self,
        *,
        pending_url: str,
        result_url_template: str,
        api_key: str,
        drone_id: str,
        poll_seconds: float,
        timeout_seconds: float,
        executor: MissionCommandExecutor,
    ) -> None:
        self.pending_url = pending_url
        self.result_url_template = result_url_template
        self.api_key = api_key
        self.drone_id = drone_id
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds
        self.executor = executor
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._logger = logging.getLogger(__name__)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self.run, name="mission-command-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.poll_once()
            except Exception as exc:  # intentionally broad; telemetry must keep running
                self._logger.warning("Mission command poll failed: %s", exc)
            self._stop_event.wait(self.poll_seconds)

    def poll_once(self) -> int:
        payload = self._get_pending()
        items = payload.get("items") if isinstance(payload, dict) else []
        if not isinstance(items, list):
            return 0
        processed = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            result = self.executor.execute(item)
            self._post_result(str(item.get("intent_id")), result)
            processed += 1
        return processed

    def _get_pending(self) -> dict[str, Any]:
        url = _with_query(self.pending_url, {"drone_id": self.drone_id, "limit": "1"})
        req = request.Request(url, method="GET", headers={"X-API-Key": self.api_key})
        with _urlopen_with_retry(req, timeout=self.timeout_seconds) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post_result(self, intent_id: str, result: MissionCommandExecutionResult) -> None:
        if not intent_id:
            return
        body = json.dumps(
            {
                "status": "COMMAND_SENT" if result.ok else "LAUNCH_FAILED",
                "detail": result.detail,
                "provider": result.provider,
                "response_status": result.response_status,
            }
        ).encode("utf-8")
        url = self.result_url_template.format(intent_id=parse.quote(intent_id, safe=""))
        req = request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "X-API-Key": self.api_key},
        )
        with _urlopen_with_retry(req, timeout=self.timeout_seconds) as resp:
            if getattr(resp, "status", 200) >= 400:
                raise error.HTTPError(url, resp.status, "HTTP error", hdrs=resp.headers, fp=None)


def derive_pending_url(api_url: str) -> str:
    return _replace_api_tail(api_url, "mission-commands/pending")


def derive_result_url_template(api_url: str) -> str:
    return _replace_api_tail(api_url, "mission-commands/{intent_id}/result")


def _replace_api_tail(api_url: str, tail: str) -> str:
    base = api_url.rstrip("/")
    if base.endswith("/telemetry"):
        return f"{base.rsplit('/telemetry', 1)[0]}/{tail}"
    return f"{base}/{tail}"


def _with_query(url: str, query: dict[str, str]) -> str:
    parsed = parse.urlparse(url)
    existing = dict(parse.parse_qsl(parsed.query, keep_blank_values=True))
    existing.update(query)
    return parse.urlunparse(parsed._replace(query=parse.urlencode(existing)))


def _urlopen_with_retry(req: request.Request, *, timeout: float, attempts: int = 3):
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return request.urlopen(req, timeout=timeout)
        except Exception as exc:  # intentionally broad; retry only transient classes below
            if not _is_transient_request_error(exc) or attempt >= attempts:
                raise
            last_exc = exc
            time.sleep(min(1.5, 0.35 * attempt))
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Request failed without an exception.")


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


def _build_upload_mission_items(
    mavutil: Any,
    master: Any,
    *,
    item: dict[str, Any],
    mission: dict[str, Any],
    sequence: list[dict[str, Any]],
    current_lat: float | None,
    current_lng: float | None,
    pickup_only: bool,
) -> list[Any]:
    profile_items = mission.get("mission_items")
    if isinstance(profile_items, list) and profile_items:
        items = _build_profile_mission_items(
            mavutil,
            master,
            profile_items,
            current_lat=current_lat,
            current_lng=current_lng,
        )
    else:
        items = _build_legacy_mission_items(
            mavutil,
            master,
            item=item,
            mission=mission,
            sequence=sequence,
            current_lat=current_lat,
            current_lng=current_lng,
            pickup_only=pickup_only,
        )
    return _prepend_ardupilot_home_item(
        mavutil,
        master,
        items,
        current_lat=current_lat,
        current_lng=current_lng,
    )


def _build_legacy_mission_items(
    mavutil: Any,
    master: Any,
    *,
    item: dict[str, Any],
    mission: dict[str, Any],
    sequence: list[dict[str, Any]],
    current_lat: float | None,
    current_lng: float | None,
    pickup_only: bool,
) -> list[Any]:
    mission_leg = str(item.get("mission_leg") or mission.get("mission_leg") or "PICKUP").upper()
    target_label = "dropoff" if mission_leg == "DELIVERY" else "pickup"
    pickup = mission.get("pickup") if isinstance(mission.get("pickup"), dict) else {}
    dropoff = mission.get("dropoff") if isinstance(mission.get("dropoff"), dict) else {}
    target = dropoff if mission_leg == "DELIVERY" else pickup
    target_lat = _coerce_float(target.get("lat"))
    target_lng = _coerce_float(target.get("lng", target.get("lon")))
    if target_lat is None or target_lng is None:
        raise RuntimeError(f"Mission {target_label} point is missing valid lat/lng.")

    takeoff_alt = _sequence_takeoff_altitude(sequence)
    if current_lat is None or current_lng is None:
        current_lat, current_lng = target_lat, target_lng

    start_command = (
        mavutil.mavlink.MAV_CMD_NAV_WAYPOINT
        if mission_leg == "DELIVERY"
        else mavutil.mavlink.MAV_CMD_NAV_TAKEOFF
    )
    terminal_command = (
        mavutil.mavlink.MAV_CMD_NAV_LOITER_UNLIM
        if mission_leg == "DELIVERY" or pickup_only
        else mavutil.mavlink.MAV_CMD_NAV_WAYPOINT
    )

    return [
        _mission_item_int(
            mavutil,
            master,
            seq=0,
            command=start_command,
            lat=current_lat,
            lng=current_lng,
            alt=takeoff_alt,
            current=0,
        ),
        _mission_item_int(
            mavutil,
            master,
            seq=1,
            command=mavutil.mavlink.MAV_CMD_NAV_WAYPOINT,
            lat=target_lat,
            lng=target_lng,
            alt=takeoff_alt,
        ),
        _mission_item_int(
            mavutil,
            master,
            seq=2,
            command=terminal_command,
            lat=target_lat,
            lng=target_lng,
            alt=takeoff_alt,
        ),
    ]


def _build_profile_mission_items(
    mavutil: Any,
    master: Any,
    profile_items: list[Any],
    *,
    current_lat: float | None,
    current_lng: float | None,
) -> list[Any]:
    output: list[Any] = []
    last_lat = current_lat
    last_lng = current_lng
    last_alt = 0.0
    for seq, raw in enumerate(profile_items):
        if not isinstance(raw, dict):
            raise RuntimeError(f"Mission item {seq} is not an object.")
        item_type = str(raw.get("type") or raw.get("command") or "").upper()
        lat = _coerce_float(raw.get("lat"))
        lng = _coerce_float(raw.get("lng", raw.get("lon")))
        alt = _coerce_float(raw.get("alt_m", raw.get("alt"))) or last_alt
        if lat is None:
            lat = last_lat
        if lng is None:
            lng = last_lng
        frame = _resolve_nav_frame(mavutil, raw.get("frame"))

        if item_type == "TAKEOFF":
            output.append(
                _mission_item_int(
                    mavutil,
                    master,
                    seq=seq,
                    command=mavutil.mavlink.MAV_CMD_NAV_TAKEOFF,
                    frame=frame,
                    lat=lat or 0.0,
                    lng=lng or 0.0,
                    alt=alt,
                    current=0,
                )
            )
        elif item_type == "WAYPOINT":
            lat, lng = _require_lat_lng(item_type, lat, lng)
            output.append(
                _mission_item_int(
                    mavutil,
                    master,
                    seq=seq,
                    command=mavutil.mavlink.MAV_CMD_NAV_WAYPOINT,
                    frame=frame,
                    lat=lat,
                    lng=lng,
                    alt=alt,
                    current=0,
                )
            )
        elif item_type == "LAND":
            lat, lng = _require_lat_lng(item_type, lat, lng)
            output.append(
                _mission_item_int(
                    mavutil,
                    master,
                    seq=seq,
                    command=mavutil.mavlink.MAV_CMD_NAV_LAND,
                    frame=frame,
                    lat=lat,
                    lng=lng,
                    alt=0.0,
                    current=0,
                )
            )
        elif item_type == "LOITER_UNLIM":
            lat, lng = _require_lat_lng(item_type, lat, lng)
            output.append(
                _mission_item_int(
                    mavutil,
                    master,
                    seq=seq,
                    command=mavutil.mavlink.MAV_CMD_NAV_LOITER_UNLIM,
                    frame=frame,
                    lat=lat,
                    lng=lng,
                    alt=alt,
                    current=0,
                )
            )
        elif item_type == "RTL":
            output.append(
                _mission_item_int(
                    mavutil,
                    master,
                    seq=seq,
                    command=mavutil.mavlink.MAV_CMD_NAV_RETURN_TO_LAUNCH,
                    lat=0.0,
                    lng=0.0,
                    alt=0.0,
                    current=0,
                )
            )
        elif item_type == "SET_SERVO":
            servo = _coerce_float(raw.get("servo"))
            pwm = _coerce_float(raw.get("pwm"))
            if servo is None or pwm is None:
                raise RuntimeError("SET_SERVO mission item requires servo and pwm.")
            output.append(
                _mission_item_int(
                    mavutil,
                    master,
                    seq=seq,
                    command=mavutil.mavlink.MAV_CMD_DO_SET_SERVO,
                    frame=mavutil.mavlink.MAV_FRAME_MISSION,
                    lat=0.0,
                    lng=0.0,
                    alt=0.0,
                    param1=int(servo),
                    param2=int(pwm),
                    current=0,
                )
            )
        elif item_type == "WAIT":
            seconds = max(0.0, _coerce_float(raw.get("seconds")) or 0.0)
            output.append(
                _mission_item_int(
                    mavutil,
                    master,
                    seq=seq,
                    command=mavutil.mavlink.MAV_CMD_CONDITION_DELAY,
                    frame=mavutil.mavlink.MAV_FRAME_MISSION,
                    lat=0.0,
                    lng=0.0,
                    alt=0.0,
                    param1=seconds,
                    current=0,
                )
            )
        else:
            raise RuntimeError(f"Unsupported mission item type: {item_type or 'unknown'}.")

        if item_type in {"TAKEOFF", "WAYPOINT", "LAND", "LOITER_UNLIM"}:
            last_lat = lat
            last_lng = lng
            last_alt = alt

    if not output:
        raise RuntimeError("Mission profile produced no uploadable mission items.")
    return output


def _prepend_ardupilot_home_item(
    mavutil: Any,
    master: Any,
    items: list[Any],
    *,
    current_lat: float | None,
    current_lng: float | None,
) -> list[Any]:
    if not items:
        return items

    placeholder_lat, placeholder_lng = _home_placeholder_lat_lng(items, current_lat=current_lat, current_lng=current_lng)
    placeholder = _mission_item_int(
        mavutil,
        master,
        seq=0,
        command=mavutil.mavlink.MAV_CMD_NAV_WAYPOINT,
        lat=placeholder_lat,
        lng=placeholder_lng,
        alt=0.0,
        current=0,
    )
    output = [placeholder]
    for seq, item in enumerate(items, start=1):
        output.append(
            mavutil.mavlink.MAVLink_mission_item_int_message(
                master.target_system,
                master.target_component,
                seq,
                int(getattr(item, "frame", mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT)),
                int(getattr(item, "command", mavutil.mavlink.MAV_CMD_NAV_WAYPOINT)),
                0,
                int(getattr(item, "autocontinue", 1)),
                float(getattr(item, "param1", 0.0)),
                float(getattr(item, "param2", 0.0)),
                float(getattr(item, "param3", 0.0)),
                float(getattr(item, "param4", 0.0)),
                int(getattr(item, "x", 0)),
                int(getattr(item, "y", 0)),
                float(getattr(item, "z", 0.0)),
            )
        )
    return output


def _home_placeholder_lat_lng(
    items: list[Any],
    *,
    current_lat: float | None,
    current_lng: float | None,
) -> tuple[float, float]:
    if current_lat is not None and current_lng is not None:
        return current_lat, current_lng
    for item in items:
        x = int(getattr(item, "x", 0) or 0)
        y = int(getattr(item, "y", 0) or 0)
        if x == 0 and y == 0:
            continue
        return x / 1e7, y / 1e7
    return 0.0, 0.0


def _require_lat_lng(item_type: str, lat: float | None, lng: float | None) -> tuple[float, float]:
    if lat is None or lng is None:
        raise RuntimeError(f"{item_type} mission item requires lat/lng.")
    return lat, lng


def _sequence_takeoff_altitude(sequence: list[dict[str, Any]]) -> float:
    for step in sequence:
        if str(step.get("command") or "").upper() == "TAKEOFF":
            altitude = _coerce_float(step.get("altitude_m"))
            if altitude is not None and altitude > 0:
                return altitude
    return 80.0


def _summarize_mission_item_types(items: list[Any]) -> str:
    commands: list[str] = []
    for item in items:
        command = getattr(item, "command", None)
        if command is None:
            commands.append("UNKNOWN")
            continue
        commands.append(str(command))
    return ",".join(commands)


def _resolve_nav_frame(mavutil: Any, frame: object) -> int:
    if isinstance(frame, int):
        return frame
    normalized = str(frame or "").strip().upper()
    if not normalized:
        return mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT
    frame_map = {
        "GLOBAL_RELATIVE_ALT_INT": mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
        "RELATIVE_HOME": mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
        "RELATIVE": mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
        "GLOBAL_TERRAIN_ALT_INT": mavutil.mavlink.MAV_FRAME_GLOBAL_TERRAIN_ALT_INT,
        "TERRAIN_FOLLOW": mavutil.mavlink.MAV_FRAME_GLOBAL_TERRAIN_ALT_INT,
        "TERRAIN": mavutil.mavlink.MAV_FRAME_GLOBAL_TERRAIN_ALT_INT,
        "GLOBAL_INT": mavutil.mavlink.MAV_FRAME_GLOBAL_INT,
        "ABSOLUTE": mavutil.mavlink.MAV_FRAME_GLOBAL_INT,
    }
    if normalized not in frame_map:
        raise RuntimeError(f"Unsupported mission frame: {frame}.")
    return frame_map[normalized]


def _mission_item_int(
    mavutil: Any,
    master: Any,
    *,
    seq: int,
    command: int,
    lat: float,
    lng: float,
    alt: float,
    current: int = 0,
    frame: int | None = None,
    param1: float = 0,
    param2: float = 0,
    param3: float = 0,
    param4: float = 0,
) -> Any:
    return mavutil.mavlink.MAVLink_mission_item_int_message(
        master.target_system,
        master.target_component,
        seq,
        frame if frame is not None else mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
        command,
        current,
        1,
        param1,
        param2,
        param3,
        param4,
        int(lat * 1e7),
        int(lng * 1e7),
        alt,
    )


def _coerce_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None
