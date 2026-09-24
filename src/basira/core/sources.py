"""
core/sources.py — Where video frames come from.

  StreamerThread  — MJPEG over WiFi (ESP32-CAM / Basira Glass), see streamer.py
  PiCameraSource  — Raspberry Pi Camera Module on the Pi 5 CSI port via Picamera2.
                    No network in the path, so obstacle alerts stay real-time.

Both expose start / stop / get_frame / get_frame_with_id, which is all the
detector, assistant and display use.
"""

import threading
import time

from ..config import Config
from .streamer import StreamerThread


class PiCameraSource:
    def __init__(self, size=None, fps=None):
        self.size         = tuple(size or Config.PICAM_SIZE)
        self.fps          = fps or Config.PICAM_FPS
        self.latest_frame = None
        self._frame_id    = 0
        self.lock         = threading.Lock()
        self._running     = False
        self._cam         = None

    def start(self):
        self._running = True
        threading.Thread(target=self._run, daemon=True, name="picamera").start()

    def stop(self):
        self._running = False

    def get_frame(self):
        with self.lock:
            return self.latest_frame.copy() if self.latest_frame is not None else None

    def get_frame_with_id(self):
        with self.lock:
            if self.latest_frame is None:
                return None, -1
            return self.latest_frame.copy(), self._frame_id

    def _open(self):
        from picamera2 import Picamera2   # apt install python3-picamera2
        cam = Picamera2()
        # "RGB888" in Picamera2 is BGR byte order in numpy — exactly what OpenCV expects
        cfg = cam.create_video_configuration(
            main={"size": self.size, "format": "RGB888"},
            controls={"FrameRate": self.fps})
        cam.configure(cfg)
        cam.start()
        try:
            cam.set_controls({"AfMode": 2})   # continuous autofocus (Camera Module 3)
        except Exception:
            pass                              # fixed-focus modules
        return cam

    def _run(self):
        while self._running:
            try:
                print(f"[Camera] Opening Pi camera {self.size[0]}x{self.size[1]} @ {self.fps} fps")
                self._cam = self._open()
                print("[Camera] Pi camera active")
                while self._running:
                    frame = self._cam.capture_array("main")
                    with self.lock:
                        self.latest_frame = frame
                        self._frame_id += 1
            except Exception as e:
                print(f"[Camera] Error: {e} — retrying in 2s...")
                time.sleep(2)
            finally:
                if self._cam is not None:
                    try:
                        self._cam.close()
                    except Exception:
                        pass
                    self._cam = None


def make_frame_source():
    if Config.FRAME_SOURCE == "picamera":
        return PiCameraSource()
    return StreamerThread(Config.STREAM_URL)
