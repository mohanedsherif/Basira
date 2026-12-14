"""
camera/streamer.py — Reads MJPEG stream from ESP32-CAM in background thread.
Always keeps latest_frame updated. Auto-reconnects on failure.
"""

import threading
import requests
import numpy as np
import cv2
import time
from urllib.parse import urlsplit, urlunsplit
from ..config import Config
from .frames import FrameBuffer

# A partial JPEG larger than this means the stream is not MJPEG; start over rather than grow.
MAX_BUFFER_BYTES = 4 * 1024 * 1024


class StreamerThread(FrameBuffer):
    def __init__(self, url):
        super().__init__()
        self.url          = url
        self._running     = False
        self._thread      = None
        self._configured  = False

    def start(self):
        self._running = True
        self._thread  = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=Config.STREAM_READ_TIMEOUT + 1.0)

    def _control_base_url(self):
        if Config.CAMERA_CONTROL_URL:
            return Config.CAMERA_CONTROL_URL.rstrip("/")

        parsed = urlsplit(self.url)
        host = parsed.hostname
        if not host:
            return ""
        netloc = host if parsed.scheme else host
        return urlunsplit((parsed.scheme or "http", netloc, "", "", "")).rstrip("/")

    def _control(self, variable, value):
        base_url = self._control_base_url()
        if not base_url:
            return
        url = f"{base_url}/control"
        requests.get(
            url,
            params={"var": variable, "val": str(value)},
            timeout=(0.5, 0.5),
        )

    def capture_high_resolution(self):
        """Take one still at OCR resolution and restore the live-stream settings.

        This intentionally runs only on an explicit OCR request. The ESP32 serves
        `/capture` from the same web server as `/control` in CameraWebServer.
        """
        base_url = self._control_base_url()
        if not base_url:
            raise RuntimeError("No ESP32 camera control URL is configured.")
        capture_url = Config.OCR_CAPTURE_URL or f"{base_url}/capture"
        try:
            self._control("framesize", Config.OCR_CAMERA_FRAMESIZE)
            self._control("quality", Config.OCR_CAMERA_JPEG_QUALITY)
            response = requests.get(capture_url, timeout=(2.0, Config.OCR_TIMEOUT))
            response.raise_for_status()
            image = cv2.imdecode(np.frombuffer(response.content, dtype=np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                raise RuntimeError("Camera returned an invalid still image.")
            return image
        finally:
            # Always return to the low-latency stream configuration, including on
            # timeout, corrupt image, or OCR cancellation.
            try:
                self._control("framesize", Config.CAMERA_FRAMESIZE)
                self._control("quality", Config.CAMERA_JPEG_QUALITY)
            except requests.RequestException as exc:
                print(f"[OCR] Could not restore stream settings: {exc}")

    def _configure_camera(self):
        if self._configured or not Config.AUTO_CONFIGURE_CAMERA:
            return
        try:
            self._control("framesize", Config.CAMERA_FRAMESIZE)
            self._control("quality", Config.CAMERA_JPEG_QUALITY)
            self._configured = True
            print(
                "[Stream] Camera tuned: "
                f"framesize={Config.CAMERA_FRAMESIZE}, "
                f"quality={Config.CAMERA_JPEG_QUALITY}"
            )
        except Exception as e:
            print(f"[Stream] Camera tuning skipped: {e}")

    def _run(self):
        while self._running:
            try:
                self._configure_camera()
                print(f"[Stream] Connecting to {self.url}")
                with requests.get(self.url, stream=True,
                                  timeout=(Config.STREAM_CONNECT_TIMEOUT,
                                           Config.STREAM_READ_TIMEOUT)) as stream:
                    self._read_stream(stream)
                self.connected = False
                if self._running:
                    # The server hung up cleanly; do not hammer it with instant reconnects.
                    self._record_reconnect()
                    time.sleep(Config.STREAM_RETRY_DELAY)
            except Exception as e:
                self.connected = False
                self.last_error = str(e)
                print(f"[Stream] Error: {e} - retrying fast...")
                if self._running:
                    self._record_reconnect()
                time.sleep(Config.STREAM_RETRY_DELAY)

    def _read_stream(self, stream):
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
                    if len(buf) > MAX_BUFFER_BYTES:
                        buf = b''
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
                    self._publish(frame)
                else:
                    self._record_capture_failure()      # a complete JPEG that does not decode
