"""
Local MJPEG server that mimics the ESP32 `/stream` endpoint, for end-to-end tests
without camera hardware. It loops over a folder of images at a fixed FPS and can
drop the connection every N frames to exercise reconnect handling.

    python scripts/benchmarks/fake_mjpeg_server.py --images datasets/basira/eval/images --fps 15 --port 8081
    # then: BASIRA_STREAM_URL=http://127.0.0.1:8081/stream
"""

from __future__ import annotations

import argparse
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2

BOUNDARY = b"123456789000000000000987654321"


class FakeCamera:
    def __init__(self, frames_jpeg, fps=15.0, drop_every=0):
        self.frames = frames_jpeg
        self.fps = fps
        self.drop_every = drop_every
        self.frames_sent = 0
        self.connections = 0
        self.server = None
        self._stopped = threading.Event()

    @classmethod
    def from_images(cls, paths, size=(320, 240), **kw):
        frames = []
        for p in paths:
            img = cv2.imread(str(p))
            if img is not None:
                ok, buf = cv2.imencode(".jpg", cv2.resize(img, size), [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok:
                    frames.append(buf.tobytes())
        if not frames:
            raise ValueError("no images for fake camera")
        return cls(frames, **kw)

    def _handler(self):
        cam = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.startswith("/control"):
                    self.send_response(200)
                    self.end_headers()
                    return
                if not self.path.startswith("/stream"):
                    self.send_response(404)
                    self.end_headers()
                    return
                cam.connections += 1
                self.send_response(200)
                self.send_header("Content-Type",
                                 f"multipart/x-mixed-replace;boundary={BOUNDARY.decode()}")
                self.end_headers()
                sent_here, period = 0, 1.0 / cam.fps
                try:
                    while not cam._stopped.is_set():
                        jpg = cam.frames[cam.frames_sent % len(cam.frames)]
                        self.wfile.write(b"--" + BOUNDARY + b"\r\nContent-Type: image/jpeg\r\n"
                                         + f"Content-Length: {len(jpg)}\r\n\r\n".encode() + jpg + b"\r\n")
                        cam.frames_sent += 1
                        sent_here += 1
                        if cam.drop_every and sent_here >= cam.drop_every:
                            return            # simulate Wi-Fi drop
                        time.sleep(period)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return

        return Handler

    def start(self, host="127.0.0.1", port=0):
        self.server = ThreadingHTTPServer((host, port), self._handler())
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://{host}:{self.server.server_address[1]}/stream"

    def stop(self):
        """Simulate the camera vanishing: open streams stop sending and no new ones are accepted."""
        self._stopped.set()
        if self.server:
            self.server.shutdown()
            self.server.server_close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", required=True)
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument("--drop-every", type=int, default=0)
    args = ap.parse_args()
    paths = sorted(p for p in Path(args.images).rglob("*") if p.suffix.lower() in (".jpg", ".png"))
    cam = FakeCamera.from_images(paths, fps=args.fps, drop_every=args.drop_every)
    print(f"Serving {len(cam.frames)} frames at {cam.start(port=args.port)}  (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        cam.stop()


if __name__ == "__main__":
    main()
