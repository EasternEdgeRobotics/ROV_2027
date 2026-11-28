"""Drives BlueStar, the 2026 ROV, through the rosbridge server its backend runs.

    with bluestar.BlueStar("192.168.137.211") as rov:
        rov.surge = 0.3
        rov.send()

Set the fields, then call send(). The backend stops the thrusters when it has
heard nothing for 2 seconds, so a script that hangs stops the ROV. Leaving the
with block, by an exception or Ctrl+C too, stops the thrusters and motors.
"""

import time

import roslibpy

DEFAULT_HOST = "192.168.137.211"
DEFAULT_PORT = 9090

# Where the 2026 frontend starts its servos. 0 would swing them to one end.
SERVO_REST = 127

# The backend publishes the thrust it commands every 100 ms.
FEEDBACK_TIMEOUT_SECONDS = 1.0


def add_arguments(parser):
    parser.add_argument("--host", default=DEFAULT_HOST, help="BlueStar's ROS container")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="rosbridge port")


def open_from_args(args):
    return BlueStar(args.host, args.port)


def _axis(value):
    return round(max(-1.0, min(1.0, value)) * 100)


def _byte(value):
    return max(0, min(255, int(value)))


class BlueStar:
    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, timeout=10):
        # -1 to 1. BlueStar has no pitch.
        self.surge = 0.0
        self.sway = 0.0
        self.heave = 0.0
        self.yaw = 0.0
        self.roll = 0.0

        # 0 to 1, scaling every axis in the backend, like the 2026 frontend's
        # power slider.
        self.power = 1.0

        # 0 to 255.
        self.servo = [SERVO_REST] * 4
        self.led = [0, 0]
        self.motor = [0, 0]  # 0 is off

        # The six thrusts the backend last commanded, -1 to 1, in its
        # thruster order: for_star, for_port, aft_star, aft_port, star_top,
        # port_top.
        self.thrust = [0.0] * 6
        self._thrust_time = None

        self._ros = roslibpy.Ros(host=host, port=port)
        self._ros.run(timeout)

        self._input = roslibpy.Topic(self._ros, "/pilot_input", "eer_interfaces/msg/PilotInput")
        self._input.advertise()

        self._feedback = roslibpy.Topic(
            self._ros, "/bluestar_control_values", "eer_interfaces/msg/BlueStarControl"
        )
        self._feedback.subscribe(self._on_feedback)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def send(self):
        self._input.publish(roslibpy.Message(self._message()))

    def stop(self):
        """Zeroes the thrust axes and motors. Servos and lights stay put."""
        self.surge = self.sway = self.heave = self.yaw = self.roll = 0.0
        self.motor = [0, 0]

    def backend_running(self):
        """True while the backend's commanded thrust is arriving."""
        return (
            self._thrust_time is not None
            and time.monotonic() - self._thrust_time < FEEDBACK_TIMEOUT_SECONDS
        )

    def close(self):
        if not self._ros.is_connected:
            return

        # Sent a few times, since a single message can be dropped.
        self.stop()

        for _ in range(3):
            self.send()
            time.sleep(0.1)

        self._feedback.unsubscribe()
        self._input.unadvertise()
        self._ros.terminate()

    def _on_feedback(self, message):
        self.thrust = list(message["thrust"])
        self._thrust_time = time.monotonic()

    def _message(self):
        # Every field, because the backend takes the message as the pilot's
        # whole input. The multipliers are percentages the backend applies on
        # top, so 100 leaves the axes as given.
        message = {
            "surge": _axis(self.surge),
            "sway": _axis(self.sway),
            "heave": _axis(self.heave),
            "pitch": 0,
            "yaw": _axis(self.yaw),
            "roll": _axis(self.roll),
            "power_multiplier": round(max(0.0, min(1.0, self.power)) * 100),
            "surge_multiplier": 100,
            "sway_multiplier": 100,
            "heave_multiplier": 100,
            "pitch_multiplier": 0,
            "yaw_multiplier": 100,
            "roll_multiplier": 100,
            "dc_motor_1": _byte(self.motor[0]),
            "dc_motor_2": _byte(self.motor[1]),
            "led_1_brightness": _byte(self.led[0]),
            "led_2_brightness": _byte(self.led[1]),
            "configuration_mode": False,
            "configuration_mode_thruster_number": 0,
        }

        for i in range(4):
            message[f"servo_{i + 1}_angle"] = _byte(self.servo[i])

        for name in [
            "open_claw", "close_claw", "heave_up", "heave_down", "pitch_up",
            "pitch_down", "roll_cw", "roll_ccw", "enter_auto_mode",
        ]:
            message[name] = False

        return message
