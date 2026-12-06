# Wingxtra DroneEngage Telemetry Plugin

Drone-side Python service that reads telemetry from DroneEngage DataBus (or simulation mode), maps it into the Wingxtra telemetry schema, and posts updates to the Fleet API.

## FlightOS extension

On [FlightOS](https://github.com/Wingxtra-Aerospace/FlightOS), install **Wingxtra Telemetry** from the extension
store. It needs the **DroneEngage** extension running on the same drone, since it reads DroneEngage's traffic.
Then open **Wingxtra Telemetry** in the FlightOS sidebar and enter the drone ID, the telemetry API URL
(default `https://wingxtra.com/fleet/api/v1/telemetry`) and the API key. The API key is stored only on the drone,
in `/usr/blueos/extensions/wingxtra-telemetry/settings.json` (readable by root only).

The extension runs `main.py` with host networking. It adds a FlightOS MAVLink endpoint named **Wingxtra Telemetry**
(UDP client to `127.0.0.1:14572`) and reads only that, instead of sniffing every packet on the loopback interface.
Fleet telemetry then comes from MAVLink alone, without DroneEngage. To set any other variable from the list below, put
it in `/usr/blueos/extensions/wingxtra-telemetry/environment.json`, for example `{ "SEND_HZ": "1" }`, and save the
settings again. Mission command polling stays off unless it is enabled there.

Pushing a `v*` tag publishes `ghcr.io/wingxtra-aerospace/wingxtra-de-telemetry-plugin:<version>` for the store.

## Build

```bash
python -m pip wheel . -w dist --no-build-isolation
```

## Run (simulation mode)

```bash
export DRONE_ID=WX-DRN-001
export API_URL=https://yourdomain.com/api/v1/telemetry
export API_KEY=secret
export SIMULATE=true
python main.py
```

## Run (Production DroneEngage mode, Pi-local rich telemetry)

```bash
export DRONE_ID=WX-DRN-001
export API_URL=https://yourdomain.com/api/v1/telemetry
export API_KEY=secret
export SIMULATE=false
export SNIFF_MODE=true
export SNIFF_IFACE=lo
export DE_COMM_PORT=60000
export MAVLINK_SNIFF_ENABLED=true
export MAVLINK_SNIFF_IFACE=wlan0
export MAVLINK_SNIFF_PORT=64020
export MAVLINK_REQUEST_ENABLED=true
export MAVLINK_TELEMETRY_RATE_LEVEL=2
python main.py
```

## Run with SITL command polling enabled

This keeps the Pi private: the plugin polls Fleet for commands assigned to its own `DRONE_ID`, executes them locally over MAVLink, and reports the result back to Fleet.

```bash
export DRONE_ID=WX-SITL-A1
export API_URL=https://wingxtra.com/fleet/api/v1/telemetry
export API_KEY=secret
export SIMULATE=false
export SNIFF_MODE=true
export MISSION_COMMAND_POLL_ENABLED=true
export MISSION_COMMAND_EXECUTION_MODE=mavlink
export MISSION_COMMAND_ALLOWED_SCOPE=sitl
export MISSION_COMMAND_ALLOWED_DRONES=WX-SITL-A1
export MISSION_COMMAND_MAVLINK_CONNECTION=udp:127.0.0.1:14550
python main.py
```

Notes:
- DataBus library code is vendored under `wingxtra_plugin/databus_lib/` so the plugin is self-contained.
- `SNIFF_MODE` is opt-in. When enabled, the plugin does not bind communicator port `60000`; it sniffs UDP traffic for that destination port instead.
- The runtime accepts raw DroneEngage packets with `mt == 9102` and maps `la` / `ln` from 1e7-scaled integers.
- Before GPS is available, any valid DroneEngage message is sent as a presence heartbeat so Fleet can show the aircraft online immediately without faking a position.
- For production, the Pi should sniff rich MAVLink locally on `wlan0:64020`. That path provides battery, speed, and altitude without depending on the laptop or browser bridge.
- `MAVLINK_REQUEST_ENABLED=true` asks DroneEngage for the richer MAVLink stream so the plugin can merge battery and groundspeed into outgoing telemetry.
- `MAVLINK_PROXY_ENABLED` is a fallback/debug path only. It is not the recommended production setup.
- `MAVLINK_ENDPOINT_ENABLED=true` reads MAVLink from a router endpoint sending to `MAVLINK_ENDPOINT_PORT` (default 14572). With `DATABUS_ENABLED=false` the plugin builds its telemetry from that MAVLink alone; this is what FlightOS uses.
- API authentication uses `X-API-Key: <API_KEY>`.
- Mapper normalizes common position key variants and only emits `position` once valid latitude/longitude are available (avoids fake 0,0 coordinates).
- Mission command polling is disabled by default. When enabled, the default safety scope is SITL-only and pickup-only, so the first automated leg flies to the vendor pickup point and waits instead of continuing to the customer before handover.

## Environment variables

Required:
- `DRONE_ID`
- `API_URL`
- `API_KEY`

Optional:
- `SEND_HZ` (default: `3`)
- `DE_COMM_HOST` (default: `127.0.0.1`)
- `DE_COMM_PORT` (default: `60000`)
- `DE_LISTEN_HOST` (default: `0.0.0.0`)
- `DE_LISTEN_PORT` (default: `61233`)
- `DE_MODULE_NAME` (default: `WX_TELEMETRY_SENDER`)
- `DE_SUBSCRIPTIONS` (default: `1002,1003,1036`)
- `SNIFF_MODE` (default: `false`)
- `SNIFF_IFACE` (default: `lo`)
- `MAVLINK_SNIFF_ENABLED` (default: `false`, or `true` when `SNIFF_MODE=true`)
- `MAVLINK_SNIFF_IFACE` (default: `wlan0`)
- `MAVLINK_SNIFF_PORT` (default: `64020`)
- `MAVLINK_SNIFF_POLL_TIMEOUT_SECONDS` (default: `0.05`)
- `MAVLINK_REQUEST_ENABLED` (default: `false`, or `true` when `SNIFF_MODE=true`)
- `MAVLINK_TELEMETRY_RATE_LEVEL` (default: `2`)
- `MAVLINK_PROXY_ENABLED` (default: `false`)
- `MAVLINK_PROXY_TARGET_HOST` (default: `127.0.0.1`)
- `MAVLINK_PROXY_TARGET_PORT` (default: `64021`)
- `MAVLINK_PROXY_LOCAL_HOST` (default: `0.0.0.0`)
- `MAVLINK_PROXY_LOCAL_PORT` (default: `15021`)
- `MAVLINK_PROXY_KEEPALIVE_SECONDS` (default: `2`)
- `MISSION_COMMAND_POLL_ENABLED` (default: `false`)
- `MISSION_COMMAND_PENDING_URL` (default: derived from `API_URL` as `/mission-commands/pending`)
- `MISSION_COMMAND_RESULT_URL_TEMPLATE` (default: derived from `API_URL` as `/mission-commands/{intent_id}/result`)
- `MISSION_COMMAND_POLL_SECONDS` (default: `2`)
- `MISSION_COMMAND_EXECUTION_MODE` (default: `dry_run`; use `mavlink` for real SITL execution)
- `MISSION_COMMAND_ALLOWED_SCOPE` (default: `sitl`)
- `MISSION_COMMAND_ALLOWED_DRONES` (default: empty; optional comma-separated allow-list)
- `MISSION_COMMAND_MAVLINK_CONNECTION` (for example `udp:127.0.0.1:14550`)
- `MISSION_COMMAND_TIMEOUT_SECONDS` (default: `20`)
- `MISSION_COMMAND_SOURCE_SYSTEM` (default: `255`)
- `MISSION_COMMAND_PICKUP_ONLY` (default: `true`)
- `HTTP_TIMEOUT_SECONDS` (default: `3`)
- `OFFLINE_BACKOFF_SECONDS` (default: `1`)
- `LOG_LEVEL` (default: `INFO`)
- `SIMULATE` (default: `false`)

## Tests

```bash
python -m pytest
```
