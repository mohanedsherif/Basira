"""
camera/frames.py — The latest-frame slot every camera adapter publishes into.

Size-one by design: stale frames are dropped, never queued, so a slow detector always
sees the newest frame. Consumers (detector, display, enrolment) only use this interface,
which is what keeps camera-specific code out of the rest of Basira.

Ownership contract (what lets the detector and the live preview share a frame without copying):
a published frame is never written again by anyone. _publish enforces it rather than trusting
each adapter:
- the array must own its memory (directly or through a chain of numpy views onto an array that
  does). A frame that is a view onto memory someone else manages (a mapped camera buffer, a
  bytes object) is copied once, here, and counted in ownership_copies. The adapters in this
  repository all hand over fresh arrays: Picamera2 CompletedRequest.make_array returns np.copy
  of the mapped buffer (picamera2 0.3.x), cv2 read/imread/imdecode allocate a new array per call,
  the synthetic source allocates one per frame;
- the array is then made read-only, so a consumer that tries to draw on it raises at once instead
  of silently changing what the detector or the preview reads. get_frame() and get_latest()
  (copy=True) still return writable copies.
"""

import threading
import time

import numpy as np


def owns_memory(array):
    """True when `array`'s pixels live in memory numpy allocated (directly or via views)."""
    root = array
    while isinstance(root.base, np.ndarray):
        root = root.base
    return root.base is None and root.flags.owndata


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
        self.ownership_copies  = 0     # frames copied because they did not own their memory

    def _record_capture_failure(self):
        with self.lock:
            self.capture_failures += 1

    def _record_reconnect(self):
        with self.lock:
            self.camera_reconnects += 1

    def capture_counters(self) -> dict:
        with self.lock:
            return {"capture_failures": self.capture_failures, "camera_reconnects": self.camera_reconnects}

    def _publish(self, frame):
        if not owns_memory(frame):
            frame = np.array(frame, copy=True)
            with self.lock:
                self.ownership_copies += 1
        frame.flags.writeable = False      # see the ownership contract at the top
        with self.lock:
            self.latest_frame = frame
            self._frame_id += 1
            self._frame_ts = time.monotonic()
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
