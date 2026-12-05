"""
camera/frames.py — The latest-frame slot every camera adapter publishes into.

Size-one by design: stale frames are dropped, never queued, so a slow detector always
sees the newest frame. Consumers (detector, display, enrolment) only use this interface,
which is what keeps camera-specific code out of the rest of Basira.
"""

import threading
import time


class CameraUnavailable(RuntimeError):
    """The camera cannot work at all (missing library, no hardware); retrying will not help."""


class FrameBuffer:
    def __init__(self):
        self.latest_frame = None
        self._frame_id    = 0          # increments on every new frame
        self._frame_ts    = 0.0        # time.monotonic() when latest_frame was published
        self.connected    = False      # True while the source is delivering frames
        self.last_error   = None
        self.lock         = threading.Lock()
        # Genuine capture problems, as opposed to frames the detector skips on purpose:
        self.capture_failures  = 0     # reads that produced no usable frame (timeout, bad data)
        self.camera_reconnects = 0     # times the device or stream had to be reopened

    def _record_capture_failure(self):
        with self.lock:
            self.capture_failures += 1

    def _record_reconnect(self):
        with self.lock:
            self.camera_reconnects += 1

    def capture_counters(self) -> dict:
        with self.lock:
            return {"capture_failures": self.capture_failures, "camera_reconnects": self.camera_reconnects}

    def _publish(self, frame, captured_at=None):
        """captured_at: time.monotonic() when the picture was taken, for sources that deliver
        frames late (Bluetooth). Default: now. The detector's stale-frame rule uses it."""
        with self.lock:
            self.latest_frame = frame
            self._frame_id += 1
            self._frame_ts = time.monotonic() if captured_at is None else captured_at
        self.connected = True

    def get_frame(self):
        with self.lock:
            return self.latest_frame.copy() if self.latest_frame is not None else None

    def get_frame_with_id(self):
        """Returns (frame_copy, frame_id). frame is None if not yet received."""
        with self.lock:
            if self.latest_frame is None:
                return None, -1
            return self.latest_frame.copy(), self._frame_id

    def get_latest(self, copy=True):
        """Returns (frame, frame_id, published_at_monotonic). Readers that never modify the
        frame can pass copy=False: producers replace the array, never mutate it."""
        with self.lock:
            if self.latest_frame is None:
                return None, -1, 0.0
            frame = self.latest_frame.copy() if copy else self.latest_frame
            return frame, self._frame_id, self._frame_ts
