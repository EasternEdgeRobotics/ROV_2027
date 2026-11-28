# Cargo dock
Docks the cargo payload for Task 2.4 by the AprilTag on the end of its pipe, seen from the upward facing camera in the docking bay. It drives BlueStar over the port, then lowers the payload once it is centred.

## Running
```sh
uv run --with-requirements apps/cargo_dock/requirements.txt apps/cargo_dock/cargo_dock.py
```
On macOS, set `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib` first, since the ROV's cameras are WHEP streams. Without uv, install the requirements with `pip install -r apps/cargo_dock/requirements.txt` and run the script with `python3`.

Press Space to start or stop docking, and q to quit. The ROV stops whenever the tag is out of view.

| Option | |
|---|---|
| `--source` | The docking bay camera. `usb1` unless set, or `usbN`, a WHEP or RTSP URL, or a video file |
| `--resolution` | `WIDTHxHEIGHT` the frames are scaled to, `1280x720` unless set |
| `--host`, `--port` | BlueStar's ROS container, as in [the BlueStar library](../../libs/bluestar/docs/Python.md) |
| `--power` | The percent of full power the ROV is driven at, at most, as on the 2026 frontend's power slider. `50` unless set |
| `--rov-cameras` | The ROV's cameras, shown beside the dock camera. BlueStar's two WHEP streams unless set. Pass the option alone to hide them |
| `--no-rov` | Show only the dock camera, without connecting to BlueStar |

Mount the tag with its top towards the front of the ROV. Do not run it alongside the 2026 frontend, since both publish the pilot's input.
