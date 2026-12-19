"""
api/preview.py — Optional live camera preview for the app's demonstration view (GET /preview).

What it serves: the frame the detector LAST PROCESSED, as a small JPEG, together with the boxes
computed on that very frame, in one JSON reply. Picture and boxes therefore always belong to
the same frame_id; the preview can never show boxes from one frame over another frame.

Off unless the glasses are started with BASIRA_PREVIEW_ENABLED=true (opt-in, for demonstrations);
the app also keeps it off until the user switches it on. Turning it off only closes THIS route:
the OCR routes still send the reading photographs to the phone when the user asks for a reading.

What it never does:
- open, configure or read the camera. It only takes a reference to a frame the detector already
  holds (DetectorThread.preview_source). Published frames are read-only and own their memory
  (camera/frames.py), so nothing can overwrite the pixels while they are being encoded;
- serve while the photographs of a text reading (OCR) are being taken or sent to the phone, while
  the glasses themselves read (pi_easyocr), or when the OCR state cannot be read (fail closed): the
  reply then has no image and "paused": "ocr" / "ocr_unknown". OCR is checked on admission, again
  before encoding and again after encoding; an encoding that overlapped the start of an OCR job is
  thrown away and the cached picture is dropped, so the high-resolution capture and its download
  have the CPU and the Wi-Fi to themselves. Once the phone has fetched every photograph the
  preview runs again: the wait for the cloud (up to BASIRA_OCR_JOB_TIMEOUT) needs neither;
- serve an old picture as if it were live: a frame older than BASIRA_PREVIEW_STALE_S (camera lost,
  detector stopped or failing) is not served ("paused": "camera" or "stale"), and the cached
  picture is dropped;
- run on the detection thread or hold the detector's lock while encoding: encoding happens in the
  API request thread, at a lowered thread priority on Linux, one encode at a time, at most
  PREVIEW_MAX_FPS encodes per second for all phones together. Other requests get the cached
  encoding, or wait a bounded time (at most MAX_WAITERS of them) for the very first one, or are
  told "busy";
- store anything: the JPEG lives in memory until the next one replaces it, and nothing about the
  picture is logged.

Not bounded by this module: an encode that has already started runs to its end (a few ms at
480 px on the Pi, measured in /diagnostics as encode_median_ms); it cannot be interrupted, which is
why it runs at a lowered priority and outside every lock the detector or OCR uses.
"""

import base64
import secrets
import threading
import time

import cv2

from ..camera.frames import camera_state
from ..config import Config
from ..utils.threads import lower_thread_priority

ACTIVE_WINDOW_S = 3.0       # a phone that asked within this many seconds is "watching"
FIRST_ENCODE_WAIT_S = 0.5   # a request may wait this long for another request's encode
MAX_WAITERS = 4             # requests waiting at once; more are told "busy" at once


class PreviewDisabled(Exception):
    pass


class _Paused(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class PreviewService:
    def __init__(self, controller, enabled=None, max_fps=None, width=None, quality=None, stale_s=None,
                 clock=time.monotonic, wall=time.time, encode_wait_s=FIRST_ENCODE_WAIT_S,
                 max_waiters=MAX_WAITERS):
        self._controller = controller
        self.enabled = Config.PREVIEW_ENABLED if enabled is None else bool(enabled)
        self.max_fps = float(Config.PREVIEW_MAX_FPS if max_fps is None else max_fps)
        self.width = int(Config.PREVIEW_WIDTH if width is None else width)
        self.quality = int(Config.PREVIEW_JPEG_QUALITY if quality is None else quality)
        self.stale_s = float(Config.PREVIEW_STALE_S if stale_s is None else stale_s)
        # New on every start of the glasses' software. Frame ids restart from 1 then, so the phone
        # must not take the new frame 5 for the frame 5 it already shows.
        self.session = secrets.token_hex(4)
        self._clock = clock
        self._wall = wall
        self._encode_wait_s = float(encode_wait_s)
        self._max_waiters = int(max_waiters)
        self._encode_lock = threading.Lock()     # at most one JPEG encode at a time
        self._state = threading.Condition()      # guards everything below
        self._cached = None                      # the last encoded frame: dict, see _encode
        self._generation = 0                     # +1 whenever the cached picture is dropped
        self._rounds = 0                         # +1 at the end of every encode attempt
        self._last_encode_at = None              # monotonic start of the last encode
        self._last_request_at = None
        self._waiters = 0
        self._encodes = 0
        self._discarded = 0                      # encodes thrown away (OCR began, picture dropped)
        self._served = 0
        self._paused = {}                        # reason -> count
        self._encode_ms = []                     # last 50 encode durations

    # ── public ─────────────────────────────────────────
    def snapshot(self, after=None, session=None):
        """The reply to GET /preview. `after` (+ `session`): the frame the phone already shows; when
        nothing newer is available the reply has "unchanged": true and no image (saves the Wi-Fi)."""
        if not self.enabled:
            raise PreviewDisabled("the live preview is turned off on the glasses (BASIRA_PREVIEW_ENABLED)")
        now = self._clock()
        with self._state:
            first = self._last_request_at is None or now - self._last_request_at > ACTIVE_WINDOW_S
            self._last_request_at = now
        if first:
            print("[Preview] A phone is viewing the live camera preview")     # never the image
        base = {"enabled": True, "max_fps": self.max_fps, "session": self.session,
                "stale_after_s": self.stale_s}
        try:
            self._check_ocr()
            cached = self._fresh_encoding(self._fresh_source())
            self._check_ocr()           # an OCR job may have begun while this request ran
        except _Paused as p:
            return self._paused_reply(base, p.reason)

        age = self._age(cached["info"])
        age = None if age is None else round(max(0.0, age), 2)
        reply = dict(base, paused=None, server_time=self._wall(), frame_id=cached["frame_id"],
                     width=cached["width"], height=cached["height"],
                     image_width=cached["image_width"], image_height=cached["image_height"],
                     objects=cached["objects"], age_s=age,
                     frame={k: v for k, v in cached["info"].items() if k != "processed_mono"},
                     encode_ms=cached["encode_ms"], bytes=cached["bytes"])
        shown = after is not None and after == cached["frame_id"] and (session is None or session == self.session)
        if shown:
            reply.update(unchanged=True, image=None)
        else:
            reply.update(unchanged=False, image=cached["image"])
            with self._state:
                self._served += 1
        return reply

    def status(self):
        """For GET /diagnostics: whether anyone is watching, and what it costs."""
        camera = getattr(self._controller, "camera", None)
        copies = getattr(camera, "ownership_copies", None)      # camera/frames.py contract
        with self._state:
            last = self._last_request_at
            samples = sorted(self._encode_ms)
            return {
                "camera_ownership_copies": copies if isinstance(copies, int) else None,
                "enabled": self.enabled, "max_fps": self.max_fps, "width": self.width,
                "jpeg_quality": self.quality, "stale_after_s": self.stale_s,
                "active": last is not None and self._clock() - last <= ACTIVE_WINDOW_S,
                "encodes": self._encodes, "discarded_encodes": self._discarded,
                "images_served": self._served,
                "paused_for_ocr": self._paused.get("ocr", 0) + self._paused.get("ocr_unknown", 0),
                "paused": dict(self._paused),
                "encode_median_ms": samples[len(samples) // 2] if samples else None,
                "last_bytes": self._cached["bytes"] if self._cached else None,
                "cached_frame_id": self._cached["frame_id"] if self._cached else None,
            }

    # ── internals ──────────────────────────────────────
    def _paused_reply(self, base, reason):
        with self._state:
            self._paused[reason] = self._paused.get(reason, 0) + 1
            if reason != "busy":
                # OCR, a lost camera or a stopped detector: the old picture must not come back
                # later as if it were current.
                self._cached = None
                self._generation += 1
        return dict(base, paused=reason, server_time=self._wall(), image=None, frame_id=None,
                    objects=[], unchanged=False)

    def _check_ocr(self):
        """Fail closed: an OCR state that cannot be read counts as a reading in progress."""
        jobs = getattr(self._controller, "ocr_jobs", None)
        if jobs is None:
            return                          # these glasses have no OCR jobs at all
        try:
            active = jobs.active_job()
        except Exception:
            raise _Paused("ocr_unknown")
        if active is None:
            return
        if isinstance(active, dict) and active.get("photos_fetched") is True and active.get("cloud_allowed") is True:
            return                          # only the cloud is working now
        raise _Paused("ocr")

    def _age(self, info):
        """Seconds since the frame was processed, None when unknown. By the monotonic clock when the
        detector gives it: a correction of the wall clock must not make a live picture look stale,
        or a frozen one look live."""
        if info.get("processed_mono") is not None:
            return self._clock() - info["processed_mono"]
        processed_at = info.get("processed_at")
        return None if processed_at is None else self._wall() - processed_at

    def _fresh_source(self):
        """The detector's last processed frame, if it is recent enough to be called live."""
        detector = getattr(self._controller, "detector", None)
        getter = getattr(detector, "preview_source", None)
        source = getter() if callable(getter) else None
        if source is None:
            raise _Paused("no_frame")
        age = self._age(source[3] or {})
        if age is None or age > self.stale_s:
            camera = getattr(self._controller, "camera", None)
            lost = camera is not None and not camera_state(camera)["connected"]
            raise _Paused("camera" if lost else "stale")
        return source

    def _usable_cache_locked(self, frame_id):
        """The cached encoding, when it may be served instead of encoding `frame_id` now."""
        cached = self._cached
        if cached is None:
            return None
        if cached["frame_id"] >= frame_id:
            return cached                   # this frame (or a newer one) is already encoded
        if self._last_encode_at is not None and self._clock() - self._last_encode_at < 1.0 / self.max_fps:
            return cached                   # the global rate limit, all phones together
        return None

    def _fresh_encoding(self, source):
        with self._state:
            cached = self._usable_cache_locked(source[1])
        if cached is not None:
            return cached
        if not self._encode_lock.acquire(blocking=False):
            return self._wait_for_other_encode()
        try:
            # Time has passed and other requests may have run: look at everything again.
            self._check_ocr()
            frame, frame_id, objects, info = self._fresh_source()   # the newest frame now
            with self._state:
                cached = self._usable_cache_locked(frame_id)
                if cached is not None:
                    return cached
                now = self._clock()
                if self._last_encode_at is not None and now - self._last_encode_at < 1.0 / self.max_fps:
                    raise _Paused("busy")              # picture just dropped; the limit still holds
                self._last_encode_at = now             # reserved BEFORE encoding: the limit holds
                generation = self._generation
            lower_thread_priority()
            encoded = self._encode(frame, frame_id, objects, info)
            try:
                self._check_ocr()
                overlapped = None
            except _Paused as p:
                overlapped = p.reason
            with self._state:
                self._encodes += 1
                self._encode_ms = (self._encode_ms + [encoded["encode_ms"]])[-50:]
                if overlapped or generation != self._generation:
                    self._discarded += 1        # never published: OCR began or the picture was dropped
                    raise _Paused(overlapped or "invalidated")
                if self._cached is not None and self._cached["frame_id"] >= encoded["frame_id"]:
                    self._discarded += 1        # a newer frame is cached: never replace it
                    return self._cached
                self._cached = encoded
            return encoded
        finally:
            with self._state:
                self._rounds += 1
                self._state.notify_all()
            self._encode_lock.release()

    def _wait_for_other_encode(self):
        """Another request is encoding: serve the cache, or wait a bounded time for that encode."""
        with self._state:
            if self._cached is not None:
                return self._cached
            if self._waiters >= self._max_waiters:
                raise _Paused("busy")
            self._waiters += 1
            start = self._rounds
            try:
                self._state.wait_for(lambda: self._rounds != start, timeout=self._encode_wait_s)
            finally:
                self._waiters -= 1
            if self._cached is None:
                raise _Paused("busy")
            return self._cached

    def _encode(self, frame, frame_id, objects, info):
        started = time.perf_counter()
        height, width = frame.shape[:2]
        if width > self.width:
            out_w = self.width
            out_h = max(1, round(height * self.width / width))
            small = cv2.resize(frame, (out_w, out_h), interpolation=cv2.INTER_AREA)
        else:
            small, out_w, out_h = frame, width, height
        ok, jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        if not ok:
            raise RuntimeError("JPEG encoding of the preview failed")
        data = jpeg.tobytes()
        return {
            "frame_id": frame_id, "width": width, "height": height,
            "image_width": out_w, "image_height": out_h,
            "image": base64.b64encode(data).decode("ascii"), "bytes": len(data),
            "objects": objects, "info": info,
            "encode_ms": round((time.perf_counter() - started) * 1000, 2),
        }
