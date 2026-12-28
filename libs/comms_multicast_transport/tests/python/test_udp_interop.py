"""Live C <-> Python integration test over a real UDP multicast socket with loopback."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

_TRANSPORT_ROOT = Path(__file__).resolve().parents[2]
_COMMS_ROOT = _TRANSPORT_ROOT.parent / "comms"
sys.path.insert(0, str(_COMMS_ROOT / "python"))
sys.path.insert(0, str(_TRANSPORT_ROOT / "python"))

_PY_GEN_DIR = os.environ.get("EER_COMMS_PY_GEN_DIR")
if _PY_GEN_DIR:
    sys.path.insert(0, _PY_GEN_DIR)

from eer_comms_multicast_transport import UdpMulticastBus  # noqa: E402


class MulticastInteropTests(unittest.TestCase):
    def test_c_frontend_and_python_rovcore_over_real_multicast_loopback(self) -> None:
        c_bin = os.environ.get("EER_UDP_INTEROP_NODE_BIN")
        if not c_bin or not _PY_GEN_DIR:
            self.skipTest("EER_UDP_INTEROP_NODE_BIN or EER_COMMS_PY_GEN_DIR not set")

        import eer_comms_rovcore as rov_mod

        group_ip = "239.255.42.99"
        port = 15433

        rov = rov_mod.CommsNode()
        with UdpMulticastBus(group_ip, port, sender_id=2, iface_ip="127.0.0.1") as bus:
            proc = subprocess.Popen(
                [c_bin, group_ip, str(port)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                got_led = False
                got_pilot = False
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and not (got_led and got_pilot):
                    frame = bus.recv()
                    if frame is None:
                        time.sleep(0.005)
                        continue
                    if rov.rx_frame(rov_mod.Bus.TETHER, frame, now_ms=100):
                        if frame.can_id == rov_mod.MSG_ID_FRONTEND_LED_CONTROL:
                            got_led = True
                        elif frame.can_id == rov_mod.MSG_ID_FRONTEND_PILOT_INPUT:
                            got_pilot = True

                self.assertTrue(got_led, "Did not receive LedControl from C node")
                self.assertTrue(got_pilot, "Did not receive PilotInput from C node")
                self.assertEqual(rov.rx.FRONTEND_led_1_brightness, 200)
                self.assertEqual(rov.rx.FRONTEND_led_2_brightness, 42)
                self.assertAlmostEqual(rov.rx.FRONTEND_pilot_surge, 0.5, places=4)
                self.assertAlmostEqual(rov.rx.FRONTEND_pilot_sway, -0.25, places=4)
                self.assertAlmostEqual(rov.rx.FRONTEND_pilot_heave, 1.0, places=4)
                self.assertAlmostEqual(rov.rx.FRONTEND_pilot_yaw, -1.0, places=4)
                self.assertAlmostEqual(rov.rx.FRONTEND_pilot_roll, 0.0, places=4)
                self.assertFalse(rov.rx_mia.FRONTEND_led_1_brightness)
                self.assertFalse(rov.rx_mia.FRONTEND_pilot_surge)

                # Reply from Python ROVCORE -> C FRONTEND with PowerTelemetry (DLC=8) + SystemStatus (enums).
                rov.tx.ROVCORE_bus_voltage = 48.25
                rov.tx.ROVCORE_bus_current = 12.34
                rov.tx.ROVCORE_depth = 3.5
                rov.tx.ROVCORE_arm_state = rov_mod.ArmState.ARMED
                rov.tx.ROVCORE_drive_mode = rov_mod.DriveMode.DEPTH_HOLD
                rov.tx.ROVCORE_fault_code = rov_mod.FaultCode.OVER_TEMP

                bus.queue(rov.tx_frame(rov_mod.TxMsg.ROVCORE_POWER_TELEMETRY))
                bus.queue(rov.tx_frame(rov_mod.TxMsg.ROVCORE_SYSTEM_STATUS))
                bus.flush()

                stdout, stderr = proc.communicate(timeout=3.0)
                self.assertEqual(proc.returncode, 0, f"C node failed:\nstdout={stdout}\nstderr={stderr}")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()


if __name__ == "__main__":
    unittest.main()
