# Python BlueStar control
`python/bluestar.py` drives BlueStar through the rosbridge server its backend runs, so it needs roslibpy but no ROS install.

## Setup
Run the script with uv and the requirements. uv keeps the packages cached between runs:
```sh
uv run --with-requirements libs/bluestar/python/requirements.txt my_script.py --host 192.168.137.211
```
Pass `--with-requirements` once per file to add cameras too:
```sh
uv run --with-requirements libs/bluestar/python/requirements.txt \
    --with-requirements libs/video/python/requirements.txt my_script.py
```
On macOS, WHEP cameras then need `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib` set, as in [the frame capture setup](../../video/docs/Python.md#setup). roslibpy alone needs nothing more.

Without uv, install the requirements with pip:
```sh
pip install -r libs/bluestar/python/requirements.txt
```

Connect to BlueStar's ROS container at `192.168.137.211`, not the Pi itself at `192.168.137.200`. Do not run a script alongside the 2026 frontend, since both publish the pilot's input.

## Use
```python
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[N] / "libs" / "bluestar" / "python"))
import bluestar

parser = argparse.ArgumentParser()
bluestar.add_arguments(parser)

with bluestar.open_from_args(parser.parse_args()) as rov:
    while not done:
        rov.surge = 0.3
        rov.send()
        ...
```
`add_arguments` adds `--host` and `--port`. Without arguments, `BlueStar(host, port)` does the same. It raises if rosbridge cannot be reached within 10 seconds.

Call `send()` at least once a second. The backend stops the thrusters after 2 seconds without a message, so a script that hangs stops the ROV. Leaving the `with` block, by an exception or Ctrl+C too, stops the thrusters and motors.

## Fields
| Field | |
|---|---|
| `surge`, `sway`, `heave`, `yaw`, `roll` | -1 to 1, scaled by `power`. BlueStar has no pitch |
| `power` | 0 to 1, scaling every axis, like the 2026 frontend's power slider. It starts at 1 |
| `servo` | Four angles, 0 to 255. They start at 127 |
| `led` | Two brightnesses, 0 to 255 |
| `motor` | Two DC motor values, 0 to 255. 0 is off |
| `thrust` | The six thrusts the backend last commanded, -1 to 1. Read only |

| Method | |
|---|---|
| `send()` | Publishes the fields |
| `stop()` | Zeroes the thrust axes and motors. Call `send()` after |
| `backend_running()` | True while `thrust` is arriving, which shows the backend is up and listening |
| `close()` | Stops the ROV and disconnects. The `with` block calls it |
