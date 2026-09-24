"""
vision/geometry.py — Where an object is, in words: direction (thirds of the frame)
and a pinhole-camera distance estimate from known real-world heights.
"""

from ..config import Config


def direction(x_center, frame_w, ahead_ar="أمامك"):
    """(English, Arabic) for the third of the frame the point falls in."""
    third = frame_w / 3
    if x_center < third:
        return "on your left", "على يسارك"
    if x_center > 2 * third:
        return "on your right", "على يمينك"
    return "ahead", ahead_ar


def estimate_distance(label, box_h_px, orig_h, small_h):
    """Metres to an object of a known height, or None if its height is unknown.

    box_h_px was measured on a frame resized to small_h rows; orig_h is the camera height.
    """
    real_h = Config.REAL_HEIGHTS.get(label)
    if not real_h or box_h_px == 0:
        return None
    scaled_h = box_h_px * (orig_h / small_h)
    dist_m   = (real_h * Config.FOCAL_LENGTH) / scaled_h / 100
    # Round to nearest 0.5 m so TTS cache reuses files across frames
    return round(round(dist_m * 2) / 2, 1)
