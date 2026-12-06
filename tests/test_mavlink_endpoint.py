from __future__ import annotations

import socket

import pytest
from pymavlink.dialects.v20 import ardupilotmega as mavlink2

import main
from wingxtra_plugin.config import Config
from wingxtra_plugin.mavlink_endpoint import MavlinkEndpointClient, telemetry_frames


class _Done(Exception):
    pass


def _packed(message):
    return message.pack(mavlink2.MAVLink(None))


class _FakeSocket:
    def __init__(self, payloads: list[bytes]) -> None:
        self._payloads = list(payloads)

    def settimeout(self, value):
        pass

    def recvfrom(self, _size):
        if self._payloads:
            return self._payloads.pop(0), ("127.0.0.1", 40000)
        raise socket.timeout()

    def close(self):
        pass


def _flight_messages():
    position = mavlink2.MAVLink_global_position_int_message(0, 51234567, -1234567, 120000, 35000, 0, 0, 0, 9000)
    sys_status = mavlink2.MAVLink_sys_status_message(1, 2, 3, 4, 12600, 500, 87, 0, 0, 0, 0, 0, 0)
    vfr_hud = mavlink2.MAVLink_vfr_hud_message(14.2, 11.8, 92, 75, 123.4, -0.4)
    return [_packed(position), _packed(sys_status), _packed(vfr_hud)]


def test_endpoint_client_decodes_router_traffic() -> None:
    client = MavlinkEndpointClient(sock=_FakeSocket(_flight_messages()))

    payload = client.poll(0.5)

    assert payload["position"]["lat"] == pytest.approx(5.1234567)
    assert payload["battery"]["remaining_pct"] == 87
    assert payload["velocity"]["groundspeed_mps"] == pytest.approx(11.8)


def test_endpoint_client_binds_a_normal_udp_socket() -> None:
    client = MavlinkEndpointClient(port=0)
    try:
        assert client._sock is not None
        assert client._sock.type == socket.SOCK_DGRAM
    finally:
        client.close()


def test_main_sends_mavlink_only_payload_without_databus(monkeypatch) -> None:
    captured: dict[str, object] = {}
    cfg = Config(
        drone_id="WX-DRN-001",
        api_url="https://example.com/api/v1/telemetry",
        api_key="secret",
        simulate=False,
        databus_enabled=False,
        mavlink_sniff_enabled=False,
        mavlink_request_enabled=False,
        mavlink_endpoint_enabled=True,
    )
    fake = _FakeSocket(_flight_messages())

    def fail_databus(*_args, **_kwargs):
        raise AssertionError("DataBus must not start")

    def fake_send_loop(*, get_payload, sender, send_interval_seconds, offline_backoff_seconds):
        captured["payload"] = get_payload()
        raise _Done()

    monkeypatch.setattr(main.Config, "from_env", classmethod(lambda cls: cfg))
    monkeypatch.setattr(main, "DataBusClient", fail_databus)
    monkeypatch.setattr(main, "MavlinkEndpointClient", lambda **kwargs: MavlinkEndpointClient(sock=fake))
    monkeypatch.setattr(main, "send_loop", fake_send_loop)

    with pytest.raises(_Done):
        main.main()

    payload = captured["payload"]
    assert payload["drone_id"] == "WX-DRN-001"
    assert payload["position"]["lat"] == pytest.approx(5.1234567)
    assert payload["battery"]["remaining_pct"] == 87


def test_frames_the_decoder_ignores_are_dropped_before_decoding() -> None:
    attitude = _packed(mavlink2.MAVLink_attitude_message(0, 0.1, 0.2, 0.3, 0, 0, 0))
    position, sys_status, vfr_hud = _flight_messages()

    assert telemetry_frames(attitude + position + attitude + vfr_hud) == position + vfr_hud
    assert telemetry_frames(b"\x00junk" + sys_status) == sys_status
