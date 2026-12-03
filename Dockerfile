# syntax=docker/dockerfile:1
FROM python:3.11-slim-bookworm

WORKDIR /app
COPY pyproject.toml README.md ./
COPY wingxtra_plugin/ wingxtra_plugin/
RUN pip install --no-cache-dir .
COPY main.py ./
COPY flightos/app.py /opt/flightos/app.py
ENV WX_DATA_DIR=/data WX_PLUGIN_MAIN=/app/main.py WX_WEB_PORT=8079 PYTHONUNBUFFERED=1

ARG VERSION=0.0.0
ENV WX_EXTENSION_VERSION=${VERSION}
# Host networking and NET_RAW let the plugin sniff the DroneEngage modules' UDP traffic on the host's loopback
LABEL version="${VERSION}" \
      type="device-integration" \
      tags='["telemetry","fleet","cloud"]' \
      authors='[{"name":"Wingxtra Aerospace Ltd.","email":"hello@wingxtra.com"}]' \
      company='{"name":"Wingxtra Aerospace Ltd.","about":"Wingxtra Fleet telemetry for FlightOS","email":"hello@wingxtra.com"}' \
      readme="https://raw.githubusercontent.com/Wingxtra-Aerospace/wingxtra-de-telemetry-plugin/main/README.md" \
      links='{"github":"https://github.com/Wingxtra-Aerospace/wingxtra-de-telemetry-plugin"}' \
      org.opencontainers.image.title="Wingxtra Telemetry" \
      org.opencontainers.image.description="Sends DroneEngage telemetry to Wingxtra Fleet" \
      org.opencontainers.image.source="https://github.com/Wingxtra-Aerospace/wingxtra-de-telemetry-plugin" \
      permissions='{"ExposedPorts":{"8079/tcp":{}},"HostConfig":{"NetworkMode":"host","CapAdd":["NET_RAW"],"Binds":["/usr/blueos/extensions/wingxtra-telemetry:/data"],"RestartPolicy":{"Name":"unless-stopped"}}}'
EXPOSE 8079
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8079/health', timeout=2)" || exit 1
CMD ["python", "/opt/flightos/app.py"]
