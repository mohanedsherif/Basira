"""
tools/calibrate.py — Helper to calibrate FOCAL_LENGTH for accurate distance.

How to use:
1. Stand exactly 2 meters from a person
2. Run this script
3. It will print the correct FOCAL_LENGTH value
4. Copy that value into src/basira/config.py
"""

import cv2
import numpy as np
import requests

from ..config import Config

STREAM_URL    = Config.STREAM_URL
KNOWN_DIST    = 200  # cm — how far you are from the person
KNOWN_HEIGHT  = 170  # cm — real height of the person

def get_frame():
    stream = requests.get(STREAM_URL, stream=True, timeout=10)
    buf = b''
    for chunk in stream.iter_content(chunk_size=4096):
        buf += chunk
        a = buf.find(b'\xff\xd8')
        b = buf.find(b'\xff\xd9')
        if a != -1 and b != -1:
            jpg = buf[a:b+2]
            frame = cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is not None:
                return frame
    return None

def main():
    print("Stand exactly 2 meters from the camera.")
    print("Press SPACE to capture the frame, then click the top and bottom of the person.")
    print()

    frame = get_frame()
    if frame is None:
        print("Could not get frame from stream.")
        return 1

    points = []

    def click(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN:
            points.append(y)
            cv2.circle(frame, (x, y), 5, (0, 255, 0), -1)
            cv2.imshow("Calibrate", frame)
            if len(points) == 2:
                box_h = abs(points[1] - points[0])
                focal = (box_h * KNOWN_DIST) / KNOWN_HEIGHT
                print(f"\nBox height in pixels: {box_h}")
                print(f"Calculated FOCAL_LENGTH = {round(focal)}")
                print(f"\nCopy this into config.py: FOCAL_LENGTH = {round(focal)}")

    cv2.imshow("Calibrate", frame)
    cv2.setMouseCallback("Calibrate", click)
    print("Click the TOP of the person's head, then the BOTTOM of their feet.")
    cv2.waitKey(0)
    cv2.destroyAllWindows()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
