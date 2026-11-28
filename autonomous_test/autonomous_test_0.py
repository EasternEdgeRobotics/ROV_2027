import cv2
import numpy as np

cam = cv2.VideoCapture(1)
dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
params = cv2.aruco.DetectorParameters()
detector = cv2.aruco.ArucoDetector(dictionary, params)

w = cam.get(cv2.CAP_PROP_FRAME_WIDTH)
h = cam.get(cv2.CAP_PROP_FRAME_HEIGHT)
cw = w / 2
ch = h / 2
mat = np.array([[w, 0, cw],
                [0, w, ch],
                [0, 0,  1]], dtype=np.float64)
dist = np.zeros((5, 1))

tag_size = 94.0
half = tag_size / 2
tmat = np.array([[-half,  half, 0],
                 [ half,  half, 0],
                 [ half, -half, 0],
                 [-half, -half, 0]], dtype=np.float32)

while True:
    suc, frm = cam.read()
    if not suc:
        print('error, no frame acquired')
        break

    gray = cv2.cvtColor(frm, cv2.COLOR_BGR2GRAY)
    corners, ids, rej = detector.detectMarkers(gray)
    if ids is not None:
        for i in range(len(ids)):
            img_pts = corners[i].reshape(4, 2).astype(np.float32)
            ok, rvec, tvec = cv2.solvePnP(tmat, img_pts, mat, dist,
            flags=cv2.SOLVEPNP_IPPE_SQUARE)   # 2.
            print(tvec)
        cv2.aruco.drawDetectedMarkers(frm, corners, ids)

    cv2.imshow('test window', frm)

    key = cv2.waitKey(1) & 0xFF
    if key == ord('q'):
        break

cam.release()
cv2.destroyAllWindows()