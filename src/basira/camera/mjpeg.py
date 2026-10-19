"""Background MJPEG source with bounded reconnects and observable status."""

import threading
import time

import cv2
import numpy as np
import requests

from ..config import Config


class StreamerThread:
    def __init__(self, url):
        self.url = url
        self.latest_frame = None
        self._frame_id = 0
        self._frame_time = None
        self.lock = threading.Lock()
        self._running = False
        self._thread = None
        self._response = None
        self._stop_event = threading.Event()
        self._status = "stopped"
        self._last_error = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="mjpeg-camera")
        self._thread.start()

    def stop(self):
        self._running = False
        self._stop_event.set()
        response = self._response
        if response is not None:
            try:
                response.close()
            except Exception:
                pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=Config.CAMERA_SHUTDOWN_TIMEOUT)
        self._set_status("stopped")

    def _set_status(self, status, error=None):
        with self.lock:
            self._status = status
            self._last_error = str(error) if error else None

    def connection_status(self):
        """Return a thread-safe status snapshot for UI and diagnostics."""
        with self.lock:
            age = None if self._frame_time is None else max(0.0, time.monotonic() - self._frame_time)
            return {
                "status": self._status,
                "error": self._last_error,
                "frame_age": age,
                "url": self.url,
            }

    def get_frame(self):
        with self.lock:
            return self.latest_frame.copy() if self.latest_frame is not None else None

    def get_frame_with_time(self):
        with self.lock:
            if self.latest_frame is None:
                return None, None
            return self.latest_frame.copy(), self._frame_time

    def get_frame_with_id(self):
        with self.lock:
            if self.latest_frame is None:
                return None, -1
            return self.latest_frame.copy(), self._frame_id

    def _run(self):
        backoff = Config.CAMERA_RECONNECT_MIN
        while self._running:
            stream = None
            try:
                print(f"[Stream] Connecting to {self.url}")
                self._set_status("connecting")
                stream = requests.get(
                    self.url,
                    stream=True,
                    timeout=(Config.CAMERA_CONNECT_TIMEOUT, Config.STREAM_TIMEOUT),
                )
                stream.raise_for_status()
                self._response = stream
                buf = b""
                for chunk in stream.iter_content(chunk_size=Config.CHUNK_SIZE):
                    if not self._running:
                        break
                    buf += chunk
                    while True:
                        start = buf.find(b"\xff\xd8")
                        if start == -1:
                            buf = b""
                            break
                        end = buf.find(b"\xff\xd9", start + 2)
                        if end == -1:
                            buf = buf[start:]
                            break
                        jpg = buf[start:end + 2]
                        buf = buf[end + 2:]
                        if len(jpg) < 100:
                            continue
                        frame = cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
                        if frame is not None:
                            with self.lock:
                                self.latest_frame = frame
                                self._frame_id += 1
                                self._frame_time = time.monotonic()
                                self._status = "connected"
                                self._last_error = None
                            backoff = Config.CAMERA_RECONNECT_MIN
                if self._running:
                    raise ConnectionError("camera stream ended")
            except Exception as exc:
                if self._running:
                    self._set_status("retrying", exc)
                    print(f"[Stream] Error: {exc} — reconnecting in {backoff:g}s...")
                    self._stop_event.wait(backoff)
                    backoff = min(Config.CAMERA_RECONNECT_MAX, backoff * 2)
            finally:
                self._response = None
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        self._set_status("stopped")
