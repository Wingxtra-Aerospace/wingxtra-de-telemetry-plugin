from __future__ import annotations

import logging

from wingxtra_plugin.config import Config
from wingxtra_plugin.databus_client import DataBusClient
from wingxtra_plugin.mission_commands import (
    MissionCommandExecutor,
    MissionCommandPoller,
    derive_pending_url,
    derive_result_url_template,
)
from wingxtra_plugin.mavlink_endpoint import MavlinkEndpointClient
from wingxtra_plugin.mavlink_proxy_client import MavlinkProxyClient
from wingxtra_plugin.mavlink_requester import MavlinkStreamRequester
from wingxtra_plugin.mavlink_sniffer import MavlinkSniffer
from wingxtra_plugin.sender import TelemetrySender, send_loop
from wingxtra_plugin.simulate import TelemetrySimulator
from wingxtra_plugin.telemetry_mapper import iso_utc_now, map_databus_to_payload


def _extract_cmd(message: dict) -> dict | None:
    cmd = message.get("ms")
    if cmd is None:
        cmd = message.get("cmd")
    return cmd if isinstance(cmd, dict) else None


def _coalesce(data: dict, *keys: str):
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def _coerce_float(value):
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _coerce_int(value):
    try:
        if value is None:
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _merge_preferred(existing: dict | None, fallback: dict | None) -> dict:
    merged = dict(fallback or {})
    for key, value in (existing or {}).items():
        if value is not None:
            merged[key] = value
    return merged


def _merge_sections(*sections: dict | None) -> dict:
    merged: dict = {}
    for section in sections:
        if not isinstance(section, dict):
            continue
        for key, value in section.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = {**merged[key], **value}
            else:
                merged[key] = value
    return merged


def _copy_section(payload: dict | None, key: str) -> dict:
    if not isinstance(payload, dict):
        return {}
    value = payload.get(key)
    return dict(value) if isinstance(value, dict) else {}


def _first_non_null(*values):
    for value in values:
        if value is not None:
            return value
    return None


def _normalize_mode_value(value) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    if not normalized:
        return None
    if normalized in {"MODE_0", "UNKNOWN", "None"}:
        return None
    if normalized.startswith("Mode("):
        return None
    return normalized


def _is_meaningful_position(lat: float | None, lon: float | None) -> bool:
    if lat is None or lon is None:
        return False
    if abs(lat) < 1e-6 and abs(lon) < 1e-6:
        return False
    return True


def _merge_live_sources(*sources: dict | None) -> dict:
    ordered_sources = [source for source in sources if isinstance(source, dict)]
    merged: dict = {}

    position_candidates = [_copy_section(source, "position") for source in ordered_sources]
    position_lat = _first_non_null(*(_coerce_float(section.get("lat")) for section in position_candidates))
    position_lon = _first_non_null(*(_coerce_float(section.get("lon")) for section in position_candidates))
    position_alt = _first_non_null(*(_coerce_float(section.get("alt_m")) for section in position_candidates))
    if position_lat is not None or position_lon is not None or position_alt is not None:
        merged["position"] = {}
        if position_lat is not None:
            merged["position"]["lat"] = position_lat
        if position_lon is not None:
            merged["position"]["lon"] = position_lon
        if position_alt is not None:
            merged["position"]["alt_m"] = position_alt

    velocity_candidates = [_copy_section(source, "velocity") for source in ordered_sources]
    groundspeed = _first_non_null(*(_coerce_float(section.get("groundspeed_mps")) for section in velocity_candidates))
    if groundspeed is not None:
        merged["velocity"] = {"groundspeed_mps": groundspeed}

    attitude_candidates = [_copy_section(source, "attitude") for source in ordered_sources]
    yaw_deg = _first_non_null(*(_coerce_float(section.get("yaw_deg")) for section in attitude_candidates))
    if yaw_deg is not None:
        merged["attitude"] = {"yaw_deg": yaw_deg}

    state_candidates = [_copy_section(source, "state") for source in ordered_sources]
    armed = _first_non_null(*(section.get("armed") for section in state_candidates))
    mode = _first_non_null(*(_normalize_mode_value(section.get("mode")) for section in state_candidates))
    if armed is not None or mode is not None:
        merged["state"] = {}
        if armed is not None:
            merged["state"]["armed"] = bool(armed)
        if mode is not None:
            merged["state"]["mode"] = mode

    battery_candidates = [_copy_section(source, "battery") for source in ordered_sources]
    remaining_pct = _first_non_null(*(_coerce_int(section.get("remaining_pct")) for section in battery_candidates))
    voltage_v = _first_non_null(*(_coerce_float(section.get("voltage_v")) for section in battery_candidates))
    if remaining_pct is not None or voltage_v is not None:
        merged["battery"] = {}
        if voltage_v is not None:
            merged["battery"]["voltage_v"] = voltage_v
        if remaining_pct is not None:
            merged["battery"]["remaining_pct"] = remaining_pct

    link_candidates = [_copy_section(source, "link") for source in ordered_sources]
    rssi_dbm = _first_non_null(*(_coerce_int(section.get("rssi_dbm")) for section in link_candidates))
    if rssi_dbm is not None:
        merged["link"] = {"rssi_dbm": rssi_dbm}

    mission_candidates = [_copy_section(source, "mission") for source in ordered_sources]
    current_seq = _first_non_null(*(_coerce_int(section.get("current_seq")) for section in mission_candidates))
    reached_seq = _first_non_null(*(_coerce_int(section.get("reached_seq")) for section in mission_candidates))
    total_count = _first_non_null(*(_coerce_int(section.get("total_count")) for section in mission_candidates))
    if current_seq is not None or reached_seq is not None or total_count is not None:
        merged["mission"] = {}
        if current_seq is not None:
            merged["mission"]["current_seq"] = current_seq
        if reached_seq is not None:
            merged["mission"]["reached_seq"] = reached_seq
        if total_count is not None:
            merged["mission"]["total_count"] = total_count

    return merged


def _build_payload_from_9102(drone_id: str, message: dict, supplemental: dict | None = None) -> dict | None:
    mt = message.get("mt", message.get("message_type"))
    try:
        mt_int = int(mt)
    except (TypeError, ValueError):
        return None

    if mt_int != 9102:
        return None

    ms = _extract_cmd(message)
    if ms is None:
        return None

    candidate_sections = [ms]
    for key in ("nav", "velocity", "battery", "power"):
        nested = ms.get(key)
        if isinstance(nested, dict):
            candidate_sections.append(nested)

    lat = _coalesce(ms, "la", "lat", "latitude")
    lon = _coalesce(ms, "ln", "lon", "lng", "longitude")
    ha = _coalesce(ms, "ha", "alt", "alt_m", "altitude", "z")
    yaw = _coalesce(ms, "y", "yaw", "yaw_deg", "heading")

    if lat is None or lon is None:
        return None

    groundspeed = None
    battery_remaining = None
    battery_voltage = None
    for section in candidate_sections:
        if groundspeed is None:
            groundspeed = _coalesce(section, "groundspeed", "groundspeed_mps", "speed", "gs", "spd")
        if battery_remaining is None:
            battery_remaining = _coalesce(
                section,
                "battery_remaining",
                "remaining_pct",
                "remaining",
                "battery_pct",
                "br",
            )
        if battery_voltage is None:
            battery_voltage = _coalesce(section, "voltage", "voltage_v", "vbat", "bv")

    merged: dict = dict(supplemental or {})
    current_position = dict(merged.get("position", {})) if isinstance(merged.get("position"), dict) else {}
    current_attitude = dict(merged.get("attitude", {})) if isinstance(merged.get("attitude"), dict) else {}
    current_velocity = dict(merged.get("velocity", {})) if isinstance(merged.get("velocity"), dict) else {}
    current_lat = _coerce_float(current_position.get("lat"))
    current_lon = _coerce_float(current_position.get("lon"))
    raw_altitude_m = _coerce_float(ha)
    current_altitude_m = _coerce_float(current_position.get("alt_m"))
    raw_lat = float(lat) / 1e7
    raw_lon = float(lon) / 1e7
    fallback_lat = current_lat if current_lat is not None else raw_lat
    fallback_lon = current_lon if current_lon is not None else raw_lon
    if not _is_meaningful_position(fallback_lat, fallback_lon):
        return None
    merged["position"] = {
        **current_position,
        "lat": fallback_lat,
        "lon": fallback_lon,
        "alt_m": current_altitude_m if current_altitude_m is not None else (raw_altitude_m if raw_altitude_m is not None else 0.0),
    }

    if yaw is not None:
        merged["attitude"] = {
            **current_attitude,
            "yaw_deg": _coerce_float(current_attitude.get("yaw_deg"))
            if _coerce_float(current_attitude.get("yaw_deg")) is not None
            else float(yaw),
        }
    if groundspeed is not None:
        current_groundspeed = _coerce_float(current_velocity.get("groundspeed_mps"))
        merged["velocity"] = {
            **current_velocity,
            "groundspeed_mps": current_groundspeed if current_groundspeed is not None else float(groundspeed),
        }

    battery_payload: dict = {}
    battery_remaining_i = _coerce_int(battery_remaining)
    battery_voltage_f = _coerce_float(battery_voltage)
    if battery_remaining_i is not None:
        battery_payload["remaining_pct"] = battery_remaining_i
    if battery_voltage_f is not None:
        battery_payload["voltage_v"] = battery_voltage_f
    if battery_payload:
        merged["battery"] = _merge_preferred(
            dict(merged.get("battery", {})) if isinstance(merged.get("battery"), dict) else {},
            battery_payload,
        )

    return map_databus_to_payload(drone_id, merged)


def _build_presence_payload(drone_id: str, supplemental: dict | None = None) -> dict:
    payload = map_databus_to_payload(drone_id, supplemental or {})
    position = payload.get("position")
    if isinstance(position, dict) and not _is_meaningful_position(
        _coerce_float(position.get("lat")),
        _coerce_float(position.get("lon")),
    ):
        payload.pop("position", None)
    return payload


def main() -> None:
    config = Config.from_env()
    logging.basicConfig(
        level=getattr(logging, config.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s :: %(message)s",
    )

    sender = TelemetrySender(config.api_url, config.api_key, timeout_seconds=config.http_timeout_seconds)
    mission_command_poller = None
    if config.mission_command_poll_enabled:
        pending_url = config.mission_command_pending_url or derive_pending_url(config.api_url)
        result_url_template = config.mission_command_result_url_template or derive_result_url_template(config.api_url)
        mission_command_poller = MissionCommandPoller(
            pending_url=pending_url,
            result_url_template=result_url_template,
            api_key=config.api_key,
            drone_id=config.drone_id,
            poll_seconds=config.mission_command_poll_seconds,
            timeout_seconds=config.mission_command_timeout_seconds,
            executor=MissionCommandExecutor(
                drone_id=config.drone_id,
                execution_mode=config.mission_command_execution_mode,
                allowed_scope=config.mission_command_allowed_scope,
                allowed_drones=config.mission_command_allowed_drones,
                mavlink_connection=config.mission_command_mavlink_connection,
                timeout_seconds=config.mission_command_timeout_seconds,
                source_system=config.mission_command_source_system,
                pickup_only=config.mission_command_pickup_only,
            ),
        )
        mission_command_poller.start()
        logging.getLogger(__name__).info(
            "Mission command polling enabled for %s via %s",
            config.drone_id,
            pending_url,
        )

    if config.simulate:
        sim = TelemetrySimulator()

        def get_payload() -> dict:
            return map_databus_to_payload(config.drone_id, sim.next())

    else:
        client = None
        if config.databus_enabled:
            client = DataBusClient(
                comm_host=config.de_comm_host,
                comm_port=config.de_comm_port,
                listen_host=config.de_listen_host,
                listen_port=config.de_listen_port,
                module_name=config.de_module_name,
                message_filter=list(config.de_subscriptions),
                sniff_mode=config.sniff_mode,
                sniff_iface=config.sniff_iface,
            )
        mavlink_endpoint = None
        if config.mavlink_endpoint_enabled:
            mavlink_endpoint = MavlinkEndpointClient(
                host=config.mavlink_endpoint_host,
                port=config.mavlink_endpoint_port,
                poll_timeout_s=config.mavlink_poll_timeout_seconds,
                state_ttl_s=config.mavlink_state_ttl_seconds,
            )
        mavlink = None
        if config.mavlink_sniff_enabled:
            mavlink = MavlinkSniffer(
                port=config.mavlink_sniff_port,
                iface=config.mavlink_sniff_iface,
                poll_timeout_s=config.mavlink_poll_timeout_seconds,
                state_ttl_s=config.mavlink_state_ttl_seconds,
            )
        mavlink_proxy = None
        if config.mavlink_proxy_enabled:
            mavlink_proxy = MavlinkProxyClient(
                target_host=config.mavlink_proxy_target_host,
                target_port=config.mavlink_proxy_target_port,
                local_host=config.mavlink_proxy_local_host,
                local_port=config.mavlink_proxy_local_port,
                keepalive_interval_s=config.mavlink_proxy_keepalive_seconds,
                poll_timeout_s=config.mavlink_poll_timeout_seconds,
            )
        mavlink_requester = None
        if config.mavlink_request_enabled:
            mavlink_requester = MavlinkStreamRequester(
                comm_host=config.de_comm_host,
                comm_port=config.de_comm_port,
                telemetry_rate_level=config.mavlink_telemetry_rate_level,
            )

        def get_payload() -> dict:
            while True:
                if mavlink_requester is not None:
                    mavlink_requester.maybe_refresh()
                mavlink_payload = {}
                if mavlink is not None:
                    mavlink_payload = mavlink.poll()
                mavlink_proxy_payload = {}
                if mavlink_proxy is not None:
                    mavlink_proxy_payload = mavlink_proxy.poll()
                if mavlink_endpoint is not None:
                    mavlink_payload = mavlink_endpoint.poll()
                if client is None:
                    return _build_presence_payload(
                        config.drone_id, _merge_live_sources(mavlink_proxy_payload, mavlink_payload, {})
                    )
                message = client.read_one_databus_message()
                if not isinstance(message, dict):
                    continue
                databus_payload = client.ingest_message(message)
                supplemental = _merge_live_sources(
                    mavlink_proxy_payload,
                    mavlink_payload,
                    databus_payload,
                )
                payload = _build_payload_from_9102(config.drone_id, message, supplemental=supplemental)
                if payload is not None:
                    return payload
                return _build_presence_payload(config.drone_id, supplemental)

    send_loop(
        get_payload=get_payload,
        sender=sender,
        send_interval_seconds=config.send_interval_seconds,
        offline_backoff_seconds=config.offline_backoff_seconds,
    )


if __name__ == "__main__":
    main()
