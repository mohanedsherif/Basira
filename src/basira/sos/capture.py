"""
sos/capture.py — A current photo for the SOS, from the frame source Basira already runs.

The camera is never opened a second time: frames come from the shared frame
source (camera/mjpeg.py or camera/picamera.py) that detection also reads, so
detection is not disturbed. A buffered frame is used only if it arrived within
Config.SOS_PHOTO_MAX_AGE seconds; otherwise we wait up to Config.SOS_PHOTO_TIMEOUT
for a new one. An old frame is never sent as if it were current — the SOS then
goes out as text with an explicit "photo unavailable" note.

The JPEG lives only in memory (no temporary files) and is dropped after sending.
Telegram's sendPhoto limits (core.telegram.org/bots/api#sendphoto): at most 10 MB,
width + height at most 10000, aspect ratio at most 20.

After each capture(), `last_error` says why there is no photo:
    no_camera | stale_frame | camera_error | encode_failed | too_large | None
"""

import time

import cv2

TELEGRAM_PHOTO_MAX_BYTES = 10 * 1024 * 1024
TELEGRAM_PHOTO_MAX_RATIO = 20


class FramePhotoCapture:
    def __init__(self, frame_source, timeout=None, max_age=None, max_side=None,
                 clock=time.monotonic, sleep=time.sleep):
        from ..config import Config
        self.source   = frame_source
        self.timeout  = Config.SOS_PHOTO_TIMEOUT if timeout is None else timeout
        self.max_age  = Config.SOS_PHOTO_MAX_AGE if max_age is None else max_age
        self.max_side = Config.SOS_PHOTO_MAX_SIDE if max_side is None else max_side
        self.clock    = clock
        self.sleep    = sleep
        self.last_error = None

    def capture(self):
        """JPEG bytes of a current frame, or None (no camera / only stale frames / timeout)."""
        deadline = self.clock() + self.timeout
        self.last_error = None
        while True:
            frame, why = self._fresh_frame()
            if frame is not None:
                jpeg = self.encode(frame)
                if jpeg is None and self.last_error is None:
                    self.last_error = "encode_failed"
                return jpeg
            if self.clock() >= deadline:
                self.last_error = why
                return None
            self.sleep(0.05)

    def _fresh_frame(self):
        try:
            frame, arrived = self.source.get_frame_with_time()
        except Exception as e:
            print(f"[SOS] Camera read failed: {type(e).__name__}")
            return None, "camera_error"
        if frame is None or arrived is None:
            return None, "no_camera"
        if self.clock() - arrived > self.max_age:
            return None, "stale_frame"
        return frame, None

    def encode(self, frame):
        if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim not in (2, 3):
            return None
        h, w = frame.shape[:2]
        if max(h, w) / max(1, min(h, w)) > TELEGRAM_PHOTO_MAX_RATIO:
            return None
        if max(h, w) > self.max_side:
            scale = self.max_side / max(h, w)
            frame = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))),
                               interpolation=cv2.INTER_AREA)
        try:
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        except cv2.error:
            return None
        if not ok:
            return None
        if buf.size > TELEGRAM_PHOTO_MAX_BYTES:
            self.last_error = "too_large"
            return None
        return buf.tobytes()
