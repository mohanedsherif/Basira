"""
omi/photo.py — On-demand photos from Omi Glass for describe / read / identify.

The Pi camera drives real-time obstacle alerts; Omi Glass photos are used when
the wearer asks about the scene (Config.SNAPSHOT_SOURCE = "omi_glass").
"""

import threading
import time

import cv2
import numpy as np

from ..config import Config
from .protocol import orientation_degrees

_ROTATE = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def decode_photo(jpeg, orientation=0):
    frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return None
    rot = _ROTATE.get(orientation_degrees(orientation))
    return cv2.rotate(frame, rot) if rot is not None else frame


class OmiPhotoClient:
    def __init__(self, device):
        self.device = device
        self._cond  = threading.Condition()
        self._photo = None   # (timestamp, jpeg, orientation)
        device.on_photo(self._on_photo)

    def _on_photo(self, jpeg, orientation):
        with self._cond:
            self._photo = (time.time(), jpeg, orientation)
            self._cond.notify_all()

    def capture(self, timeout=None):
        """Take one Omi Glass photo; BGR frame, or None (not connected / timeout)."""
        timeout = timeout or Config.OMI_PHOTO_TIMEOUT
        asked = time.time()
        if not self.device.request_photo():
            return None
        with self._cond:
            ok = self._cond.wait_for(
                lambda: self._photo is not None and self._photo[0] >= asked, timeout)
            if not ok:
                print("[Omi] Photo timed out — using the Pi camera frame")
                return None
            _ts, jpeg, orientation = self._photo
        print(f"[Omi] Photo received ({len(jpeg) // 1024} KB) in {time.time() - asked:.1f}s")
        return decode_photo(jpeg, orientation)
