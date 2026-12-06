import json
import os
import sys
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "flightos"))

import app  # noqa: E402


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(app, "ENVIRONMENT_OVERRIDE_FILE", tmp_path / "environment.json")
    return tmp_path


def test_settings_file_is_private():
    app.save_settings(dict(app.DEFAULT_SETTINGS, api_key="secret"))

    assert app.load_settings()["api_key"] == "secret"
    if os.name == "posix":
        assert app.SETTINGS_FILE.stat().st_mode & 0o777 == 0o600


def test_unconfigured_until_drone_and_key_are_set():
    assert not app.is_configured(app.DEFAULT_SETTINGS)
    assert app.is_configured(dict(app.DEFAULT_SETTINGS, drone_id="WX-DRN-001", api_key="k"))


def test_plugin_reads_its_router_endpoint_instead_of_sniffing():
    environment = app.plugin_environment(dict(app.DEFAULT_SETTINGS, drone_id="WX-DRN-001", api_key="k"))

    assert environment["DRONE_ID"] == "WX-DRN-001"
    assert environment["API_KEY"] == "k"
    assert environment["MAVLINK_ENDPOINT_ENABLED"] == "true"
    assert environment["MAVLINK_ENDPOINT_PORT"] == "14572"
    assert environment["DATABUS_ENABLED"] == "false"
    assert "SNIFF_MODE" not in environment and "MAVLINK_SNIFF_ENABLED" not in environment
    assert "MISSION_COMMAND_POLL_ENABLED" not in environment


class _Response:
    def __init__(self, body=b"[]"):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


def test_endpoint_is_created_then_left_alone(monkeypatch):
    requests = []
    existing = []

    def fake_urlopen(request, timeout):
        if isinstance(request, str):
            return _Response(json.dumps(existing).encode())
        requests.append((request.get_method(), json.loads(request.data)))
        existing[:] = json.loads(request.data)
        return _Response()

    monkeypatch.setattr(app.urllib.request, "urlopen", fake_urlopen)

    assert app.register_mavlink_endpoint(14572) == "ok"
    assert app.register_mavlink_endpoint(14572) == "ok"
    assert len(requests) == 1
    method, (endpoint,) = requests[0]
    assert method == "POST"
    assert (endpoint["connection_type"], endpoint["place"], endpoint["argument"]) == ("udpout", "127.0.0.1", 14572)


def test_environment_overrides_do_not_replace_settings():
    app.ENVIRONMENT_OVERRIDE_FILE.write_text(
        json.dumps({"MAVLINK_TELEMETRY_RATE_LEVEL": 2, "SEND_HZ": "1", "DRONE_ID": "other"}), encoding="utf-8"
    )
    environment = app.plugin_environment(dict(app.DEFAULT_SETTINGS, drone_id="WX-DRN-001", api_key="k"))

    assert environment["MAVLINK_TELEMETRY_RATE_LEVEL"] == "2"
    assert environment["SEND_HZ"] == "1"
    assert environment["DRONE_ID"] == "WX-DRN-001"


def post_settings(monkeypatch, **fields):
    monkeypatch.setattr(app, "apply", lambda: None)
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/save"
        data = urllib.parse.urlencode(fields).encode()
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=5) as response:
            return response.read().decode()
    finally:
        server.shutdown()
        server.server_close()


def test_drone_id_fleet_rejects_is_not_saved(monkeypatch):
    page = post_settings(monkeypatch, drone_id="WX-Spider-001", api_url="https://fleet.test/t", api_key="k")

    assert "Not saved" in page
    assert "WX-SPIDER-001" in page
    assert 'value="WX-Spider-001"' in page
    assert not app.SETTINGS_FILE.exists()


def test_valid_drone_id_is_saved(monkeypatch):
    page = post_settings(monkeypatch, drone_id="WX-SPIDER-001", api_url="https://fleet.test/t", api_key="k")

    assert "Saved." in page
    assert app.load_settings()["drone_id"] == "WX-SPIDER-001"
