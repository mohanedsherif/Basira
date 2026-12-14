"""
perception/currency_detector.py — Detects banknotes using color and shape heuristics.
Works without a custom model by looking for rectangular paper-colored objects.
For Phase 2: replace with a trained currency classifier.
"""

import cv2
import numpy as np


# Egyptian pound note approximate colors in HSV
CURRENCY_COLORS = [
    # Pink/red (1 EGP, 5 EGP range)
    ((0,   30, 100), (15,  200, 255)),
    ((160, 30, 100), (180, 200, 255)),
    # Green (10 EGP, 20 EGP range)
    ((35,  30, 80),  (85,  200, 255)),
    # Blue/purple (50 EGP, 100 EGP range)
    ((100, 30, 80),  (145, 200, 255)),
    # Brown/orange (200 EGP range)
    ((10,  40, 80),  (25,  220, 255)),
]

MIN_AREA_RATIO  = 0.01   # box must be at least 1% of frame
MAX_AREA_RATIO  = 0.40   # but not more than 40% (too close)
ASPECT_RATIO_LO = 1.5    # banknotes are wider than tall
ASPECT_RATIO_HI = 3.5


def detect_currency(frame, x1, y1, x2, y2):
    """
    Returns True if the region likely contains a banknote.
    Checks: aspect ratio + color match + edge density (printed text/patterns).
    """
    h_frame, w_frame = frame.shape[:2]
    frame_area = h_frame * w_frame

    roi_w = x2 - x1
    roi_h = y2 - y1
    if roi_h == 0 or roi_w == 0:
        return False

    # Check aspect ratio
    aspect = roi_w / roi_h
    if not (ASPECT_RATIO_LO <= aspect <= ASPECT_RATIO_HI):
        return False

    # Check area ratio
    area_ratio = (roi_w * roi_h) / frame_area
    if not (MIN_AREA_RATIO <= area_ratio <= MAX_AREA_RATIO):
        return False

    roi = frame[max(0,y1):max(0,y2), max(0,x1):max(0,x2)]
    if roi.size == 0:
        return False

    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

    # Check color match
    color_match = False
    for (lo, hi) in CURRENCY_COLORS:
        mask  = cv2.inRange(hsv, np.array(lo), np.array(hi))
        ratio = cv2.countNonZero(mask) / (roi_w * roi_h)
        if ratio > 0.15:
            color_match = True
            break

    if not color_match:
        return False

    # Check edge density — banknotes have lots of fine print
    gray  = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 50, 150)
    edge_density = cv2.countNonZero(edges) / (roi_w * roi_h)

    # Banknotes: medium-high edge density due to text and patterns
    return 0.08 <= edge_density <= 0.55


def estimate_denomination(frame, x1, y1, x2, y2):
    """
    Rough denomination guess based on dominant color.
    Returns (en_text, ar_text).
    """
    roi = frame[max(0,y1):max(0,y2), max(0,x1):max(0,x2)]
    if roi.size == 0:
        return "Banknote", "ورقة نقدية"

    hsv   = cv2.cvtColor(cv2.resize(roi, (30, 15)), cv2.COLOR_BGR2HSV)
    h_avg = int(np.mean(hsv[:,:,0]))

    if h_avg < 15 or h_avg > 160:
        return "Banknote, possibly red", "ورقة نقدية، ربما حمراء"
    elif 35 <= h_avg <= 85:
        return "Banknote, possibly green", "ورقة نقدية، ربما خضراء"
    elif 100 <= h_avg <= 145:
        return "Banknote, possibly blue", "ورقة نقدية، ربما زرقاء"
    elif 15 <= h_avg <= 34:
        return "Banknote, possibly orange", "ورقة نقدية، ربما برتقالية"
    else:
        return "Banknote detected", "ورقة نقدية"