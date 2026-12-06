from __future__ import annotations

import os
from dataclasses import dataclass

from .databus_lib.messages import (
    TYPE_AndruavMessage_GPS,
    TYPE_AndruavMessage_ID,
    TYPE_AndruavMessage_NAV_INFO,
    TYPE_AndruavMessage_POWER,
)


@dataclass(frozen=True)
class Config:
    drone_id: str
    api_url: str
    api_key: str
    send_hz: float = 3.0
    de_comm_host: str = "127.0.0.1"
    de_comm_port: int = 60000
    de_listen_host: str = "0.0.0.0"
    de_listen_port: int = 61233
    de_subscriptions: tuple[int, ...] = (
        TYPE_AndruavMessage_ID,
        TYPE_AndruavMessage_GPS,
        TYPE_AndruavMessage_POWER,
        TYPE_AndruavMessage_NAV_INFO,
    )
    http_timeout_seconds: float = 3.0
    offline_backoff_seconds: float = 1.0
    log_level: str = "INFO"
    simulate: bool = False
    de_module_name: str = "WX_TELEMETRY_SENDER"
    sniff_mode: bool = False
    sniff_iface: str = "lo"
    mavlink_sniff_enabled: bool = False
    mavlink_sniff_iface: str = "lo"
    mavlink_sniff_port: int = 61003
    mavlink_poll_timeout_seconds: float = 0.05
    mavlink_state_ttl_seconds: float = 12.0
    mavlink_proxy_enabled: bool = False
    mavlink_proxy_target_host: str = "127.0.0.1"
    mavlink_proxy_target_port: int = 64021
    mavlink_proxy_local_host: str = "0.0.0.0"
    mavlink_proxy_local_port: int = 15021
    mavlink_proxy_keepalive_seconds: float = 2.0
    mavlink_request_enabled: bool = False
    databus_enabled: bool = True
    mavlink_endpoint_enabled: bool = False
    mavlink_endpoint_host: str = "127.0.0.1"
    mavlink_endpoint_port: int = 14572
    mavlink_telemetry_rate_level: int = 2
    mission_command_poll_enabled: bool = False
    mission_command_pending_url: str = ""
    mission_command_result_url_template: str = ""
    mission_command_poll_seconds: float = 2.0
    mission_command_execution_mode: str = "dry_run"
    mission_command_allowed_scope: str = "sitl"
    mission_command_allowed_drones: tuple[str, ...] = ()
    mission_command_mavlink_connection: str = ""
    mission_command_timeout_seconds: float = 20.0
    mission_command_source_system: int = 255
    mission_command_pickup_only: bool = True

    @property
    def send_interval_seconds(self) -> float:
        return 1.0 / max(0.1, self.send_hz)

    @property
    def de_receive_port(self) -> int:
        """Backward-compatible alias for older naming (prefer `de_listen_port`)."""
        return self.de_listen_port

    @classmethod
    def from_env(cls) -> "Config":
        sniff_mode = _bool_env("SNIFF_MODE", False)
        return cls(
            drone_id=_required_env("DRONE_ID"),
            api_url=_required_env("API_URL"),
            api_key=_required_env("API_KEY"),
            send_hz=_float_env("SEND_HZ", 3.0),
            de_comm_host=os.getenv("DE_COMM_HOST", "127.0.0.1"),
            de_comm_port=_int_env("DE_COMM_PORT", 60000),
            de_listen_host=os.getenv("DE_LISTEN_HOST", "0.0.0.0"),
            de_listen_port=_int_env("DE_LISTEN_PORT", 61233),
            de_subscriptions=_int_csv_env(
                "DE_SUBSCRIPTIONS",
                (
                    TYPE_AndruavMessage_ID,
                    TYPE_AndruavMessage_GPS,
                    TYPE_AndruavMessage_POWER,
                    TYPE_AndruavMessage_NAV_INFO,
                ),
            ),
            http_timeout_seconds=_float_env("HTTP_TIMEOUT_SECONDS", 3.0),
            offline_backoff_seconds=_float_env("OFFLINE_BACKOFF_SECONDS", 1.0),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            simulate=_bool_env("SIMULATE", False),
            de_module_name=os.getenv("DE_MODULE_NAME", "WX_TELEMETRY_SENDER"),
            sniff_mode=sniff_mode,
            sniff_iface=os.getenv("SNIFF_IFACE", "lo"),
            mavlink_sniff_enabled=_bool_env("MAVLINK_SNIFF_ENABLED", sniff_mode),
            mavlink_sniff_iface=os.getenv("MAVLINK_SNIFF_IFACE", os.getenv("SNIFF_IFACE", "lo")),
            mavlink_sniff_port=_int_env("MAVLINK_SNIFF_PORT", _default_mavlink_sniff_port(_int_env("DE_COMM_PORT", 60000))),
            mavlink_poll_timeout_seconds=_float_env("MAVLINK_SNIFF_POLL_TIMEOUT_SECONDS", 0.05),
            mavlink_state_ttl_seconds=_float_env("MAVLINK_STATE_TTL_SECONDS", 12.0),
            mavlink_proxy_enabled=_bool_env("MAVLINK_PROXY_ENABLED", False),
            mavlink_proxy_target_host=os.getenv("MAVLINK_PROXY_TARGET_HOST", "127.0.0.1"),
            mavlink_proxy_target_port=_int_env("MAVLINK_PROXY_TARGET_PORT", 64021),
            mavlink_proxy_local_host=os.getenv("MAVLINK_PROXY_LOCAL_HOST", "0.0.0.0"),
            mavlink_proxy_local_port=_int_env("MAVLINK_PROXY_LOCAL_PORT", 15021),
            mavlink_proxy_keepalive_seconds=_float_env("MAVLINK_PROXY_KEEPALIVE_SECONDS", 2.0),
            mavlink_request_enabled=_bool_env("MAVLINK_REQUEST_ENABLED", sniff_mode),
            databus_enabled=_bool_env("DATABUS_ENABLED", True),
            mavlink_endpoint_enabled=_bool_env("MAVLINK_ENDPOINT_ENABLED", False),
            mavlink_endpoint_host=os.getenv("MAVLINK_ENDPOINT_HOST", "127.0.0.1"),
            mavlink_endpoint_port=_int_env("MAVLINK_ENDPOINT_PORT", 14572),
            mavlink_telemetry_rate_level=_int_env("MAVLINK_TELEMETRY_RATE_LEVEL", 2),
            mission_command_poll_enabled=_bool_env("MISSION_COMMAND_POLL_ENABLED", False),
            mission_command_pending_url=os.getenv("MISSION_COMMAND_PENDING_URL", ""),
            mission_command_result_url_template=os.getenv("MISSION_COMMAND_RESULT_URL_TEMPLATE", ""),
            mission_command_poll_seconds=_float_env("MISSION_COMMAND_POLL_SECONDS", 2.0),
            mission_command_execution_mode=os.getenv("MISSION_COMMAND_EXECUTION_MODE", "dry_run"),
            mission_command_allowed_scope=os.getenv("MISSION_COMMAND_ALLOWED_SCOPE", "sitl"),
            mission_command_allowed_drones=_str_csv_env("MISSION_COMMAND_ALLOWED_DRONES", ()),
            mission_command_mavlink_connection=os.getenv("MISSION_COMMAND_MAVLINK_CONNECTION", ""),
            mission_command_timeout_seconds=_float_env("MISSION_COMMAND_TIMEOUT_SECONDS", 20.0),
            mission_command_source_system=_int_env("MISSION_COMMAND_SOURCE_SYSTEM", 255),
            mission_command_pickup_only=_bool_env("MISSION_COMMAND_PICKUP_ONLY", True),
        )


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    return float(raw) if raw else default


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw else default


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int_csv_env(name: str, default: tuple[int, ...]) -> tuple[int, ...]:
    raw = os.getenv(name)
    if not raw:
        return default
    parsed = tuple(int(item.strip()) for item in raw.split(",") if item.strip())
    return parsed or default


def _str_csv_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if not raw:
        return default
    parsed = tuple(item.strip() for item in raw.split(",") if item.strip())
    return parsed or default


def _default_mavlink_sniff_port(de_comm_port: int) -> int:
    if de_comm_port == 60000:
        return 61003
    return de_comm_port + 3
