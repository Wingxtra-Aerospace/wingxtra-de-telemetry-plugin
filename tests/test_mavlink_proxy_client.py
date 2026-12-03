from __future__ import annotations

import socket

import pytest
from pymavlink.dialects.v20 import ardupilotmega as mavlink2

from wingxtra_plugin.mavlink_proxy_client import MavlinkProxyClient


def _packed(message):
    return message.pack(mavlink2.MAVLink(None))


class _FakeSocket:
    def __init__(self, payloads: list[bytes]) -> None:
        self._payloads = list(payloads)
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.timeout = None

    def bind(self, addr):
        self.bound = addr

    def settimeout(self, value):
        self.timeout = value

    def recvfrom(self, _size):
        if self._payloads:
            return self._payloads.pop(0), ("192.168.1.211", 64021)
        raise socket.timeout()

    def sendto(self, payload, target):
        self.sent.append((payload, target))


def test_mavlink_proxy_client_polls_and_sends_keepalive() -> None:
    sys_status = mavlink2.MAVLink_sys_status_message(
        1,
        2,
        3,
        4,
        12600,
        500,
        87,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    vfr_hud = mavlink2.MAVLink_vfr_hud_message(14.2, 11.8, 92, 75, 123.4, -0.4)
    fake = _FakeSocket([_packed(sys_status), _packed(vfr_hud)])

    client = MavlinkProxyClient(
        target_host="192.168.1.211",
        target_port=64021,
        local_host="0.0.0.0",
        local_port=15021,
        keepalive_interval_s=0.1,
        sock=fake,
    )

    payload = client.poll(0.01)

    assert fake.sent == [(b"wx", ("192.168.1.211", 64021))]
    assert payload["battery"] == {"voltage_v": 12.6, "remaining_pct": 87}
    assert payload["velocity"]["groundspeed_mps"] == pytest.approx(11.8)
    assert payload["position"]["alt_m"] == pytest.approx(123.4)
    assert payload["attitude"]["yaw_deg"] == 92.0
