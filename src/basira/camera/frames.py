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

from ..config import Config


def owns_memory(array):
    """True when `array`'s pixels live in memory numpy allocated (directly or via views)."""
    root = array
    while isinstance(root.base, np.ndarray):
        root = root.base
    return root.base is None and root.flags.owndata


class CameraUnavailable(RuntimeError):
    """The camera cannot work at all (missing library, no hardware); retrying will not help."""


STILL_CAPTURE_LIMIT_S = 15.0     # a capture running longer than this is a fault, not a reading


def camera_state(camera):
    """Whether live frames are arriving, as the app should show it. `connected` on the adapter only
    says the device is open; a device that stopped delivering is reported as not connected here.

    state: starting   no frame yet
           live       a frame arrived within BASIRA_CAMERA_STALL_SECONDS
           capturing  live frames are paused for the photographs of a reading
           stalled    the device is open but no frame arrives
           lost       the device is closed or being reopened

    Reads attributes only: never the pixels and never the device."""
    open_ = bool(getattr(camera, "connected", False))
    getter = getattr(camera, "frame_age", None)
    age = getter() if callable(getter) else None
    capturing = getattr(camera, "capturing_still", False) is True
    if not open_:
        state = "lost" if age is not None else "starting"
    elif capturing and (age is None or age <= STILL_CAPTURE_LIMIT_S):
        state = "capturing"
    elif age is not None and age > Config.CAMERA_STALL_SECONDS:
        state = "stalled"
    else:
        state = "live"
    return {"state": state, "connected": state in ("live", "capturing"),
            "frame_age_s": None if age is None else round(age, 2)}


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
        self.capturing_still   = False # the device is taking reading photographs, not live frames
        self._max_gap          = 0.0   # longest wait for a new frame since take_max_gap()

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
            now = time.monotonic()
            if self.latest_frame is not None:
                self._max_gap = max(self._max_gap, now - self._frame_ts)
            self.latest_frame = frame
            self._frame_id += 1
            self._frame_ts = now
        self.connected = True

    def frame_age(self):
        """Seconds since the newest frame arrived, None before the first one."""
        with self.lock:
            return None if self.latest_frame is None else time.monotonic() - self._frame_ts

    def take_max_gap(self):
        """Longest time without a new camera frame since the last call."""
        with self.lock:
            if self.latest_frame is None:
                return None
            gap, self._max_gap = max(self._max_gap, time.monotonic() - self._frame_ts), 0.0
            return gap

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
