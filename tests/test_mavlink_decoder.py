from __future__ import annotations

import pytest
from pymavlink.dialects.v20 import ardupilotmega as mavlink2

from wingxtra_plugin.mavlink_decoder import MavlinkDecoder


def _packed(message):
    return message.pack(mavlink2.MAVLink(None))


def test_mavlink_decoder_ingests_sys_status_and_vfr_hud() -> None:
    decoder = MavlinkDecoder()

    sys_status = mavlink2.MAVLink_sys_status_message(
        1,
        2,
        3,
        4,
        12000,
        500,
        82,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    vfr_hud = mavlink2.MAVLink_vfr_hud_message(14.2, 11.8, 92, 75, 123.4, -0.4)

    decoder.ingest_udp_payload(_packed(sys_status))
    payload = decoder.ingest_udp_payload(_packed(vfr_hud))

    assert payload["battery"] == {"voltage_v": 12.0, "remaining_pct": 82}
    assert payload["velocity"]["groundspeed_mps"] == pytest.approx(11.8)
    assert payload["attitude"] == {"yaw_deg": 92.0}
    assert payload["position"]["alt_m"] == pytest.approx(123.4)


def test_mavlink_decoder_ingests_global_position_int() -> None:
    decoder = MavlinkDecoder()

    message = mavlink2.MAVLink_global_position_int_message(
        1234,
        57574932,
        -2214341,
        321000,
        27800,
        540,
        -120,
        0,
        27123,
    )

    payload = decoder.ingest_udp_payload(_packed(message))

    assert payload["position"] == {"lat": 5.7574932, "lon": -0.2214341, "alt_m": 27.8}
    assert round(payload["velocity"]["groundspeed_mps"], 3) == 5.532
    assert payload["attitude"] == {"yaw_deg": 271.23}


def test_mavlink_decoder_uses_zero_relative_alt_as_valid_home_altitude() -> None:
    decoder = MavlinkDecoder()

    message = mavlink2.MAVLink_global_position_int_message(
        1234,
        57574932,
        -2214341,
        321000,
        0,
        540,
        -120,
        0,
        27123,
    )

    payload = decoder.ingest_udp_payload(_packed(message))

    assert payload["position"] == {"lat": 5.7574932, "lon": -0.2214341, "alt_m": 0.0}


def test_mavlink_decoder_ingests_heartbeat_mode_and_arm_state() -> None:
    decoder = MavlinkDecoder()

    heartbeat = mavlink2.MAVLink_heartbeat_message(
        mavlink2.MAV_TYPE_QUADROTOR,
        mavlink2.MAV_AUTOPILOT_ARDUPILOTMEGA,
        mavlink2.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | mavlink2.MAV_MODE_FLAG_SAFETY_ARMED,
        3,
        mavlink2.MAV_STATE_ACTIVE,
        3,
    )

    payload = decoder.ingest_udp_payload(_packed(heartbeat))

    assert payload["state"] == {"mode": "AUTO", "armed": True}


def test_mavlink_decoder_ignores_zero_battery_pct_at_healthy_voltage() -> None:
    decoder = MavlinkDecoder()

    sys_status = mavlink2.MAVLink_sys_status_message(
        1,
        2,
        3,
        4,
        12600,
        500,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
    )

    payload = decoder.ingest_udp_payload(_packed(sys_status))

    assert payload["battery"] == {"voltage_v": 12.6}


def test_mavlink_decoder_expires_stale_sections() -> None:
    decoder = MavlinkDecoder(state_ttl_s=0.01)

    vfr_hud = mavlink2.MAVLink_vfr_hud_message(14.2, 11.8, 92, 75, 123.4, -0.4)
    payload = decoder.ingest_udp_payload(_packed(vfr_hud))
    assert payload["velocity"]["groundspeed_mps"] == pytest.approx(11.8)

    import time

    time.sleep(0.03)
    assert decoder.current_payload() == {}
