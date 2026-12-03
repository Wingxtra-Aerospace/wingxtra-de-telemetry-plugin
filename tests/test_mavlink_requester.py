from __future__ import annotations

import json

from wingxtra_plugin.mavlink_requester import MavlinkStreamRequester


class _FakeSocket:
    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple[str, int]]] = []

    def sendto(self, payload: bytes, target: tuple[str, int]) -> None:
        self.sent.append((payload, target))


def test_mavlink_requester_sends_refresh_and_profile_requests() -> None:
    requester = MavlinkStreamRequester("127.0.0.1", 51000, telemetry_rate_level=3)
    requester._sock = _FakeSocket()

    requester.maybe_refresh(now_s=20.0)

    sent = requester._sock.sent
    assert len(sent) == 10
    decoded = [json.loads(payload.decode("utf-8")) for payload, _ in sent]
    assert all(target == ("127.0.0.1", 51000) for _, target in sent)
    assert decoded[0] == {"mt": 1005, "ms": {"C": 108, "Act": 1}}
    assert decoded[1] == {"mt": 1005, "ms": {"C": 108, "Act": 3}}
    assert decoded[2] == {"mt": 1005, "ms": {"C": 108, "Act": 4, "LVL": 3}}
    requested_message_ids = [message["ms"]["Act"] for message in decoded[3:]]
    assert requested_message_ids == [0, 33, 24, 74, 30, 147, 1]


def test_mavlink_requester_respects_refresh_periods() -> None:
    requester = MavlinkStreamRequester("127.0.0.1", 51000)
    requester._sock = _FakeSocket()

    requester.maybe_refresh(now_s=20.0)
    first_count = len(requester._sock.sent)

    requester.maybe_refresh(now_s=20.2)

    assert len(requester._sock.sent) == first_count
