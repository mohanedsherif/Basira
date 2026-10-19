"""
vision/geometry.py — Where an object is, in words: direction (thirds of the frame),
a pinhole-camera distance estimate from known real-world heights, and the distance
to the nearest surface in each third of a depth map.
"""

import numpy as np

from ..config import Config

# The thirds of the frame, left to right, as direction() names them
ZONES = (("on your left", "على يسارك"), ("ahead", "أمامك"), ("on your right", "على يمينك"))


def direction(x_center, frame_w, ahead_ar="أمامك"):
    """(English, Arabic) for the third of the frame the point falls in."""
    third = frame_w / 3
    if x_center < third:
        return ZONES[0]
    if x_center > 2 * third:
        return ZONES[2]
    return ZONES[1][0], ahead_ar


def half_metre(dist_m):
    """Round to the nearest 0.5 m so TTS cache reuses files across frames."""
    return round(round(dist_m * 2) / 2, 1)


def estimate_distance(label, box_h_px, orig_h, small_h):
    """Metres to an object of a known height, or None if its height is unknown.

    box_h_px was measured on a frame resized to small_h rows; orig_h is the camera height.
    """
    real_h = Config.REAL_HEIGHTS.get(label)
    if not real_h or box_h_px == 0:
        return None
    scaled_h = box_h_px * (orig_h / small_h)
    dist_m   = (real_h * Config.FOCAL_LENGTH) / scaled_h / 100
    return half_metre(dist_m)


def zone_distances(inv_depth, scale, band=None, percentile=None):
    """Metres to the nearest surface in the (left, ahead, right) thirds of a depth map.

    inv_depth is MiDaS output: relative inverse depth, bigger = closer. Distance is
    taken as scale / inv_depth (MiDaS is defined only up to scale and shift; the
    shift is ignored, so these are rough). Only the rows inside band (fractions of
    the height, top to bottom) count, which keeps the floor at the wearer's feet
    from reading as an obstacle. A high percentile rather than the maximum keeps a
    few noisy pixels from raising an alarm.
    """
    top, bottom = band or Config.OBSTACLE_BAND
    pct = percentile or Config.OBSTACLE_PERCENTILE
    h, w = inv_depth.shape[:2]
    r0 = int(h * top)
    rows = inv_depth[r0:max(int(h * bottom), r0 + 1)]
    out = []
    for i in range(3):
        near = float(np.percentile(rows[:, i * w // 3:(i + 1) * w // 3], pct))
        out.append(scale / near if near > 0 else float("inf"))
    return tuple(out)


def depth_scale(inv_depth, box, frame_w, frame_h, dist_m):
    """The scale that makes the depth map agree with a known distance to box, or None.

    box = (x1, y1, x2, y2) in frame pixels; the depth map may be a different size.
    The 75th percentile favours the object over the background inside its box.
    """
    h, w = inv_depth.shape[:2]
    x1, y1, x2, y2 = box
    cell = inv_depth[int(y1 * h / frame_h):int(y2 * h / frame_h),
                     int(x1 * w / frame_w):int(x2 * w / frame_w)]
    if cell.size == 0:
        return None
    near = float(np.percentile(cell, 75))
    return near * dist_m if near > 0 else None
