from __future__ import annotations

import http.client
import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from wingxtra_plugin.sender import TelemetrySender, send_loop


class _Done(Exception):
    pass


def _response(status=200, will_close=False):
    response = MagicMock()
    response.status = status
    response.reason = "OK" if status < 400 else "Unprocessable Entity"
    response.will_close = will_close
    return response


def test_sender_uses_x_api_key_header() -> None:
    payload = {"schema_version": 1, "drone_id": "WX-DRN-001"}

    with patch("wingxtra_plugin.sender.http.client.HTTPSConnection") as connection_class:
        connection_class.return_value.getresponse.return_value = _response()
        sender = TelemetrySender("https://example.com/api/v1/telemetry", "top-secret")
        sender.send(payload)

    method, path = connection_class.return_value.request.call_args.args
    kwargs = connection_class.return_value.request.call_args.kwargs
    assert (method, path) == ("POST", "/api/v1/telemetry")
    assert kwargs["headers"]["X-API-Key"] == "top-secret"
    assert "Authorization" not in kwargs["headers"]
    assert json.loads(kwargs["body"].decode("utf-8")) == payload


def test_sender_reuses_one_connection_and_reconnects_after_server_close() -> None:
    with patch("wingxtra_plugin.sender.http.client.HTTPSConnection") as connection_class:
        connection = connection_class.return_value
        connection.getresponse.side_effect = [_response(), http.client.RemoteDisconnected("closed"), _response()]
        sender = TelemetrySender("https://example.com/api/v1/telemetry", "k")
        sender.send({"seq": 1})
        sender.send({"seq": 2})

    assert connection_class.call_count == 2
    assert connection.request.call_count == 3


def test_sender_raises_http_errors_with_their_status() -> None:
    with patch("wingxtra_plugin.sender.http.client.HTTPSConnection") as connection_class:
        connection_class.return_value.getresponse.return_value = _response(422)
        sender = TelemetrySender("https://example.com/api/v1/telemetry", "k")
        with pytest.raises(urllib.error.HTTPError) as raised:
            sender.send({"seq": 1})

    assert raised.value.code == 422


def test_send_loop_sends_latest_payload_after_failure(monkeypatch) -> None:
    payloads = [{"seq": 1}, {"seq": 2}]
    sent: list[dict] = []

    def get_payload() -> dict:
        return payloads.pop(0)

    class FakeSender:
        def send(self, payload: dict) -> None:
            sent.append(payload)
            if payload["seq"] == 1:
                raise RuntimeError("offline")

    sleep_calls = {"count": 0}

    def fake_sleep(_seconds: float) -> None:
        sleep_calls["count"] += 1
        if sleep_calls["count"] >= 2:
            raise _Done()

    monkeypatch.setattr("wingxtra_plugin.sender.time.sleep", fake_sleep)

    with pytest.raises(_Done):
        send_loop(
            get_payload=get_payload,
            sender=FakeSender(),
            send_interval_seconds=0.1,
            offline_backoff_seconds=0.1,
        )

    assert sent == [{"seq": 1}, {"seq": 2}]
