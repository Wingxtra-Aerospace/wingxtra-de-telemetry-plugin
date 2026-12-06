"""FlightOS extension wrapper: serves the settings page and runs the telemetry plugin with them."""

import html
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Deque, Dict, Optional
from urllib.parse import parse_qs

DATA_DIR = Path(os.environ.get("WX_DATA_DIR", "/data"))
PLUGIN_MAIN = Path(os.environ.get("WX_PLUGIN_MAIN", "/app/main.py"))
WEB_PORT = int(os.environ.get("WX_WEB_PORT", "8079"))
VERSION = os.environ.get("WX_EXTENSION_VERSION", "dev")
SETTINGS_FILE = DATA_DIR / "settings.json"
ENVIRONMENT_OVERRIDE_FILE = DATA_DIR / "environment.json"
ENDPOINTS_URL = "http://127.0.0.1/ardupilot-manager/v1.0/endpoints/"
ENDPOINT_NAME = "Wingxtra Telemetry"
MAVLINK_ENDPOINT_PORT = 14572
# Fleet answers any other drone ID with HTTP 422, which the plugin only logs as a failed send
DRONE_ID_PATTERN = re.compile(r"^[A-Z0-9_-]{3,64}$")

DEFAULT_SETTINGS: Dict[str, Any] = {
    "drone_id": "",
    "api_url": "https://wingxtra.com/fleet/api/v1/telemetry",
    "api_key": "",
}

# The FlightOS MAVLink router sends to our own endpoint, so the plugin no longer sniffs every loopback packet
FLIGHTOS_ENVIRONMENT: Dict[str, str] = {
    "SIMULATE": "false",
    "DATABUS_ENABLED": "false",
    "MAVLINK_REQUEST_ENABLED": "false",
    "MAVLINK_ENDPOINT_ENABLED": "true",
    "MAVLINK_ENDPOINT_PORT": str(MAVLINK_ENDPOINT_PORT),
    "MAVLINK_SNIFF_POLL_TIMEOUT_SECONDS": "0.2",
    "MAVLINK_STATE_TTL_SECONDS": "12",
}


def load_settings() -> Dict[str, Any]:
    settings = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.exists():
        settings.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    return settings


def save_settings(settings: Dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = SETTINGS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(SETTINGS_FILE)


def is_configured(settings: Dict[str, Any]) -> bool:
    return all(str(settings.get(key, "")).strip() for key in ("drone_id", "api_url", "api_key"))


def plugin_environment(settings: Dict[str, Any]) -> Dict[str, str]:
    environment = dict(FLIGHTOS_ENVIRONMENT)
    if ENVIRONMENT_OVERRIDE_FILE.exists():
        overrides = json.loads(ENVIRONMENT_OVERRIDE_FILE.read_text(encoding="utf-8"))
        environment.update({str(key): str(value) for key, value in overrides.items()})
    environment.update({"DRONE_ID": settings["drone_id"], "API_URL": settings["api_url"], "API_KEY": settings["api_key"]})
    return environment


class Plugin:
    def __init__(self) -> None:
        self.process: Optional[subprocess.Popen[bytes]] = None
        self.environment: Dict[str, str] = {}
        self.log: Deque[str] = deque(maxlen=200)
        self.restarts = 0
        self.started_at = 0.0
        self.wanted = False
        self.lock = threading.Lock()

    def start(self, environment: Dict[str, str]) -> None:
        with self.lock:
            self.wanted = True
            self.environment = environment
            if self.process is not None and self.process.poll() is None:
                return
            self.process = subprocess.Popen(  # pylint: disable=consider-using-with
                [sys.executable, "-u", str(PLUGIN_MAIN)],
                cwd=str(PLUGIN_MAIN.parent),
                env={**os.environ, **environment},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            self.started_at = time.monotonic()
            threading.Thread(target=self._read_output, args=(self.process,), daemon=True).start()

    def _read_output(self, process: "subprocess.Popen[bytes]") -> None:
        assert process.stdout is not None
        for raw in process.stdout:
            line = raw.decode(errors="replace").rstrip()
            self.log.append(line)
            print(line, flush=True)

    def stop(self) -> None:
        with self.lock:
            self.wanted = False
            process, self.process = self.process, None
        if process is not None and process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()

    def supervise(self) -> None:
        with self.lock:
            exited = self.wanted and self.process is not None and self.process.poll() is not None
        if exited:
            # Back off when the plugin keeps crashing right after start
            if time.monotonic() - self.started_at < 10:
                time.sleep(5)
            self.restarts += 1
            self.log.append(f"--- restarting (exit code {self.process.returncode if self.process else '?'}) ---")
            self.start(self.environment)

    def status(self) -> str:
        if not self.wanted:
            return "stopped"
        if self.process is not None and self.process.poll() is None:
            return "running"
        return "restarting"


PLUGIN = Plugin()
APPLY_LOCK = threading.Lock()


def register_mavlink_endpoint(port: int) -> str:
    try:
        with urllib.request.urlopen(ENDPOINTS_URL, timeout=10) as response:
            endpoints = json.load(response)
        existing = next((endpoint for endpoint in endpoints if endpoint["name"] == ENDPOINT_NAME), None)
        wanted = {
            "name": ENDPOINT_NAME,
            "owner": "wingxtra.telemetry",
            "connection_type": "udpout",
            "place": "127.0.0.1",
            "argument": port,
            "persistent": True,
            "protected": False,
            "enabled": True,
            "overwrite_settings": False,
        }
        if existing is not None:
            if all(existing.get(key) == wanted[key] for key in ("connection_type", "place", "argument", "enabled")):
                return "ok"
            method = "PUT"
        else:
            method = "POST"
        request = urllib.request.Request(
            ENDPOINTS_URL,
            data=json.dumps([wanted]).encode(),
            headers={"Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(request, timeout=10):
            return "ok"
    except Exception as error:  # pylint: disable=broad-except
        return f"failed: {error}"


ENDPOINT_STATUS = {"value": "not registered"}


def apply() -> None:
    with APPLY_LOCK:
        settings = load_settings()
        PLUGIN.stop()
        if is_configured(settings):
            ENDPOINT_STATUS["value"] = register_mavlink_endpoint(MAVLINK_ENDPOINT_PORT)
            PLUGIN.start(plugin_environment(settings))


def supervise_forever() -> None:
    apply()
    while True:
        PLUGIN.supervise()
        time.sleep(1)


PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Wingxtra Telemetry</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{font-family:system-ui,sans-serif;margin:0;background:#0f1720;color:#e6edf3}}
main{{max-width:760px;margin:0 auto;padding:24px}}
h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:16px;margin:28px 0 10px}}
p.sub{{color:#8b98a5;margin:0 0 20px}}
label{{display:block;margin:12px 0 4px;color:#c9d4df;font-size:14px}}
input[type=text],input[type=password]{{width:100%;box-sizing:border-box;padding:8px 10px;
border:1px solid #2d3b4a;border-radius:6px;background:#16212c;color:#e6edf3;font-size:14px}}
button{{margin-top:20px;padding:9px 18px;border:0;border-radius:6px;background:#2f81f7;color:#fff;font-size:14px;cursor:pointer}}
table{{width:100%;border-collapse:collapse;font-size:14px}} td{{padding:6px 4px;border-bottom:1px solid #22303d}}
.ok{{color:#3fb950}} .warn{{color:#d29922}} .note{{background:#16212c;border:1px solid #2d3b4a;border-radius:6px;padding:10px 12px}}
pre{{background:#0a1118;padding:10px;overflow:auto;max-height:320px;font-size:12px}}
</style></head><body><main>
<h1>Wingxtra Telemetry</h1>
<p class="sub">Sends this drone's MAVLink telemetry to Wingxtra Fleet &middot; extension {version}</p>
{message}
<h2>Status</h2><table><tr><td>Telemetry sender</td><td class="{status_css}">{status}{restarts}</td></tr>
<tr><td>MAVLink endpoint (UDP 127.0.0.1:{mavlink_port})</td><td>{endpoint_status}</td></tr></table>
<h2>Fleet</h2>
<form method="post" action="save">
<label>Drone ID (capital letters, digits, - and _)</label>
<input type="text" name="drone_id" value="{drone_id}" placeholder="WX-DRN-001">
<label>Telemetry API URL</label><input type="text" name="api_url" value="{api_url}">
<label>API key {api_key_note}</label>
<input type="password" name="api_key" value="" placeholder="{api_key_placeholder}" autocomplete="new-password">
<button type="submit">Save and restart</button>
</form>
<h2>Log</h2><p class="sub">Only failed sends are logged.</p><pre>{log}</pre>
</main></body></html>"""


def render_page(message: str = "", form: Optional[Dict[str, str]] = None) -> bytes:
    settings = {**load_settings(), **(form or {})}
    if not is_configured(settings) and not message:
        message = '<p class="note warn">Enter the drone ID, API URL and API key to start sending telemetry.</p>'
    state = PLUGIN.status()
    has_key = bool(settings["api_key"])
    return PAGE.format(
        version=html.escape(VERSION),
        message=message,
        status=html.escape(state),
        status_css="ok" if state == "running" else "warn",
        restarts=f" &middot; {PLUGIN.restarts} restarts" if PLUGIN.restarts else "",
        drone_id=html.escape(settings["drone_id"], quote=True),
        api_url=html.escape(settings["api_url"], quote=True),
        api_key_note="(saved; leave empty to keep it)" if has_key else "",
        api_key_placeholder="••••••••" if has_key else "",
        mavlink_port=MAVLINK_ENDPOINT_PORT,
        endpoint_status=html.escape(ENDPOINT_STATUS["value"]),
        log=html.escape("\n".join(PLUGIN.log)),
    ).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # pylint: disable=redefined-builtin
        return

    def _send(self, body: bytes, content_type: str = "text/html; charset=utf-8", code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # pylint: disable=invalid-name
        path = self.path.split("?")[0]
        if path == "/health":
            self._send(b'{"alive":true}', "application/json")
        elif path == "/register_service":
            service = {
                "name": "Wingxtra Telemetry",
                "description": "Sends DroneEngage telemetry to Wingxtra Fleet",
                "icon": "mdi-map-marker-radius",
                "company": "Wingxtra Aerospace",
                "version": VERSION,
                "webpage": "https://github.com/Wingxtra-Aerospace/wingxtra-de-telemetry-plugin",
                "api": "",
            }
            self._send(json.dumps(service).encode(), "application/json")
        elif path in ("/", "/index.html"):
            self._send(render_page())
        else:
            self._send(b"not found", "text/plain", 404)

    def do_POST(self) -> None:  # pylint: disable=invalid-name
        if self.path.split("?")[0].rstrip("/").split("/")[-1] != "save":
            self._send(b"not found", "text/plain", 404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        form = {key: values[0] for key, values in parse_qs(self.rfile.read(length).decode()).items()}
        entered = {key: form.get(key, "").strip() for key in ("drone_id", "api_url")}
        if entered["drone_id"] and not DRONE_ID_PATTERN.match(entered["drone_id"]):
            message = (
                '<p class="note warn">Not saved: Wingxtra Fleet only accepts drone IDs of 3 to 64 capital letters, '
                f"digits, - and _, for example {html.escape(entered['drone_id'].upper())}.</p>"
            )
            self._send(render_page(message, entered))
            return
        settings = {**load_settings(), **entered}
        if form.get("api_key", "").strip():
            settings["api_key"] = form["api_key"].strip()
        save_settings(settings)
        threading.Thread(target=apply, daemon=True).start()
        self._send(render_page('<p class="note ok">Saved. The telemetry sender is restarting.</p>'))


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=supervise_forever, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", WEB_PORT), Handler)

    def shutdown(*_args: Any) -> None:
        PLUGIN.stop()
        os._exit(0)  # pylint: disable=protected-access

    signal.signal(signal.SIGTERM, shutdown)
    server.serve_forever()


if __name__ == "__main__":
    main()
