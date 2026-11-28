#!/usr/bin/env python3
"""Docks the cargo payload by the AprilTag on its pipe, seen from the camera in the docking bay.

Space starts and stops docking, q quits. While docking, BlueStar is steered
over the camera and lowered once it is centred.
"""

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

LIBS = Path(__file__).resolve().parents[2] / "libs"
sys.path.insert(0, str(LIBS / "video" / "python"))
sys.path.insert(0, str(LIBS / "bluestar" / "python"))
import bluestar
import frame_capture

TAG_SIZE_MM = 94.0

# Axis output per mm of error, before --power scales it.
GAIN_PER_MM = 0.004

# The payload only descends once it is this close to centred, so it does not
# hit the rim of the port on the way down.
CENTRED_MM = 20.0

ROV_CAMERAS = [
    "http://192.168.137.200:8889/cam/whep",
    "http://192.168.137.200:8889/cam2/whep",
]


def tag_points():
    half = TAG_SIZE_MM / 2
    return np.array([[-half,  half, 0],
                     [ half,  half, 0],
                     [ half, -half, 0],
                     [-half, -half, 0]], dtype=np.float32)


def camera_matrix(width, height):
    # Not calibrated. A focal length of the image width is close enough for
    # a typical webcam's field of view.
    return np.array([[width, 0, width / 2],
                     [0, width, height / 2],
                     [0, 0, 1]], dtype=np.float64)


def dock_offset(rvec, tvec):
    # Where the camera is from the tag, as port, forward and down in the ROV's
    # frame. Only the tag's heading is taken from its rotation, since the
    # payload swings fore and aft on the peg and its tilt would otherwise turn
    # depth into forward error. The camera points straight up, so its z is up.
    # Assumes the top of the tag points to the ROV's front.
    rotation, _ = cv2.Rodrigues(rvec)
    forward = rotation[:, 1].copy()
    forward[2] = 0
    forward /= np.linalg.norm(forward)
    port = np.cross([0, 0, 1], forward)

    to_camera = -tvec.ravel()
    return np.array([to_camera @ port, to_camera @ forward, -to_camera[2]])


def steer(rov, offset):
    port, forward, down = offset
    rov.surge = forward * GAIN_PER_MM
    rov.sway = -port * GAIN_PER_MM
    rov.heave = -down * GAIN_PER_MM if np.hypot(port, forward) < CENTRED_MM else 0.0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    frame_capture.add_arguments(parser)
    bluestar.add_arguments(parser)
    parser.set_defaults(source="usb1")
    parser.add_argument("--power", type=float, default=50, help="percent of full power at most, 50 unless set")
    parser.add_argument("--rov-cameras", nargs="*", default=ROV_CAMERAS, metavar="URL",
                        help="the ROV's cameras, shown beside the dock camera. None to hide them")
    parser.add_argument("--no-rov", action="store_true", help="only show the dock camera, without connecting to BlueStar")
    args = parser.parse_args()

    width, height = frame_capture.parse_resolution(args.resolution)
    matrix = camera_matrix(width, height)
    dist = np.zeros((5, 1))
    points = tag_points()

    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    detector = cv2.aruco.ArucoDetector(dictionary, cv2.aruco.DetectorParameters())

    source = frame_capture.open_from_args(args)

    # Stacked down the right of the dock view, filling its height.
    rov_size = (width // 2, height // max(1, len(args.rov_cameras)))
    rov_cameras = [] if args.no_rov else [frame_capture.open_source(url, *rov_size) for url in args.rov_cameras]

    rov = None if args.no_rov else bluestar.open_from_args(args)
    docking = False

    if rov is not None:
        rov.power = args.power / 100

    try:
        while True:
            ok, frame = source.read()
            if not ok:
                print("No frame from the camera")
                break

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            corners, ids, _ = detector.detectMarkers(gray)
            offset = None

            if ids is not None:
                cv2.aruco.drawDetectedMarkers(frame, corners, ids)
                image_points = corners[0].reshape(4, 2).astype(np.float32)
                found, rvec, tvec = cv2.solvePnP(points, image_points, matrix, dist,
                                                 flags=cv2.SOLVEPNP_IPPE_SQUARE)
                if found:
                    offset = dock_offset(rvec, tvec)
                    cv2.drawFrameAxes(frame, matrix, dist, rvec, tvec, TAG_SIZE_MM / 2)

            if rov is not None:
                # Losing the tag stops the ROV rather than leaving it on its
                # last heading.
                rov.stop()
                if docking and offset is not None:
                    steer(rov, offset)
                rov.send()

            status = "DOCKING" if docking else "idle"
            if offset is not None:
                port, forward, down = offset
                status += f"  port {port:.0f}  fwd {forward:.0f}  down {down:.0f} mm"
            cv2.putText(frame, status, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                        (0, 0, 255) if docking else (0, 255, 0), 2)
            if rov_cameras:
                side = np.vstack([camera.read()[1] for camera in rov_cameras])
                side = cv2.resize(side, (rov_size[0], height))
                frame = np.hstack([frame, side])
            cv2.imshow("Cargo dock", frame)

            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            if key == ord(" ") and rov is not None:
                docking = not docking
    finally:
        if rov is not None:
            rov.close()
        source.release()
        for camera in rov_cameras:
            camera.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
