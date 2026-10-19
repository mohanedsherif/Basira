"""
camera/picamera.py — Raspberry Pi Camera Module on the Pi 5 CSI port via Picamera2.
No network in the path, so obstacle alerts stay real-time.

capture_still() takes one high-resolution still (for reading text) without a
second camera handle: the request is served by the camera thread between two
video frames with switch_mode_and_capture_array, so detection only misses the
frames of that mode switch (measure on the Pi: typically well under a second).
"""

import threading
import time

from ..config import Config


class _StillRequest:
    def __init__(self, max_side):
        self.max_side = max_side
        self.done  = threading.Event()
        self.frame = None


class PiCameraSource:
    def __init__(self, size=None, fps=None):
        self.size         = tuple(size or Config.PICAM_SIZE)
        self.fps          = fps or Config.PICAM_FPS
        self.latest_frame = None
        self._frame_id    = 0
        self._frame_time  = None       # time.monotonic() of latest_frame
        self.lock         = threading.Lock()
        self._running     = False
        self._cam         = None
        self._thread      = None
        self._stop_event  = threading.Event()
        self._status      = "stopped"
        self._last_error  = None
        self._stills      = []         # pending _StillRequest, served by the camera thread

    def capture_still(self, timeout=4.0, max_side=None):
        """A high-resolution BGR still, or None (camera down / timeout). Blocks up to `timeout`."""
        req = _StillRequest(max_side or Config.OCR_STILL_MAX_SIDE)
        with self.lock:
            if not self._running:
                return None
            self._stills.append(req)
        if not req.done.wait(timeout):
            with self.lock:
                if req in self._stills:
                    self._stills.remove(req)
            return None
        return req.frame

    def _still_size(self, max_side):
        sw, sh = self._cam.sensor_resolution
        s = min(1.0, max_side / float(max(sw, sh)))
        return (int(sw * s) // 2 * 2, int(sh * s) // 2 * 2)

    def _serve_stills(self):
        with self.lock:
            pending, self._stills = self._stills, []
        if not pending:
            return
        frame = None
        try:
            size = self._still_size(max(r.max_side for r in pending))
            cfg = self._cam.create_still_configuration(main={"size": size, "format": "RGB888"})
            frame = self._cam.switch_mode_and_capture_array(cfg, "main")
        except Exception as e:
            print(f"[Camera] Still capture failed: {type(e).__name__}: {e}")
        try:
            self._cam.set_controls({"AfMode": 2})   # back to continuous autofocus (Camera Module 3)
        except Exception:
            pass
        for r in pending:
            r.frame = frame
            r.done.set()

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="picamera")
        self._thread.start()

    def stop(self):
        self._running = False
        self._stop_event.set()
        if self._cam is not None:
            try:
                self._cam.close()
            except Exception:
                pass
        with self.lock:
            pending, self._stills = self._stills, []
        for r in pending:
            r.done.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=Config.CAMERA_SHUTDOWN_TIMEOUT)
        self._status = "stopped"

    def connection_status(self):
        with self.lock:
            age = None if self._frame_time is None else max(0.0, time.monotonic() - self._frame_time)
            return {"status": self._status, "error": self._last_error, "frame_age": age,
                    "source": "picamera"}

    def get_frame(self):
        with self.lock:
            return self.latest_frame.copy() if self.latest_frame is not None else None

    def get_frame_with_time(self):
        """Returns (frame_copy, monotonic time it arrived) — (None, None) before the first frame."""
        with self.lock:
            if self.latest_frame is None:
                return None, None
            return self.latest_frame.copy(), self._frame_time

    def get_frame_with_id(self):
        with self.lock:
            if self.latest_frame is None:
                return None, -1
            return self.latest_frame.copy(), self._frame_id

    def _open(self):
        from picamera2 import Picamera2  # apt install python3-picamera2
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
        backoff = Config.CAMERA_RECONNECT_MIN
        while self._running:
            try:
                self._status = "connecting"
                print(f"[Camera] Opening Pi camera {self.size[0]}x{self.size[1]} @ {self.fps} fps")
                self._cam = self._open()
                print("[Camera] Pi camera active")
                self._status, self._last_error = "connected", None
                backoff = Config.CAMERA_RECONNECT_MIN
                while self._running:
                    frame = self._cam.capture_array("main")
                    with self.lock:
                        self.latest_frame = frame
                        self._frame_id += 1
                        self._frame_time = time.monotonic()
                    if self._stills:
                        self._serve_stills()
            except Exception as e:
                if self._running:
                    self._status, self._last_error = "retrying", str(e)
                    print(f"[Camera] Error: {e} — retrying in {backoff:g}s...")
                    self._stop_event.wait(backoff)
                    backoff = min(Config.CAMERA_RECONNECT_MAX, backoff * 2)
            finally:
                if self._cam is not None:
                    try:
                        self._cam.close()
                    except Exception:
                        pass
                    self._cam = None
        self._status = "stopped"

