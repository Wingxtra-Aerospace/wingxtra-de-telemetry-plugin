from __future__ import annotations

import pytest

import main
from wingxtra_plugin.config import Config


class _Done(Exception):
    pass


def test_main_uses_comm_and_listen_ports_in_databus_mode(monkeypatch) -> None:
    captured: dict[str, object] = {}

    cfg = Config(
        drone_id="WX-DRN-001",
        api_url="https://example.com/api/v1/telemetry",
        api_key="secret",
        simulate=False,
        de_comm_host="127.0.0.1",
        de_comm_port=60000,
        de_listen_host="0.0.0.0",
        de_listen_port=61233,
        de_module_name="WX_TELEMETRY_SENDER",
        de_subscriptions=(1002, 1003, 1036),
        sniff_mode=False,
        sniff_iface="lo",
        mavlink_sniff_enabled=False,
        mavlink_request_enabled=False,
    )

    class FakeDataBusClient:
        def __init__(
            self,
            comm_host,
            comm_port,
            listen_host,
            listen_port,
            module_name,
            message_filter,
            sniff_mode,
            sniff_iface,
        ):
            captured["comm_host"] = comm_host
            captured["comm_port"] = comm_port
            captured["listen_host"] = listen_host
            captured["listen_port"] = listen_port
            captured["module_name"] = module_name
            captured["message_filter"] = message_filter
            captured["sniff_mode"] = sniff_mode
            captured["sniff_iface"] = sniff_iface

        def read_one_databus_message(self):
            return {"mt": 9102, "ms": {"la": 10000000, "ln": 20000000, "ha": 3}}

        def ingest_message(self, message):
            captured["ingested_message"] = message
            return {}

    def fake_send_loop(*, get_payload, sender, send_interval_seconds, offline_backoff_seconds):
        payload = get_payload()
        captured["mapped_drone_id"] = payload["drone_id"]
        raise _Done()

    monkeypatch.setattr(main.Config, "from_env", classmethod(lambda cls: cfg))
    monkeypatch.setattr(main, "DataBusClient", FakeDataBusClient)
    monkeypatch.setattr(main, "send_loop", fake_send_loop)

    with pytest.raises(_Done):
        main.main()

    assert captured["comm_host"] == "127.0.0.1"
    assert captured["comm_port"] == 60000
    assert captured["listen_host"] == "0.0.0.0"
    assert captured["listen_port"] == 61233
    assert captured["module_name"] == "WX_TELEMETRY_SENDER"
    assert captured["message_filter"] == [1002, 1003, 1036]
    assert captured["sniff_mode"] is False
    assert captured["sniff_iface"] == "lo"
    assert captured["mapped_drone_id"] == "WX-DRN-001"
    assert captured["ingested_message"]["mt"] == 9102


def test_build_payload_from_9102_maps_coordinates() -> None:
    payload = main._build_payload_from_9102(
        "WX-DRN-001",
        {"mt": 9102, "ms": {"la": 56037000, "ln": -1870000, "ha": 120.3, "y": 45}},
    )

    assert payload is not None
    assert payload["drone_id"] == "WX-DRN-001"
    assert payload["position"] == {"lat": 5.6037, "lon": -0.187, "alt_m": 120.3}
    assert payload["attitude"] == {"yaw_deg": 45.0}


def test_build_payload_from_9102_ignores_placeholder_zero_position_without_trusted_fix() -> None:
    payload = main._build_payload_from_9102(
        "WX-DRN-001",
        {"mt": 9102, "ms": {"la": 0, "ln": 0, "ha": 0}},
    )

    assert payload is None


def test_build_presence_payload_can_mark_drone_online_without_position() -> None:
    payload = main._build_presence_payload(
        "WX-DRN-001",
        {"state": {"armed": False, "mode": "INITIALIZING"}},
    )

    assert payload["drone_id"] == "WX-DRN-001"
    assert payload["state"] == {"armed": False, "mode": "INITIALIZING"}
    assert "position" not in payload


def test_build_presence_payload_removes_placeholder_position() -> None:
    payload = main._build_presence_payload(
        "WX-DRN-001",
        {
            "position": {"lat": 0, "lon": 0, "alt_m": 0},
            "battery": {"remaining_pct": 91},
        },
    )

    assert payload["battery"] == {"voltage_v": None, "remaining_pct": 91}
    assert "position" not in payload


def test_build_payload_from_9102_merges_speed_and_battery() -> None:
    payload = main._build_payload_from_9102(
        "WX-DRN-001",
        {"mt": 9102, "ms": {"la": 56037000, "ln": -1870000, "ha": 120.3, "groundspeed": 12.3, "br": 66}},
        supplemental={
            "battery": {"voltage_v": 22.2},
            "state": {"mode": "AUTO", "armed": True},
        },
    )

    assert payload is not None
    assert payload["position"] == {"lat": 5.6037, "lon": -0.187, "alt_m": 120.3}
    assert payload["velocity"] == {"groundspeed_mps": 12.3}
    assert payload["battery"] == {"voltage_v": 22.2, "remaining_pct": 66}
    assert payload["state"] == {"mode": "AUTO", "armed": True}


def test_build_payload_from_9102_preserves_stronger_supplemental_battery() -> None:
    payload = main._build_payload_from_9102(
        "WX-DRN-001",
        {"mt": 9102, "ms": {"la": 56037000, "ln": -1870000, "ha": 120.3, "br": 0}},
        supplemental={
            "battery": {"voltage_v": 12.6, "remaining_pct": 94},
        },
    )

    assert payload is not None
    assert payload["battery"] == {"voltage_v": 12.6, "remaining_pct": 94}


def test_main_merges_sniffed_state_before_returning_9102_payload(monkeypatch) -> None:
    captured: dict[str, object] = {}

    cfg = Config(
        drone_id="WX-DRN-001",
        api_url="https://example.com/api/v1/telemetry",
        api_key="secret",
        simulate=False,
        de_comm_host="127.0.0.1",
        de_comm_port=60000,
        de_listen_host="0.0.0.0",
        de_listen_port=61233,
        de_module_name="WX_TELEMETRY_SENDER",
        de_subscriptions=(1002, 1003, 1036),
        sniff_mode=True,
        sniff_iface="lo",
        mavlink_sniff_enabled=False,
        mavlink_request_enabled=False,
    )

    class FakeDataBusClient:
        def __init__(self, *args, **kwargs):
            self._messages = [
                {"mt": 1003, "ms": {"battery_remaining": 66, "voltage": 22.2}},
                {"mt": 1036, "ms": {"groundspeed": 12.3, "mode": "AUTO", "armed": True}},
                {"mt": 9102, "ms": {"la": 56037000, "ln": -1870000, "ha": 120.3}},
            ]
            self._state = {}

        def read_one_databus_message(self):
            return self._messages.pop(0)

        def ingest_message(self, message):
            mt = int(message["mt"])
            ms = message["ms"]
            if mt == 1003:
                self._state["battery"] = {"remaining_pct": ms["battery_remaining"], "voltage_v": ms["voltage"]}
            elif mt == 1036:
                self._state["velocity"] = {"groundspeed_mps": ms["groundspeed"]}
                self._state["state"] = {"mode": ms["mode"], "armed": ms["armed"]}
            return {key: dict(value) for key, value in self._state.items()}

    def fake_send_loop(*, get_payload, sender, send_interval_seconds, offline_backoff_seconds):
        captured["payloads"] = [get_payload(), get_payload(), get_payload()]
        raise _Done()

    monkeypatch.setattr(main.Config, "from_env", classmethod(lambda cls: cfg))
    monkeypatch.setattr(main, "DataBusClient", FakeDataBusClient)
    monkeypatch.setattr(main, "send_loop", fake_send_loop)

    with pytest.raises(_Done):
        main.main()

    payloads = captured["payloads"]
    assert "position" not in payloads[0]
    assert payloads[0]["battery"] == {"voltage_v": 22.2, "remaining_pct": 66}
    assert "position" not in payloads[1]
    assert payloads[1]["velocity"] == {"groundspeed_mps": 12.3}

    payload = payloads[2]
    assert payload["position"] == {"lat": 5.6037, "lon": -0.187, "alt_m": 120.3}
    assert payload["velocity"] == {"groundspeed_mps": 12.3}
    assert payload["battery"] == {"voltage_v": 22.2, "remaining_pct": 66}
    assert payload["state"] == {"mode": "AUTO", "armed": True}


def test_main_returns_presence_before_first_gps_packet(monkeypatch) -> None:
    captured: dict[str, object] = {}

    cfg = Config(
        drone_id="WX-DRN-001",
        api_url="https://example.com/api/v1/telemetry",
        api_key="secret",
        simulate=False,
        de_comm_host="127.0.0.1",
        de_comm_port=60000,
        de_listen_host="0.0.0.0",
        de_listen_port=61233,
        de_module_name="WX_TELEMETRY_SENDER",
        de_subscriptions=(1002, 1003, 1036),
        sniff_mode=True,
        sniff_iface="lo",
        mavlink_sniff_enabled=False,
        mavlink_request_enabled=False,
    )

    class FakeDataBusClient:
        def __init__(self, *args, **kwargs):
            self._messages = [{"mt": 1004, "ms": {"FM": 99, "AR": 0}}]
            self._state = {}

        def read_one_databus_message(self):
            return self._messages.pop(0)

        def ingest_message(self, message):
            self._state["state"] = {"mode": "INITIALIZING", "armed": False}
            return {key: dict(value) for key, value in self._state.items()}

    def fake_send_loop(*, get_payload, sender, send_interval_seconds, offline_backoff_seconds):
        captured["payload"] = get_payload()
        raise _Done()

    monkeypatch.setattr(main.Config, "from_env", classmethod(lambda cls: cfg))
    monkeypatch.setattr(main, "DataBusClient", FakeDataBusClient)
    monkeypatch.setattr(main, "send_loop", fake_send_loop)

    with pytest.raises(_Done):
        main.main()

    payload = captured["payload"]
    assert payload["drone_id"] == "WX-DRN-001"
    assert payload["state"] == {"armed": False, "mode": "INITIALIZING"}
    assert "position" not in payload


def test_main_merges_mavlink_state_into_9102_payload(monkeypatch) -> None:
    captured: dict[str, object] = {}

    cfg = Config(
        drone_id="WX-DRN-001",
        api_url="https://example.com/api/v1/telemetry",
        api_key="secret",
        simulate=False,
        de_comm_host="127.0.0.1",
        de_comm_port=60000,
        de_listen_host="0.0.0.0",
        de_listen_port=61233,
        de_module_name="WX_TELEMETRY_SENDER",
        de_subscriptions=(1002, 1003, 1036),
        sniff_mode=True,
        sniff_iface="lo",
        mavlink_sniff_enabled=True,
        mavlink_sniff_iface="wlan0",
        mavlink_sniff_port=64020,
        mavlink_poll_timeout_seconds=0.05,
        mavlink_request_enabled=True,
        mavlink_telemetry_rate_level=2,
    )

    class FakeDataBusClient:
        def __init__(self, *args, **kwargs):
            self._messages = [{"mt": 9102, "ms": {"la": 56037000, "ln": -1870000, "ha": 120.3}}]

        def read_one_databus_message(self):
            return self._messages.pop(0)

        def ingest_message(self, message):
            return {}

    class FakeMavlinkSniffer:
        def __init__(self, *args, **kwargs):
            captured["mavlink_kwargs"] = kwargs

        def poll(self, timeout_s=None):
            captured["mavlink_poll_timeout"] = timeout_s
            return {
                "position": {"lat": 5.7575086, "lon": -0.2214054, "alt_m": 126.7},
                "velocity": {"groundspeed_mps": 13.4},
                "battery": {"remaining_pct": 81, "voltage_v": 22.4},
                "attitude": {"yaw_deg": 90},
                "state": {"mode": "GUIDED", "armed": True},
            }

    class FakeMavlinkRequester:
        def __init__(self, *args, **kwargs):
            captured["requester_kwargs"] = kwargs

        def maybe_refresh(self):
            captured["requester_called"] = True

    def fake_send_loop(*, get_payload, sender, send_interval_seconds, offline_backoff_seconds):
        captured["payload"] = get_payload()
        raise _Done()

    monkeypatch.setattr(main.Config, "from_env", classmethod(lambda cls: cfg))
    monkeypatch.setattr(main, "DataBusClient", FakeDataBusClient)
    monkeypatch.setattr(main, "MavlinkSniffer", FakeMavlinkSniffer)
    monkeypatch.setattr(main, "MavlinkStreamRequester", FakeMavlinkRequester)
    monkeypatch.setattr(main, "send_loop", fake_send_loop)

    with pytest.raises(_Done):
        main.main()

    payload = captured["payload"]
    assert payload["position"] == {"lat": 5.7575086, "lon": -0.2214054, "alt_m": 126.7}
    assert payload["velocity"] == {"groundspeed_mps": 13.4}
    assert payload["battery"] == {"voltage_v": 22.4, "remaining_pct": 81}
    assert payload["attitude"] == {"yaw_deg": 90.0}
    assert payload["state"] == {"mode": "GUIDED", "armed": True}
    assert captured["mavlink_kwargs"] == {
        "port": 64020,
        "iface": "wlan0",
        "poll_timeout_s": 0.05,
        "state_ttl_s": 12.0,
    }
    assert captured["mavlink_poll_timeout"] is None
    assert captured["requester_kwargs"] == {
        "comm_host": "127.0.0.1",
        "comm_port": 60000,
        "telemetry_rate_level": 2,
    }
    assert captured["requester_called"] is True


def test_main_prefers_trusted_mavlink_state_over_databus_placeholder_state(monkeypatch) -> None:
    captured: dict[str, object] = {}

    cfg = Config(
        drone_id="WX-DRN-001",
        api_url="https://example.com/api/v1/telemetry",
        api_key="secret",
        simulate=False,
        de_comm_host="127.0.0.1",
        de_comm_port=60000,
        de_listen_host="0.0.0.0",
        de_listen_port=61233,
        de_module_name="WX_TELEMETRY_SENDER",
        de_subscriptions=(1002, 1003, 1036),
        sniff_mode=True,
        sniff_iface="lo",
        mavlink_sniff_enabled=True,
        mavlink_sniff_iface="wlan0",
        mavlink_sniff_port=64020,
        mavlink_poll_timeout_seconds=0.05,
        mavlink_request_enabled=False,
    )

    class FakeDataBusClient:
        def __init__(self, *args, **kwargs):
            self._messages = [{"mt": 9102, "ms": {"la": 56037000, "ln": -1870000, "ha": 120.3}}]

        def read_one_databus_message(self):
            return self._messages.pop(0)

        def ingest_message(self, message):
            return {"state": {"mode": None, "armed": False}}

    class FakeMavlinkSniffer:
        def __init__(self, *args, **kwargs):
            pass

        def poll(self, timeout_s=None):
            return {
                "position": {"lat": 5.6037, "lon": -0.187, "alt_m": 120.3},
                "state": {"mode": "AUTO", "armed": True},
            }

    def fake_send_loop(*, get_payload, sender, send_interval_seconds, offline_backoff_seconds):
        captured["payload"] = get_payload()
        raise _Done()

    monkeypatch.setattr(main.Config, "from_env", classmethod(lambda cls: cfg))
    monkeypatch.setattr(main, "DataBusClient", FakeDataBusClient)
    monkeypatch.setattr(main, "MavlinkSniffer", FakeMavlinkSniffer)
    monkeypatch.setattr(main, "send_loop", fake_send_loop)

    with pytest.raises(_Done):
        main.main()

    payload = captured["payload"]
    assert payload["state"] == {"mode": "AUTO", "armed": True}
