"""
camera/sources.py — Camera adapters and the factory that selects one from the configuration.

    picamera2  Raspberry Pi CSI camera (libcamera stack), production
    opencv     webcam index or video file
    images     folder of still images (simulation)
    synthetic  generated test pattern, needs no file or device (simulation)
    mjpeg      ESP32-CAM stream, see camera/streamer.py

All frames are BGR uint8, which is what OpenCV and Ultralytics expect. Each adapter keeps
its device code to itself; hardware libraries are imported only when that adapter opens,
so the rest of Basira runs anywhere.
"""

import os
import threading
import time
from collections import deque
from concurrent.futures import CancelledError
from pathlib import Path

import cv2
import numpy as np

from ..config import Config
from .frames import CameraUnavailable, FrameBuffer
from .streamer import StreamerThread

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".bmp")


class CaptureCancelled(RuntimeError):
    """The reading was cancelled (or ran out of time) while its photographs were being taken."""


def _check_cancelled(cancelled):
    if cancelled is not None and cancelled():
        raise CaptureCancelled("the reading was cancelled")


def _pause(seconds, cancelled=None):
    """Sleep that ends early, with CaptureCancelled, when the reading is cancelled."""
    until = time.monotonic() + seconds
    while True:
        _check_cancelled(cancelled)
        left = until - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(left, 0.05))


class CaptureCamera(FrameBuffer):
    """Reader thread with open/read/close hooks, reopening the device after failures.

    `_read` returns a BGR frame, or None to report a failed capture. MAX_READ_FAILURES
    failures in a row close and reopen the device. CameraUnavailable stops the thread and
    leaves the reason in `last_error`.
    """

    MAX_READ_FAILURES = 5
    # A healthy reader comes round at least every few seconds, whatever the camera does: every wait
    # in it is bounded. Longer than this, it hangs inside the camera stack, which only a restart of
    # the process cures (headless.py then withholds the systemd watchdog ping).
    READER_STUCK_S = 30.0

    def __init__(self, name):
        super().__init__()
        self.name     = name
        self.finished = False      # a non-looping recording reached its end
        self.fatal    = False
        self._running = False
        self._thread  = None
        self._reader_tick = None   # monotonic time the reader thread last came round

    @property
    def reader_stuck(self):
        tick = self._reader_tick
        return bool(self._running and tick is not None and time.monotonic() - tick > self.READER_STUCK_S)

    def start(self):
        self._running = True
        self._reader_tick = time.monotonic()
        self._thread  = threading.Thread(target=self._run, daemon=True, name=f"camera-{self.name}")
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)

    def capture_high_resolution(self):
        """Still for OCR. Sources without a separate still mode return the live frame."""
        frame = self.get_frame()
        if frame is None:
            raise RuntimeError("No camera frame is available yet.")
        return frame

    def capture_still(self, timeout=None):
        """Fresh still for OCR: (frame, info). The frame is one published AFTER this call, never
        the one already waiting in the slot, so a frozen camera cannot hand OCR an old picture.
        Sources with a separate still mode (CSI) override this."""
        timeout = Config.OCR_CAPTURE_TIMEOUT if timeout is None else timeout
        started = time.monotonic()
        _, before, _ = self.get_latest(copy=False)
        while True:
            frame, frame_id, published = self.get_latest()
            if frame is not None and frame_id > before:
                return frame, {"source": "live_frame", "fresh": True, "autofocus": "unsupported",
                               "interruption_ms": 0, "frame_age_ms": int((time.monotonic() - published) * 1000),
                               "wait_ms": int((time.monotonic() - started) * 1000), "frame_id": frame_id}
            if time.monotonic() - started > timeout:
                raise RuntimeError(f"No fresh camera frame within {timeout:g} s; the camera may be frozen.")
            time.sleep(0.02)

    def capture_burst(self, count, interval_s, timeout=None, cancelled=None):
        """count fresh stills, at least interval_s apart: [(frame, info), ...]. Each one is a frame
        published after the previous one was taken (capture_still), so none repeats or predates
        the request. `cancelled`: a callable; once it returns True the burst stops with
        CaptureCancelled. Sources with a still mode (CSI) override this."""
        shots = []
        for index in range(int(count)):
            _pause(max(0.0, float(interval_s)) if index else 0.0, cancelled)
            frame, info = self.capture_still(timeout)
            if shots and info.get("frame_id") is not None and info["frame_id"] == shots[-1][1].get("frame_id"):
                raise RuntimeError("the camera returned the same frame twice")
            shots.append((frame, dict(info, index=index, captured_at=time.time())))
        return shots

    def _open(self):
        raise NotImplementedError

    def _read(self):
        raise NotImplementedError

    def _close(self):
        pass

    def _safe_close(self):
        try:
            self._close()
        except Exception as e:
            print(f"[Camera] {self.name} close failed: {e}")

    def _run(self):
        delay = Config.CAMERA_RETRY_DELAY
        while self._running and not self.finished:
            self._reader_tick = time.monotonic()
            try:
                self._open()
                print(f"[Camera] {self.name} opened")
                delay = Config.CAMERA_RETRY_DELAY
                self._capture_until_failure()
            except CameraUnavailable as e:
                self.last_error, self.fatal = str(e), True
                print(f"[Camera] {self.name} unavailable: {e}")
                self._running = False
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                print(f"[Camera] {self.name} error: {self.last_error}")
            finally:
                self.connected = False
                self._safe_close()
            if self._running and not self.finished:
                self._record_reconnect()
                time.sleep(delay)
                delay = min(delay * 2, 5.0)

    def _capture_until_failure(self):
        failures = 0
        while self._running and not self.finished:
            self._reader_tick = time.monotonic()
            frame = self._read()
            if frame is None:
                if self.finished:
                    return                  # end of a recording, not a failure
                self._record_capture_failure()
                failures += 1
                if failures >= self.MAX_READ_FAILURES:
                    raise RuntimeError(f"{failures} consecutive failed captures")
                continue
            failures = 0
            self._publish(frame)


class OpenCVCamera(CaptureCamera):
    """Webcam (integer source) or video file. Files are paced at their own frame rate so
    the pipeline sees what a live camera would deliver, including dropped frames."""

    def __init__(self, source=0, width=None, height=None, fps=None, loop=True):
        is_index = isinstance(source, int) or str(source).strip().isdigit()
        self.source = int(source) if is_index else str(source)
        self.is_file = not is_index
        super().__init__("video" if self.is_file else f"webcam{self.source}")
        self.width, self.height = width or Config.CAMERA_WIDTH, height or Config.CAMERA_HEIGHT
        self.fps  = fps or Config.CAMERA_FPS
        self.loop = loop
        self._cap = None
        self._next_frame_at = 0.0

    def _open(self):
        if self.is_file:
            if not Path(self.source).is_file():
                raise CameraUnavailable(f"Video file not found: {self.source}")
            self._cap = cv2.VideoCapture(self.source)
        else:
            backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY
            self._cap = cv2.VideoCapture(self.source, backend)
            self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            self._cap.set(cv2.CAP_PROP_FPS, self.fps)
            self._cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if not self._cap.isOpened():
            raise RuntimeError(f"cv2.VideoCapture could not open {self.source!r}")
        if self.is_file:
            self.fps = self._cap.get(cv2.CAP_PROP_FPS) or self.fps
        self._next_frame_at = time.monotonic()

    def _read(self):
        if self.is_file:
            wait = self._next_frame_at - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._next_frame_at = max(self._next_frame_at + 1.0 / self.fps, time.monotonic())
        ok, frame = self._cap.read()
        if ok:
            return frame
        if self.is_file:
            if self.loop:
                self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = self._cap.read()
                if ok:
                    return frame
            self.finished = True
        return None

    def _close(self):
        if self._cap is not None:
            self._cap.release()
            self._cap = None


class ImageFolderCamera(CaptureCamera):
    """Replays still images at a fixed rate."""

    def __init__(self, path, fps=None, loop=True):
        super().__init__("images")
        self.path = Path(path)
        self.fps  = fps or Config.CAMERA_FPS
        self.loop = loop
        self._files, self._index = [], 0

    def _open(self):
        if self.path.is_file():
            self._files = [self.path]
        elif self.path.is_dir():
            self._files = sorted(p for p in self.path.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
        if not self._files:
            raise CameraUnavailable(f"No images found at {self.path}")

    def _read(self):
        if self._index >= len(self._files):
            if not self.loop:
                self.finished = True
                return None
            self._index = 0
        time.sleep(1.0 / self.fps)
        frame = cv2.imread(str(self._files[self._index]))
        self._index += 1
        return frame


class SyntheticCamera(CaptureCamera):
    """Moving test pattern for runs with no recording at all."""

    def __init__(self, width=None, height=None, fps=None):
        super().__init__("synthetic")
        self.width, self.height = width or Config.CAMERA_WIDTH, height or Config.CAMERA_HEIGHT
        self.fps = fps or Config.CAMERA_FPS
        self._n = 0

    def _open(self):
        pass

    def _read(self):
        time.sleep(1.0 / self.fps)
        self._n += 1
        frame = np.full((self.height, self.width, 3), 60, np.uint8)
        x = (self._n * 5) % max(1, self.width - 80)
        cv2.rectangle(frame, (x, self.height // 3), (x + 80, self.height // 3 + 80), (0, 0, 255), -1)
        return frame


class Picamera2Camera(CaptureCamera):
    """Raspberry Pi CSI camera through Picamera2 / libcamera.

    Picamera2's "RGB888" format is laid out B, G, R in memory, so `capture_array` already
    returns the BGR order OpenCV uses and no conversion is needed.

    Every call that waits for the camera has a time limit. Without one Picamera2 waits for ever when
    the sensor stops delivering, and a photograph that hangs while holding _device_lock would keep
    the live video, and so obstacle detection, frozen. A call that timed out stays in Picamera2's
    job queue, where it would block everything after it (also stop()), so it is flushed first.
    """

    MODE_SWITCH_TIMEOUT = 3.0      # s: one switch between the live and the still mode

    def __init__(self, width=None, height=None, fps=None, camera_num=None):
        super().__init__("picamera2")
        self.width, self.height = width or Config.CAMERA_WIDTH, height or Config.CAMERA_HEIGHT
        self.fps        = fps or Config.CAMERA_FPS
        self.camera_num = Config.CAMERA_NUM if camera_num is None else camera_num
        self._cam       = None
        self._device_lock = threading.Lock()   # capture vs. mode switch for OCR stills
        self._still_config = None
        self._video_config = None
        self._reopen_needed = False            # a capture could not restore the video mode
        self._live_shape = None                # shape of the live frames since the camera opened
        self._paused_at = None                 # monotonic: a capture paused live video, no frame since
        # Every OCR still pauses the live video (mode switch): how long each pause lasted, in ms.
        # Measured, never assumed; shown in diagnostics so the loss of hazard coverage is visible.
        self.still_interruptions_ms = deque(maxlen=50)
        # The same pauses as the detector feels them: until the next live frame was delivered.
        self.still_recovery_ms = deque(maxlen=50)
        self.still_captures = self.still_recoveries = 0     # totals: the lists keep the last 50
        # What the live frames are, optically: sensor model, sensor mode and the sensor area
        # (ScalerCrop, full-resolution pixels) scaled into each frame. Set when the camera opens;
        # the spec-based distance needs it, because a cropped mode magnifies the image.
        self.optics = None

    def _open(self):
        try:
            from picamera2 import Picamera2
        except ImportError as e:
            raise CameraUnavailable(
                "Picamera2 is not importable. On Raspberry Pi OS: sudo apt install python3-picamera2 "
                f"and create the venv with --system-site-packages ({e})"
            ) from e

        cameras = Picamera2.global_camera_info()
        if len(cameras) <= self.camera_num:
            # A ribbon can be reseated, so keep retrying rather than treating this as fatal.
            raise RuntimeError(f"No CSI camera at index {self.camera_num} (found {len(cameras)})")

        self._cam = Picamera2(self.camera_num)
        sensor_size = parse_size(Config.CAMERA_SENSOR_SIZE)
        transform = self._transform()
        config = self._cam.create_video_configuration(
            main={"size": (self.width, self.height), "format": "RGB888"},
            transform=transform,
            controls={"FrameRate": float(self.fps)},
            queue=False,    # always hand back the newest frame, never a queued one
            sensor={"output_size": sensor_size} if sensor_size else {},
        )
        self._cam.configure(config)
        self._video_config = config
        self._reopen_needed = False
        self._live_shape = None
        self._still_config = self._cam.create_still_configuration(
            main={"size": (Config.CAMERA_STILL_WIDTH, Config.CAMERA_STILL_HEIGHT), "format": "RGB888"},
            transform=transform,
        )
        self._cam.start()
        if "AfMode" in self._cam.camera_controls:
            self._cam.set_controls({"AfMode": 2})     # continuous autofocus (Camera Module 3)
        model = str(cameras[self.camera_num].get("Model", "unknown"))
        self.optics = self._read_optics(model, config)
        crop = self.optics.get("scaler_crop")
        print(f"[Camera] CSI sensor: {model} {self.width}x{self.height}@{self.fps}"
              f" | sensor mode {self.optics.get('sensor_size') or 'auto'}"
              f" | sensor area {crop[2]}x{crop[3]} at ({crop[0]}, {crop[1]})" if crop else
              f"[Camera] CSI sensor: {model} {self.width}x{self.height}@{self.fps} | sensor area unknown")

    @staticmethod
    def _transform():
        """BASIRA_CAMERA_ROTATION as a libcamera Transform, done by the ISP at no CPU cost. The same
        transform goes to the video and the still configuration, so OCR stills are upright too."""
        from libcamera import Transform     # ships with python3-picamera2
        if Config.CAMERA_ROTATION == 180:
            return Transform(hflip=1, vflip=1)
        if Config.CAMERA_ROTATION == 0:
            return Transform()
        raise CameraUnavailable(f"BASIRA_CAMERA_ROTATION must be 0 or 180, not {Config.CAMERA_ROTATION}")

    def _read_optics(self, model, config):
        """Sensor mode and ScalerCrop actually in use, read back from libcamera (never assumed).
        Missing values stay None, and the spec-based distance then stays off."""
        optics = {"model": model, "frame_size": (self.width, self.height),
                  "sensor_size": None, "scaler_crop": None}
        try:
            sensor = (self._cam.camera_configuration() or {}).get("sensor") or {}
            size = sensor.get("output_size")
            optics["sensor_size"] = tuple(int(v) for v in size) if size else None
        except Exception as e:          # an older picamera2: report, do not fail the camera
            print(f"[Camera] sensor mode unknown: {e}")
        try:
            crop = self._cam.capture_metadata(wait=Config.CAMERA_READ_TIMEOUT).get("ScalerCrop")
            optics["scaler_crop"] = tuple(int(v) for v in crop) if crop else None
        except Exception as e:
            self._flush(self._cam)
            print(f"[Camera] sensor area unknown: {e}")
        return optics

    def _read(self):
        if self._reopen_needed:
            # The video mode could not be restored after an OCR burst: reopen the camera rather
            # than run detection on still-mode frames (the reader thread reconnects on this error).
            raise RuntimeError("the video mode was not restored after an OCR capture")
        with self._device_lock:
            try:
                frame = self._cam.capture_array("main", wait=Config.CAMERA_READ_TIMEOUT)
            except (TimeoutError, CancelledError):
                self._flush(self._cam)
                return None
        if self._validated(frame) is None:
            return None
        if self._live_shape is None:
            self._live_shape = frame.shape
        elif frame.shape != self._live_shape:
            self._reopen_needed = True         # still-size frames must never reach the detector
            return None
        if self._paused_at is not None:
            self.still_recovery_ms.append(int((time.monotonic() - self._paused_at) * 1000))
            self.still_recoveries += 1
            self._paused_at = None
        return frame

    def _validated(self, frame):
        if frame is None or frame.ndim != 3 or frame.shape[2] != 3:
            return None
        return frame

    @staticmethod
    def _flush(cam):
        """Drop the calls Picamera2 still has queued after one of them timed out."""
        flush = getattr(cam, "cancel_all_and_flush", None)
        if flush is None:
            return
        try:
            flush()
        except Exception as e:
            print(f"[Camera] could not clear the camera's job queue: {type(e).__name__}: {e}")

    def _still_session(self, cam, capture, restore_always, has_af=False):
        """Run capture() with the device to ourselves, and hand it back in the live configuration
        whatever happens: success, cancellation, time-out or any other error. Returns
        (what capture returned, how long live video was paused in ms).

        restore_always: capture() leaves the still mode on (otherwise Picamera2 itself switches back
        on success and only a failure needs restoring here). A camera that cannot be restored is
        reopened by the reader thread rather than left in the still mode."""
        with self._device_lock:
            if self._cam is not cam:
                raise RuntimeError("the camera was reopened before the photograph could be taken")
            started = time.monotonic()
            self._paused_at = started
            self.capturing_still = True
            clean = False
            try:
                result = capture()
                clean = True
            finally:
                if not clean:
                    self._flush(cam)
                if restore_always or not clean:
                    self._restore_video(cam)
                if has_af:
                    try:
                        cam.set_controls({"AfMode": 2})            # back to continuous for live video
                    except Exception as e:
                        print(f"[Camera] could not restore continuous autofocus: {e}")
                paused = int((time.monotonic() - started) * 1000)
                self.still_interruptions_ms.append(paused)
                self.still_captures += 1
                self.capturing_still = False
        return result, paused

    def _restore_video(self, cam):
        try:
            cam.switch_mode(self._video_config, wait=self.MODE_SWITCH_TIMEOUT)
        except Exception as e:
            self._flush(cam)
            self._reopen_needed = True
            print(f"[Camera] could not restore the video mode after OCR, reopening: {type(e).__name__}: {e}")

    def capture_high_resolution(self):
        cam = self._cam
        if cam is None:
            raise RuntimeError("CSI camera is not running.")
        frame, _ = self._still_session(
            cam, lambda: cam.switch_mode_and_capture_array(self._still_config, "main",
                                                           wait=Config.OCR_CAPTURE_TIMEOUT),
            restore_always=False)
        if self._validated(frame) is None:
            raise RuntimeError("CSI camera returned an invalid still image.")
        return frame

    # libcamera AfState: 0 idle, 1 scanning, 2 focused, 3 failed.
    AF_FOCUSED, AF_FAILED, AF_SCANNING = 2, 3, 1

    def _autofocus(self, cam):
        """One autofocus scan (Camera Module 3), bounded by OCR_AUTOFOCUS_TIMEOUT. Returns
        (outcome, lens_position, ms). Never raises: a failed scan still lets the capture go ahead."""
        started = time.monotonic()
        deadline = started + Config.OCR_AUTOFOCUS_TIMEOUT
        lens, outcome, seen_scanning, frames = None, "timeout", False, 0
        try:
            cam.set_controls({"AfMode": 1, "AfTrigger": 0})        # auto mode, start a scan
            while time.monotonic() < deadline:
                metadata = cam.capture_metadata(wait=Config.CAMERA_READ_TIMEOUT) or {}
                frames += 1
                state = metadata.get("AfState")
                lens = metadata.get("LensPosition", lens)
                seen_scanning = seen_scanning or state == self.AF_SCANNING
                # Metadata from before the trigger can still say "focused": wait for the scan.
                if state in (self.AF_FOCUSED, self.AF_FAILED) and (seen_scanning or frames >= 4):
                    outcome = "focused" if state == self.AF_FOCUSED else "failed"
                    break
        except Exception as e:
            outcome = f"error: {type(e).__name__}"
        return outcome, (float(lens) if isinstance(lens, (int, float)) else None), \
            int((time.monotonic() - started) * 1000)

    def _switch_and_capture(self, cam, config, timeout):
        """Switch to the still mode, take one request, switch back. (frame, metadata)."""
        capture_request = getattr(cam, "switch_mode_and_capture_request", None)
        if capture_request is None:                 # older picamera2: no metadata
            return cam.switch_mode_and_capture_array(config, "main", wait=timeout), {}
        request = capture_request(config, wait=timeout)
        try:
            return request.make_array("main"), dict(request.get_metadata() or {})
        finally:
            request.release()

    def capture_still(self, timeout=None):
        """OCR still in the still mode (BASIRA_CAMERA_STILL_WIDTH x HEIGHT), after a bounded
        autofocus scan. The live video pauses during the mode switch; the pause is measured and
        kept in still_interruptions_ms. Continuous autofocus is restored whatever happens."""
        cam = self._cam
        if cam is None:
            raise RuntimeError("CSI camera is not running.")
        timeout = Config.OCR_CAPTURE_TIMEOUT if timeout is None else timeout
        info = {"source": "still_mode", "fresh": True, "autofocus": "unsupported"}
        has_af = "AfMode" in getattr(cam, "camera_controls", {})
        lens = None
        if has_af and Config.OCR_AUTOFOCUS:
            info["autofocus"], lens, info["autofocus_ms"] = self._autofocus(cam)
        elif has_af:
            info["autofocus"] = "off"
        config = dict(self._still_config)
        controls = dict(config.get("controls") or {})
        if lens is not None and info["autofocus"] == "focused":
            controls.update(AfMode=0, LensPosition=lens)       # hold the focus just found
        config["controls"] = controls
        (frame, metadata), paused = self._still_session(
            cam, lambda: self._switch_and_capture(cam, config, timeout), restore_always=False, has_af=has_af)
        if self._validated(frame) is None:
            raise RuntimeError("CSI camera returned an invalid still image.")
        info["interruption_ms"] = paused
        for key in ("AfState", "LensPosition", "ExposureTime", "AnalogueGain", "Lux", "SensorTimestamp"):
            if key in metadata:
                value = metadata[key]
                info[key] = value if isinstance(value, (int, float)) else str(value)
        return frame, info

    def capture_burst(self, count, interval_s, timeout=None, cancelled=None):
        """count OCR stills of one reading target: ONE autofocus scan (in video mode, no pause),
        ONE switch to the still mode, count captures interval_s apart, ONE switch back.

        Live video, and so obstacle detection, is paused from the first switch to the end of the
        switch back. That pause is measured, kept in still_interruptions_ms, and returned in every
        shot's info. It is bounded: the burst stops taking photographs once `timeout` seconds have
        passed (at least one is always attempted), and BASIRA_OCR_CAPTURE_COUNT x INTERVAL is
        limited to 2 s by the configuration check. Each wait for the camera is bounded too, and a
        cancelled reading ends the burst at once (`cancelled`, see the base class). The live
        configuration is restored whatever happens (_still_session).

        Freshness: every frame comes from a request completed after the mode switch made by this
        call (queue=False, so no frame captured earlier is handed back), and sensor timestamps
        must strictly increase, so no frame is returned twice."""
        cam = self._cam
        if cam is None:
            raise RuntimeError("CSI camera is not running.")
        if not (hasattr(cam, "switch_mode") and hasattr(cam, "capture_request")):
            return super().capture_burst(count, interval_s, timeout, cancelled)   # very old picamera2
        timeout = Config.OCR_CAPTURE_TIMEOUT if timeout is None else timeout
        count, interval_s = max(1, int(count)), max(0.0, float(interval_s))
        common = {"source": "still_burst", "fresh": True, "autofocus": "unsupported"}
        has_af = "AfMode" in getattr(cam, "camera_controls", {})
        lens = None
        if has_af and Config.OCR_AUTOFOCUS:
            common["autofocus"], lens, common["autofocus_ms"] = self._autofocus(cam)
        elif has_af:
            common["autofocus"] = "off"
        try:
            _check_cancelled(cancelled)                 # before touching the live configuration
        except CaptureCancelled:
            if has_af:
                cam.set_controls({"AfMode": 2})         # the scan above left it in one-shot mode
            raise
        controls = {}
        if lens is not None and common["autofocus"] == "focused":
            controls = {"AfMode": 0, "LensPosition": lens}      # all photographs at the focus just found
        config = cam.create_still_configuration(
            main={"size": (Config.CAMERA_STILL_WIDTH, Config.CAMERA_STILL_HEIGHT), "format": "RGB888"},
            transform=self._transform(), controls=controls, buffer_count=2, queue=False)

        def take():
            shots, last_stamp = [], None
            started = time.monotonic()
            cam.switch_mode(config, wait=self.MODE_SWITCH_TIMEOUT)
            common["switch_ms"] = int((time.monotonic() - started) * 1000)
            for index in range(count):
                if index:
                    due = shots[-1][1]["_taken"] + interval_s
                    if due - started > timeout:
                        break                           # bounded: keep what was taken
                    _pause(due - time.monotonic(), cancelled)
                _check_cancelled(cancelled)
                request = cam.capture_request(wait=Config.CAMERA_READ_TIMEOUT)
                try:
                    frame = request.make_array("main")
                    metadata = dict(request.get_metadata() or {})
                finally:
                    request.release()
                if self._validated(frame) is None:
                    raise RuntimeError("CSI camera returned an invalid still image.")
                stamp = metadata.get("SensorTimestamp")
                if isinstance(stamp, (int, float)) and last_stamp is not None and stamp <= last_stamp:
                    raise RuntimeError("the camera returned a frame that is not newer than the previous one")
                last_stamp = stamp if isinstance(stamp, (int, float)) else last_stamp
                info = dict(common, index=index, captured_at=time.time(), _taken=time.monotonic())
                for key in ("AfState", "LensPosition", "ExposureTime", "AnalogueGain", "Lux", "SensorTimestamp"):
                    if key in metadata:
                        value = metadata[key]
                        info[key] = value if isinstance(value, (int, float)) else str(value)
                shots.append((frame, info))
            return shots

        shots, paused = self._still_session(cam, take, restore_always=True, has_af=has_af)
        for _, info in shots:
            info.pop("_taken", None)
            info["interruption_ms"] = paused
        return shots

    def _close(self):
        cam, self._cam = self._cam, None
        if cam is None:
            return
        self._flush(cam)               # a call that timed out would otherwise block stop() for ever
        try:
            cam.stop()
        finally:
            cam.close()


def parse_size(text):
    """'2304x1296' -> (2304, 1296); empty or malformed -> None."""
    try:
        w, h = (int(v) for v in str(text).lower().split("x"))
    except ValueError:
        return None
    return (w, h) if w > 0 and h > 0 else None


def create_camera(backend=None, source=None):
    """Build the adapter chosen by BASIRA_CAMERA_BACKEND (or the arguments)."""
    backend = (backend or Config.CAMERA_BACKEND).strip().lower()
    source = Config.CAMERA_SOURCE if source is None else source

    if backend == "auto":
        suffix = Path(str(source)).suffix.lower()
        if Config.STREAM_URL:
            backend = "mjpeg"
        elif source and Path(str(source)).is_dir():
            backend = "images"
        elif suffix in IMAGE_SUFFIXES:
            backend = "images"
        else:
            backend = "opencv"

    if backend == "mjpeg":
        return StreamerThread(Config.STREAM_URL)
    if backend == "picamera2":
        return Picamera2Camera()
    if backend == "opencv":
        return OpenCVCamera(source or 0, loop=Config.CAMERA_LOOP)
    if backend == "images":
        return ImageFolderCamera(source, loop=Config.CAMERA_LOOP)
    if backend == "synthetic":
        return SyntheticCamera()
    raise ValueError(f"Unknown camera backend {backend!r}")


def source_mode(camera):
    """What the frames are, for the diagnostics view: LIVE (a camera looking at the world now),
    RECORDED (a video file or image folder being replayed) or SIMULATED (generated test frames); UNVERIFIED for a network stream.
    Decided from the adapter actually in use, never from a setting the user could leave wrong."""
    from .streamer import StreamerThread
    if isinstance(camera, Picamera2Camera):
        return {"mode": "LIVE", "backend": "picamera2", "source": "Raspberry Pi camera"}
    if isinstance(camera, OpenCVCamera):
        if camera.is_file:
            return {"mode": "RECORDED", "backend": "video file", "source": Path(str(camera.source)).name}
        return {"mode": "LIVE", "backend": "webcam", "source": f"webcam {camera.source}"}
    if isinstance(camera, ImageFolderCamera):
        return {"mode": "RECORDED", "backend": "image folder", "source": Path(str(camera.path)).name}
    if isinstance(camera, SyntheticCamera):
        return {"mode": "SIMULATED", "backend": "synthetic", "source": "generated test frames"}
    if isinstance(camera, StreamerThread):
        # Could be a phone camera or a replayed file (scripts/benchmarks/fake_mjpeg_server.py):
        # the glasses cannot tell, so they do not claim LIVE.
        return {"mode": "UNVERIFIED", "backend": "network stream", "source": "MJPEG stream"}
    return {"mode": "UNKNOWN", "backend": type(camera).__name__, "source": None}
