from __future__ import annotations

import argparse
import json
import socket
import time
from typing import Any

from wingxtra_plugin.sniffer import _extract_udp_payload_for_dst_port


def capture_samples(port: int, iface: str, timeout_s: float, limit: int) -> list[dict[str, Any]]:
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
    samples: list[dict[str, Any]] = []

    try:
        sock.bind((iface, 0))
        sock.settimeout(0.2)
        deadline = time.time() + timeout_s

        while time.time() < deadline and len(samples) < limit:
            try:
                packet = sock.recv(65535)
            except socket.timeout:
                continue

            payload = _extract_udp_payload_for_dst_port(packet, port)
            if payload is None:
                continue

            try:
                decoded = json.loads(payload.decode("utf-8", errors="ignore"))
            except json.JSONDecodeError:
                continue

            if isinstance(decoded, dict):
                samples.append(decoded)
    finally:
        sock.close()

    return samples


def _message_summary(message: dict[str, Any]) -> dict[str, Any]:
    cmd = message.get("ms")
    if cmd is None:
        cmd = message.get("cmd")
    keys = sorted(cmd.keys()) if isinstance(cmd, dict) else []
    return {
        "mt": message.get("mt", message.get("message_type")),
        "keys": keys,
        "message": message,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--iface", default="lo")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()

    samples = capture_samples(args.port, args.iface, args.timeout, args.limit)
    print(json.dumps([_message_summary(sample) for sample in samples], indent=2))


if __name__ == "__main__":
    main()
