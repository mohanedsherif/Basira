"""
Where video frames come from.

  StreamerThread  — MJPEG over WiFi (ESP32-CAM / Basira Glass)
  PiCameraSource  — Raspberry Pi Camera Module (Config.FRAME_SOURCE = "picamera")

Both expose start / stop / get_frame / get_frame_with_id, which is all the
detector, assistant and display use.
"""

from ..config import Config
from .mjpeg import StreamerThread
from .picamera import PiCameraSource

__all__ = ["PiCameraSource", "StreamerThread", "make_frame_source"]


def make_frame_source():
    if Config.FRAME_SOURCE == "picamera":
        return PiCameraSource()
    return StreamerThread(Config.STREAM_URL)
