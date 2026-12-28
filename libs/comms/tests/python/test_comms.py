"""Tests for generated typed Python per-node modules."""

from __future__ import annotations

import json
import math
import os
import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[4]
_COMMS_ROOT = Path(__file__).resolve().parents[2]

sys.path.insert(0, str(_COMMS_ROOT / "python"))
_env_gen = os.environ.get("EER_COMMS_PY_GEN_DIR")
_candidates = [Path(_env_gen)] if _env_gen else []
_candidates.extend(
    [
        _REPO_ROOT / "build_comms" / "generated" / "eer_comms" / "python",
        _REPO_ROOT / "build" / "generated" / "eer_comms" / "python",
    ]
)
for _gen_dir in _candidates:
    if _gen_dir.is_dir():
        sys.path.insert(0, str(_gen_dir))
        break

import eer_comms_escboard as esc_mod  # noqa: E402
import eer_comms_frontend as fe_mod  # noqa: E402
import eer_comms_rovcore as rov_mod  # noqa: E402
from eer_comms.frame import CAN_FLAG_EXTENDED, CanFrame  # noqa: E402


class GeneratedPythonCommsTests(unittest.TestCase):
    def test_golden_vectors_exact_bytes(self) -> None:
        with open(_COMMS_ROOT / "tests" / "golden_vectors.json", "r", encoding="utf-8") as f:
            vectors = {v["message"]: v for v in json.load(f)["vectors"]}

        fe = fe_mod.CommsNode()
        rov = rov_mod.CommsNode()
        esc = esc_mod.CommsNode()

        # FRONTEND_LedControl
        vec = vectors["FRONTEND_LedControl"]
        fe.tx.FRONTEND_led_1_brightness = vec["values"]["FRONTEND_led_1_brightness"]
        fe.tx.FRONTEND_led_2_brightness = vec["values"]["FRONTEND_led_2_brightness"]
        led_frame = fe.tx_frame(fe_mod.TxMsg.FRONTEND_LED_CONTROL)
        self.assertEqual(led_frame.can_id, vec["can_id"])
        self.assertEqual(led_frame.data, bytes.fromhex(vec["payload_hex"]))
        self.assertTrue(rov.rx_frame(rov_mod.Bus.TETHER, led_frame, now_ms=100))
        self.assertEqual(rov.rx.FRONTEND_led_1_brightness, 200)
        self.assertEqual(rov.rx.FRONTEND_led_2_brightness, 42)

        # FRONTEND_PilotInput
        vec = vectors["FRONTEND_PilotInput"]
        for k, v in vec["values"].items():
            setattr(fe.tx, k, v)
        pilot_frame = fe.tx_frame(fe_mod.TxMsg.FRONTEND_PILOT_INPUT)
        self.assertEqual(pilot_frame.can_id, vec["can_id"])
        self.assertEqual(pilot_frame.data, bytes.fromhex(vec["payload_hex"]))
        self.assertTrue(rov.rx_frame(rov_mod.Bus.TETHER, pilot_frame, now_ms=100))
        for k, v in vec["values"].items():
            self.assertAlmostEqual(getattr(rov.rx, k), v, places=4)

        # ROVCORE_PowerTelemetry
        vec = vectors["ROVCORE_PowerTelemetry"]
        for k, v in vec["values"].items():
            setattr(rov.tx, k, v)
        pwr_frame = rov.tx_frame(rov_mod.TxMsg.ROVCORE_POWER_TELEMETRY)
        self.assertEqual(pwr_frame.can_id, vec["can_id"])
        self.assertEqual(pwr_frame.data, bytes.fromhex(vec["payload_hex"]))
        self.assertTrue(fe.rx_frame(fe_mod.Bus.TETHER, pwr_frame, now_ms=100))
        for k, v in vec["values"].items():
            self.assertAlmostEqual(getattr(fe.rx, k), v, places=4)

        # ESCBOARD_EscTelemetry
        vec = vectors["ESCBOARD_EscTelemetry"]
        esc.tx.ESCBOARD_rpm = vec["values"]["ESCBOARD_rpm"]
        esc_frame = esc.tx_frame(esc_mod.TxMsg.ESCBOARD_ESC_TELEMETRY)
        self.assertEqual(esc_frame.can_id, vec["can_id"])
        self.assertEqual(esc_frame.data, bytes.fromhex(vec["payload_hex"]))
        self.assertTrue(rov.rx_frame(rov_mod.Bus.INTERNALCAN, esc_frame, now_ms=100))
        self.assertEqual(rov.rx.ESCBOARD_rpm, -2500)
        self.assertTrue(fe.rx_frame(fe_mod.Bus.TETHER, esc_frame, now_ms=100))
        self.assertEqual(fe.rx.ESCBOARD_rpm, -2500)

    def test_slots_reject_typos(self) -> None:
        fe = fe_mod.CommsNode()
        with self.assertRaises(AttributeError):
            fe.tx.FRONTEND_led_1_brightnes = 10  # type: ignore[attr-defined]
        with self.assertRaises(AttributeError):
            _ = fe.rx.nonexistent_signal  # type: ignore[attr-defined]

    def test_nan_and_clamp(self) -> None:
        fe = fe_mod.CommsNode()
        fe.tx.FRONTEND_pilot_surge = math.nan
        fe.tx.FRONTEND_pilot_sway = -5.0
        fe.tx.FRONTEND_pilot_heave = 5.0
        frame = fe.tx_frame(fe_mod.TxMsg.FRONTEND_PILOT_INPUT)
        self.assertEqual(frame.data[1] & 0x0F, 0)
        self.assertEqual(frame.data[1] & 0xF0, 0)
        self.assertEqual(frame.data[2], 0)
        self.assertEqual(frame.data[3], 0)
        self.assertEqual(frame.data[4], 0)
        self.assertEqual(frame.data[5], 0xFA)

    def test_e2e_crc_and_counter_checks(self) -> None:
        fe = fe_mod.CommsNode()
        rov = rov_mod.CommsNode()
        fe.tx.FRONTEND_pilot_surge = 0.25

        f0 = fe.tx_frame(fe_mod.TxMsg.FRONTEND_PILOT_INPUT)
        f1 = fe.tx_frame(fe_mod.TxMsg.FRONTEND_PILOT_INPUT)
        self.assertEqual(f0.data[1] & 0x0F, 0)
        self.assertEqual(f1.data[1] & 0x0F, 1)

        # Corrupted CRC rejected.
        bad = CanFrame(can_id=f0.can_id, data=bytes([f0.data[0] ^ 0xFF]) + f0.data[1:])
        self.assertFalse(rov.rx_frame(rov_mod.Bus.TETHER, bad, now_ms=100))
        self.assertTrue(rov.rx_mia.FRONTEND_pilot_surge)

        # Valid f0 accepted; replay of f0 (stuck counter) rejected; f1 accepted.
        self.assertTrue(rov.rx_frame(rov_mod.Bus.TETHER, f0, now_ms=100))
        self.assertFalse(rov.rx_frame(rov_mod.Bus.TETHER, f0, now_ms=120))
        self.assertTrue(rov.rx_frame(rov_mod.Bus.TETHER, f1, now_ms=120))

        # Wrap 4-bit counter all the way around 15 -> 0.
        t = 120
        for expected_ctr in list(range(2, 16)) + [0]:
            t += 20
            nxt = fe.tx_frame(fe_mod.TxMsg.FRONTEND_PILOT_INPUT)
            self.assertEqual(nxt.data[1] & 0x0F, expected_ctr)
            self.assertTrue(rov.rx_frame(rov_mod.Bus.TETHER, nxt, now_ms=t))

        # Repeated stuck counter / bad CRC must not refresh last_rx_ms; MIA trips at t + 200.
        self.assertFalse(rov.rx_frame(rov_mod.Bus.TETHER, nxt, now_ms=t + 150))
        rov.eval_mia(now_ms=t + 199)
        self.assertFalse(rov.rx_mia.FRONTEND_pilot_surge)
        rov.eval_mia(now_ms=t + 200)
        self.assertTrue(rov.rx_mia.FRONTEND_pilot_surge)

    def test_mia_src_bus_and_gateway_mask(self) -> None:
        rov = rov_mod.CommsNode()
        self.assertTrue(rov.rx_mia.ESCBOARD_rpm)
        esc_frame = CanFrame(can_id=rov_mod.MSG_ID_ESCBOARD_ESC_TELEMETRY, data=bytes.fromhex("4c1d"))

        # Must reject echoed frame on TETHER and extended 29-bit frames.
        self.assertFalse(rov.rx_frame(rov_mod.Bus.TETHER, esc_frame, now_ms=100))
        ext_frame = CanFrame(
            can_id=rov_mod.MSG_ID_ESCBOARD_ESC_TELEMETRY,
            data=bytes.fromhex("4c1d"),
            flags=CAN_FLAG_EXTENDED,
        )
        self.assertFalse(rov.rx_frame(rov_mod.Bus.INTERNALCAN, ext_frame, now_ms=100))
        self.assertTrue(rov.rx_mia.ESCBOARD_rpm)

        self.assertTrue(rov.rx_frame(rov_mod.Bus.INTERNALCAN, esc_frame, now_ms=100))
        self.assertEqual(rov.rx.ESCBOARD_rpm, -2500)
        self.assertFalse(rov.rx_mia.ESCBOARD_rpm)

        # now_ms < last_rx_ms does not falsely trip MIA.
        rov.eval_mia(now_ms=50)
        self.assertFalse(rov.rx_mia.ESCBOARD_rpm)

        rov.eval_mia(now_ms=349)
        self.assertFalse(rov.rx_mia.ESCBOARD_rpm)
        rov.eval_mia(now_ms=350)
        self.assertTrue(rov.rx_mia.ESCBOARD_rpm)
        self.assertEqual(rov.rx.ESCBOARD_rpm, -2500)

        self.assertEqual(
            rov.gateway_mask(rov_mod.Bus.INTERNALCAN, rov_mod.MSG_ID_ESCBOARD_ESC_TELEMETRY),
            1 << rov_mod.Bus.TETHER,
        )
        self.assertEqual(
            rov.gateway_mask(rov_mod.Bus.TETHER, rov_mod.MSG_ID_ESCBOARD_ESC_TELEMETRY), 0
        )
        self.assertEqual(
            rov.gateway_mask(rov_mod.Bus.INTERNALCAN, rov_mod.MSG_ID_ESCBOARD_ESC_DEBUG), 0
        )


if __name__ == "__main__":
    unittest.main()
