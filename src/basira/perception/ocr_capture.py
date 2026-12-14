"""
perception/ocr_capture.py — Cheap checks on an OCR still, and its JPEG encoding.

The measures (brightness, contrast, clipping, sharpness) are facts about the picture. The
thresholds that turn them into advice are PROVISIONAL: they were chosen from general image
statistics, not validated on IMX708 captures of text. So:

* nothing here ever blocks a reading: the phone always gets the picture;
* advice is given only AFTER a reading found no text, as a likely reason, never a promise that
  following it will work;
* no advice is based on distance (BASIRA has no validated distance estimate for text).
"""

from __future__ import annotations

import cv2

# Provisional thresholds (see module docstring). Grey levels 0-255 on a downscaled copy.
TOO_DARK_MEAN = 45.0          # mean brightness below this: "too dark"
LOW_CONTRAST_STD = 18.0       # grey-level spread below this: flat, hard to read
CLIPPED_SHARE = 0.25          # share of pixels at 0-5 or 250-255
BLUR_LAPLACIAN = 40.0         # variance of the Laplacian below this: probably motion/focus blur
ANALYSIS_WIDTH = 640


def assess(frame):
    """Measures of a BGR frame, plus 'hints': provisional reasons a reading might fail."""
    h, w = frame.shape[:2]
    scale = min(1.0, ANALYSIS_WIDTH / float(w))
    small = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA) \
        if scale < 1.0 else frame
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    mean = float(gray.mean())
    std = float(gray.std())
    dark_clip = float((gray <= 5).mean())
    bright_clip = float((gray >= 250).mean())
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    # Rough "is there text-like structure" signal: share of strong edges. Informational only.
    edges = cv2.Canny(gray, 80, 160)
    edge_share = float((edges > 0).mean())
    hints = []
    if mean < TOO_DARK_MEAN or dark_clip > CLIPPED_SHARE:
        hints.append("too_dark")
    elif bright_clip > CLIPPED_SHARE:
        hints.append("overexposed")
    if sharpness < BLUR_LAPLACIAN and "too_dark" not in hints:
        hints.append("blurred")
    if std < LOW_CONTRAST_STD and not hints:
        hints.append("low_contrast")
    return {"brightness": round(mean, 1), "contrast": round(std, 1), "dark_clipped": round(dark_clip, 3),
            "bright_clipped": round(bright_clip, 3), "sharpness": round(sharpness, 1),
            "edge_share": round(edge_share, 4), "hints": hints, "thresholds": "provisional"}


def encode_jpeg(frame, quality=88, max_bytes=3 * 1024 * 1024):
    """JPEG bytes no larger than max_bytes: lower quality first, then smaller, never below 640 px."""
    current, q = frame, int(quality)
    while True:
        ok, buffer = cv2.imencode(".jpg", current, [cv2.IMWRITE_JPEG_QUALITY, q])
        if not ok:
            raise RuntimeError("JPEG encoding failed")
        data = buffer.tobytes()
        if len(data) <= max_bytes:
            return data, current.shape[1], current.shape[0], q
        if q > 70:
            q = max(70, q - 10)
            continue
        h, w = current.shape[:2]
        if w <= 640:
            raise RuntimeError("the image cannot be made small enough")
        current = cv2.resize(current, (int(w * 0.75), int(h * 0.75)), interpolation=cv2.INTER_AREA)
