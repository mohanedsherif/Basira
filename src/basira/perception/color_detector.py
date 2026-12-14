"""
perception/color_detector.py — Detects dominant color of a bounding box region.
Returns a human-readable color name in English and Arabic.
"""

import cv2
import numpy as np

# HSV color ranges: (lower, upper, en_name, ar_name)
COLOR_RANGES = [
    ((0,   70,  50), (10,  255, 255), "red",    "أحمر"),
    ((170, 70,  50), (180, 255, 255), "red",    "أحمر"),
    ((11,  70,  50), (25,  255, 255), "orange", "برتقالي"),
    ((26,  70,  50), (34,  255, 255), "yellow", "أصفر"),
    ((35,  70,  50), (85,  255, 255), "green",  "أخضر"),
    ((86,  70,  50), (125, 255, 255), "blue",   "أزرق"),
    ((126, 70,  50), (145, 255, 255), "purple", "بنفسجي"),
    ((146, 70,  50), (169, 255, 255), "pink",   "وردي"),
    ((0,   0,   200),(180, 30, 255),  "white",  "أبيض"),
    ((0,   0,   0),  (180, 255, 50),  "black",  "أسود"),
    ((0,   0,   50), (180, 30, 200),  "gray",   "رمادي"),
    ((10,  30,  50), (20,  100, 200), "brown",  "بني"),
]


def get_dominant_color(frame, x1, y1, x2, y2):
    """
    Returns (en_color, ar_color) for the region inside the bounding box.
    """
    # Crop region
    roi = frame[max(0,y1):max(0,y2), max(0,x1):max(0,x2)]
    if roi.size == 0:
        return None, None

    # Resize to tiny for speed
    roi_small = cv2.resize(roi, (20, 20))
    hsv = cv2.cvtColor(roi_small, cv2.COLOR_BGR2HSV)

    best_color_en = "unknown"
    best_color_ar = "غير محدد"
    best_count    = 0

    for (lower, upper, en_name, ar_name) in COLOR_RANGES:
        lower = np.array(lower, dtype=np.uint8)
        upper = np.array(upper, dtype=np.uint8)
        mask  = cv2.inRange(hsv, lower, upper)
        count = cv2.countNonZero(mask)
        if count > best_count:
            best_count    = count
            best_color_en = en_name
            best_color_ar = ar_name

    return best_color_en, best_color_ar