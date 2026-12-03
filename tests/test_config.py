from wingxtra_plugin.config import Config
from wingxtra_plugin.databus_lib.messages import (
    TYPE_AndruavMessage_GPS,
    TYPE_AndruavMessage_ID,
    TYPE_AndruavMessage_NAV_INFO,
    TYPE_AndruavMessage_POWER,
)


def test_config_from_env_defaults(monkeypatch):
    monkeypatch.setenv("DRONE_ID", "WX-DRN-001")
    monkeypatch.setenv("API_URL", "https://example.com/api/v1/telemetry")
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.delenv("SIMULATE", raising=False)

    config = Config.from_env()

    assert config.de_comm_host == "127.0.0.1"
    assert config.de_comm_port == 60000
    assert config.de_listen_host == "0.0.0.0"
    assert config.de_listen_port == 61233
    assert config.de_receive_port == 61233
    assert config.de_module_name == "WX_TELEMETRY_SENDER"
    assert config.de_subscriptions == (
        TYPE_AndruavMessage_ID,
        TYPE_AndruavMessage_GPS,
        TYPE_AndruavMessage_POWER,
        TYPE_AndruavMessage_NAV_INFO,
    )
    assert config.simulate is False
    assert config.sniff_mode is False
    assert config.sniff_iface == "lo"
    assert config.mavlink_sniff_enabled is False
    assert config.mavlink_sniff_iface == "lo"
    assert config.mavlink_sniff_port == 61003
    assert config.mavlink_poll_timeout_seconds == 0.05
    assert config.mavlink_state_ttl_seconds == 12.0
    assert config.mavlink_proxy_enabled is False
    assert config.mavlink_proxy_target_host == "127.0.0.1"
    assert config.mavlink_proxy_target_port == 64021
    assert config.mavlink_proxy_local_host == "0.0.0.0"
    assert config.mavlink_proxy_local_port == 15021
    assert config.mavlink_proxy_keepalive_seconds == 2.0
    assert config.mavlink_request_enabled is False
    assert config.mavlink_telemetry_rate_level == 2
    assert config.mission_command_poll_enabled is False
    assert config.mission_command_execution_mode == "dry_run"
    assert config.mission_command_allowed_scope == "sitl"
    assert config.mission_command_allowed_drones == ()
    assert config.mission_command_pickup_only is True
    assert config.send_hz == 3.0


def test_config_parses_subscription_list(monkeypatch):
    monkeypatch.setenv("DRONE_ID", "WX-DRN-001")
    monkeypatch.setenv("API_URL", "https://example.com/api/v1/telemetry")
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.setenv("DE_SUBSCRIPTIONS", "1002,1003,1036")

    config = Config.from_env()

    assert config.de_subscriptions == (1002, 1003, 1036)


def test_config_parses_sniff_mode(monkeypatch):
    monkeypatch.setenv("DRONE_ID", "WX-DRN-001")
    monkeypatch.setenv("API_URL", "https://example.com/api/v1/telemetry")
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.setenv("SNIFF_MODE", "true")
    monkeypatch.setenv("SNIFF_IFACE", "eth0")

    config = Config.from_env()

    assert config.sniff_mode is True
    assert config.sniff_iface == "eth0"
    assert config.mavlink_sniff_enabled is True
    assert config.mavlink_sniff_iface == "eth0"
    assert config.mavlink_sniff_port == 61003
    assert config.mavlink_request_enabled is True


def test_config_parses_mavlink_sniff_settings(monkeypatch):
    monkeypatch.setenv("DRONE_ID", "WX-DRN-001")
    monkeypatch.setenv("API_URL", "https://example.com/api/v1/telemetry")
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.setenv("MAVLINK_SNIFF_ENABLED", "true")
    monkeypatch.setenv("MAVLINK_SNIFF_IFACE", "wlan1")
    monkeypatch.setenv("MAVLINK_SNIFF_PORT", "65000")
    monkeypatch.setenv("MAVLINK_SNIFF_POLL_TIMEOUT_SECONDS", "0.2")
    monkeypatch.setenv("MAVLINK_STATE_TTL_SECONDS", "5")

    config = Config.from_env()

    assert config.mavlink_sniff_enabled is True
    assert config.mavlink_sniff_iface == "wlan1"
    assert config.mavlink_sniff_port == 65000
    assert config.mavlink_poll_timeout_seconds == 0.2
    assert config.mavlink_state_ttl_seconds == 5.0


def test_config_parses_mavlink_request_settings(monkeypatch):
    monkeypatch.setenv("DRONE_ID", "WX-DRN-001")
    monkeypatch.setenv("API_URL", "https://example.com/api/v1/telemetry")
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.setenv("MAVLINK_REQUEST_ENABLED", "true")
    monkeypatch.setenv("MAVLINK_TELEMETRY_RATE_LEVEL", "3")

    config = Config.from_env()

    assert config.mavlink_request_enabled is True
    assert config.mavlink_telemetry_rate_level == 3


def test_config_parses_mavlink_proxy_settings(monkeypatch):
    monkeypatch.setenv("DRONE_ID", "WX-DRN-001")
    monkeypatch.setenv("API_URL", "https://example.com/api/v1/telemetry")
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.setenv("MAVLINK_PROXY_ENABLED", "true")
    monkeypatch.setenv("MAVLINK_PROXY_TARGET_HOST", "192.168.1.211")
    monkeypatch.setenv("MAVLINK_PROXY_TARGET_PORT", "64021")
    monkeypatch.setenv("MAVLINK_PROXY_LOCAL_HOST", "0.0.0.0")
    monkeypatch.setenv("MAVLINK_PROXY_LOCAL_PORT", "15021")
    monkeypatch.setenv("MAVLINK_PROXY_KEEPALIVE_SECONDS", "1.5")

    config = Config.from_env()

    assert config.mavlink_proxy_enabled is True
    assert config.mavlink_proxy_target_host == "192.168.1.211"
    assert config.mavlink_proxy_target_port == 64021
    assert config.mavlink_proxy_local_host == "0.0.0.0"
    assert config.mavlink_proxy_local_port == 15021
    assert config.mavlink_proxy_keepalive_seconds == 1.5


def test_config_parses_mission_command_settings(monkeypatch):
    monkeypatch.setenv("DRONE_ID", "WX-SITL-A1")
    monkeypatch.setenv("API_URL", "https://example.com/api/v1/telemetry")
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.setenv("MISSION_COMMAND_POLL_ENABLED", "true")
    monkeypatch.setenv("MISSION_COMMAND_PENDING_URL", "https://fleet.example/api/v1/mission-commands/pending")
    monkeypatch.setenv("MISSION_COMMAND_RESULT_URL_TEMPLATE", "https://fleet.example/api/v1/mission-commands/{intent_id}/result")
    monkeypatch.setenv("MISSION_COMMAND_POLL_SECONDS", "1.5")
    monkeypatch.setenv("MISSION_COMMAND_EXECUTION_MODE", "mavlink")
    monkeypatch.setenv("MISSION_COMMAND_ALLOWED_SCOPE", "all")
    monkeypatch.setenv("MISSION_COMMAND_ALLOWED_DRONES", "WX-SITL-A1,WX-SITL-A2")
    monkeypatch.setenv("MISSION_COMMAND_MAVLINK_CONNECTION", "udp:127.0.0.1:14550")
    monkeypatch.setenv("MISSION_COMMAND_TIMEOUT_SECONDS", "12")
    monkeypatch.setenv("MISSION_COMMAND_SOURCE_SYSTEM", "250")
    monkeypatch.setenv("MISSION_COMMAND_PICKUP_ONLY", "false")

    config = Config.from_env()

    assert config.mission_command_poll_enabled is True
    assert config.mission_command_pending_url == "https://fleet.example/api/v1/mission-commands/pending"
    assert config.mission_command_result_url_template == "https://fleet.example/api/v1/mission-commands/{intent_id}/result"
    assert config.mission_command_poll_seconds == 1.5
    assert config.mission_command_execution_mode == "mavlink"
    assert config.mission_command_allowed_scope == "all"
    assert config.mission_command_allowed_drones == ("WX-SITL-A1", "WX-SITL-A2")
    assert config.mission_command_mavlink_connection == "udp:127.0.0.1:14550"
    assert config.mission_command_timeout_seconds == 12.0
    assert config.mission_command_source_system == 250
    assert config.mission_command_pickup_only is False
