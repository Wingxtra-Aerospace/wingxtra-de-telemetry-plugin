import json

from wingxtra_plugin.mission_commands import (
    MissionCommandExecutor,
    MissionCommandPoller,
    derive_pending_url,
    derive_result_url_template,
)


def _queue_item(drone_id="WX-SITL-A1"):
    return {
        "intent_id": "mi-001",
        "order_id": "order-001",
        "dispatch_id": "dispatch-001",
        "drone_id": drone_id,
        "sequence": [
            {"command": "UPLOAD_MISSION", "mission": {"pickup": {"lat": 5.76, "lng": -0.22}}},
            {"command": "SET_MODE", "mode": "GUIDED"},
            {"command": "ARM", "armed": True},
            {"command": "TAKEOFF", "altitude_m": 80},
            {"command": "SET_MODE", "mode": "AUTO"},
        ],
    }


def test_derives_command_urls_from_telemetry_url():
    api_url = "https://wingxtra.com/fleet/api/v1/telemetry"

    assert derive_pending_url(api_url) == "https://wingxtra.com/fleet/api/v1/mission-commands/pending"
    assert derive_result_url_template(api_url) == "https://wingxtra.com/fleet/api/v1/mission-commands/{intent_id}/result"


def test_executor_dry_run_accepts_sitl_by_default():
    executor = MissionCommandExecutor(drone_id="WX-SITL-A1")

    result = executor.execute(_queue_item())

    assert result.ok is True
    assert "Dry-run accepted" in result.detail
    assert result.provider == "mission-command-bridge:dry-run"


def test_executor_rejects_non_sitl_by_default():
    executor = MissionCommandExecutor(drone_id="WX-REAL-A1")

    result = executor.execute(_queue_item("WX-REAL-A1"))

    assert result.ok is False
    assert "outside this command bridge safety scope" in result.detail


def test_poller_reports_dry_run_success(monkeypatch):
    calls = []

    class FakeResponse:
        def __init__(self, payload, status=200):
            self.payload = payload
            self.status = status
            self.headers = {}

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

    def fake_urlopen(req, timeout):
        method = getattr(req, "method", "GET")
        calls.append((method, req.full_url, getattr(req, "data", None), timeout))
        if method == "GET":
            return FakeResponse({"items": [_queue_item()]})
        return FakeResponse({"ok": True})

    monkeypatch.setattr("wingxtra_plugin.mission_commands.request.urlopen", fake_urlopen)
    poller = MissionCommandPoller(
        pending_url="https://wingxtra.com/fleet/api/v1/mission-commands/pending",
        result_url_template="https://wingxtra.com/fleet/api/v1/mission-commands/{intent_id}/result",
        api_key="secret",
        drone_id="WX-SITL-A1",
        poll_seconds=1,
        timeout_seconds=5,
        executor=MissionCommandExecutor(drone_id="WX-SITL-A1"),
    )

    assert poller.poll_once() == 1

    assert calls[0][0] == "GET"
    assert "drone_id=WX-SITL-A1" in calls[0][1]
    assert calls[1][0] == "POST"
    assert calls[1][1].endswith("/mission-commands/mi-001/result")
    posted = json.loads(calls[1][2].decode("utf-8"))
    assert posted["status"] == "COMMAND_SENT"
    assert posted["provider"] == "mission-command-bridge:dry-run"
