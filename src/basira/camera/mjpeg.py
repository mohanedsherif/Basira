"""
camera/mjpeg.py — Reads MJPEG stream from ESP32-CAM in background thread.
Always keeps latest_frame updated. Auto-reconnects on failure.
"""

import threading
import time

import cv2
import numpy as np
import requests

from ..config import Config


class StreamerThread:
    def __init__(self, url):
        self.url          = url
        self.latest_frame = None
        self._frame_id    = 0          # increments on every new decoded frame
        self._frame_time  = None       # time.monotonic() of latest_frame
        self.lock         = threading.Lock()
        self._running     = False
        self._thread      = None

    def start(self):
        self._running = True
        self._thread  = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False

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
        """Returns (frame_copy, frame_id). frame is None if not yet received."""
        with self.lock:
            if self.latest_frame is None:
                return None, -1
            return self.latest_frame.copy(), self._frame_id

    def _run(self):
        while self._running:
            try:
                print(f"[Stream] Connecting to {self.url}")
                stream = requests.get(self.url, stream=True,
                                      timeout=(5, Config.STREAM_TIMEOUT))
                buf = b''
                for chunk in stream.iter_content(chunk_size=Config.CHUNK_SIZE):
                    if not self._running:
                        break
                    buf += chunk

                    # Drain all complete JPEG frames; keep only the partial tail
                    while True:
                        a = buf.find(b'\xff\xd8')
                        if a == -1:
                            buf = b''   # no start marker — discard garbage
                            break
                        b = buf.find(b'\xff\xd9', a + 2)
                        if b == -1:
                            buf = buf[a:]   # trim garbage before start, wait for more
                            break
                        jpg = buf[a:b + 2]
                        buf = buf[b + 2:]   # advance past this frame
                        if len(jpg) < 100:
                            continue
                        frame = cv2.imdecode(
                            np.frombuffer(jpg, dtype=np.uint8),
                            cv2.IMREAD_COLOR
                        )
                        if frame is not None:
                            with self.lock:
                                self.latest_frame = frame
                                self._frame_id += 1
                                self._frame_time = time.monotonic()
            except Exception as e:
                print(f"[Stream] Error: {e} — reconnecting in 2s...")
                time.sleep(2)