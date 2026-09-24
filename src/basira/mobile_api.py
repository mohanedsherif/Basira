"""
mobile_api.py — Local WiFi API for the Basira mobile app (mobile/).

The phone and the Pi must be on the same network. Every request needs the
pairing code printed at startup (or: python -m basira.mobile_api):
    Authorization: Bearer <code>

    GET    /api/info                     {"name", "faces", "camera"}
    GET    /api/faces                    {"people": [{"name", "samples", "updated"}]}
    GET    /api/faces/photo?name=Ahmed   image/jpeg (newest saved face photo; may pass &code=)
    POST   /api/faces                    {"name", "image": <base64 JPEG>} -> {"result", "message"}
    POST   /api/faces/capture            {"name"} — save the face the glasses see now
    DELETE /api/faces?name=Ahmed         {"removed": n}
"""

import base64
import hmac
import json
import os
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from .config import Config
from .core.faces import ENROLL_OK, NO_FACE

MAX_BODY  = 12 * 1024 * 1024   # a phone photo as base64
MAX_SIDE  = 1280               # downscale big phone photos before detection
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O/1/I to mistype

MESSAGES = {
    "ok":        "Saved",
    "no_face":   "No face found. Use a clear, front-facing photo.",
    "too_small": "The face is too small. Use a closer photo.",
    "many":      "More than one face. Use a photo with only this person.",
}


def pairing_code():
    """The code the app must send; created once and kept in .runtime/."""
    path = Config.MOBILE_API_CODE_PATH
    try:
        with open(path, encoding="utf-8") as f:
            code = f.read().strip()
        if code:
            return code
    except OSError:
        pass
    code = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(code)
    return code


def local_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))     # no packet is sent; picks the LAN interface
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def decode_image(b64):
    if "," in b64[:100]:                    # tolerate "data:image/jpeg;base64,..."
        b64 = b64.split(",", 1)[1]
    img = cv2.imdecode(np.frombuffer(base64.b64decode(b64), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Not a valid image")
    h, w = img.shape[:2]
    if max(h, w) > MAX_SIDE:
        scale = MAX_SIDE / max(h, w)
        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    return img


def enroll_any_rotation(faces, img, name):
    """Phone photos sometimes arrive sideways (EXIF); try the other rotations."""
    result = faces.enroll(img, name)
    for rot in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180):
        if result != NO_FACE:
            break
        result = faces.enroll(cv2.rotate(img, rot), name)
    return result


class MobileApi:
    """Request logic, separate from HTTP so it can be tested directly."""

    def __init__(self, faces, assistant=None, voice=None, code=None):
        self.faces     = faces
        self.assistant = assistant
        self.voice     = voice
        self.code      = code or pairing_code()

    def authorized(self, header):
        token = (header or "").removeprefix("Bearer ").strip().upper()
        return hmac.compare_digest(token.encode(), self.code.encode())

    def handle(self, method, path, query, body):
        """Returns (status, content_type, bytes)."""
        route = (method, path)
        if route == ("GET", "/api/info"):
            camera = bool(self.assistant and self.assistant.streamer.get_frame() is not None)
            return self._json(200, {"name": "Basira", "faces": len(self.faces.names()),
                                    "camera": camera})
        if route == ("GET", "/api/faces"):
            return self._json(200, {"people": [
                {"name": n, "samples": c, "updated": ts} for n, c, ts in self.faces.people()]})
        if route == ("GET", "/api/faces/photo"):
            jpg = self.faces.thumbnail(query.get("name", ""))
            if jpg is None:
                return self._json(404, {"error": "No photo"})
            return 200, "image/jpeg", jpg
        if route == ("POST", "/api/faces"):
            name = self._name(body)
            result = enroll_any_rotation(self.faces, decode_image(str(body.get("image") or "")), name)
            return self._result(result, name)
        if route == ("POST", "/api/faces/capture"):
            name = self._name(body)
            if not self.assistant:
                return self._json(503, {"error": "Glasses camera is not running"})
            frame = self.assistant.current_view()
            if frame is None:
                return self._json(503, {"error": "No picture from the glasses yet"})
            result = self.faces.enroll(frame, name)
            if result == ENROLL_OK and self.voice:
                self.voice.say_text(f"Saved {name}", f"تمام، حفظت {name}")
            return self._result(result, name)
        if route == ("DELETE", "/api/faces"):
            name = query.get("name", "").strip()
            if not name:
                raise ValueError("Missing name")
            return self._json(200, {"removed": self.faces.forget(name)})
        return self._json(404, {"error": "Not found"})

    @staticmethod
    def _name(body):
        name = " ".join(str(body.get("name") or "").split())
        if not 0 < len(name) <= 40:
            raise ValueError("Name must be 1 to 40 characters")
        return name

    def _result(self, result, name):
        status = 200 if result == ENROLL_OK else 422
        if result == ENROLL_OK:
            print(f"[MobileAPI] Saved face of {name}")
        return self._json(status, {"result": result, "message": MESSAGES[result]})

    @staticmethod
    def _json(status, obj):
        return status, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False).encode("utf-8")


class MobileApiServer:
    def __init__(self, api, host=None, port=None):
        self.api    = api
        self.host   = Config.MOBILE_API_HOST if host is None else host
        self.port   = Config.MOBILE_API_PORT if port is None else port
        self.server = None

    def start(self):
        api = self.api

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, ctype, data):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")   # Expo web preview
                self.end_headers()
                self.wfile.write(data)

            def _dispatch(self, method):
                url = urlparse(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                auth = self.headers.get("Authorization")
                if url.path == "/api/faces/photo" and "code" in query:
                    auth = query["code"]          # <Image> on web can't send headers
                if not api.authorized(auth):
                    self._send(*MobileApi._json(401, {"error": "Wrong pairing code"}))
                    return
                body = {}
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    self._send(*MobileApi._json(413, {"error": "Photo too large"}))
                    return
                try:
                    if length:
                        body = json.loads(self.rfile.read(length))
                        if not isinstance(body, dict):
                            raise ValueError("Invalid JSON body")
                    self._send(*api.handle(method, url.path, query, body))
                except (ValueError, TypeError) as e:
                    self._send(*MobileApi._json(400, {"error": str(e)}))
                except Exception as e:
                    print(f"[MobileAPI] Error on {method} {url.path}: {e}")
                    self._send(*MobileApi._json(500, {"error": "Internal error"}))

            def do_GET(self):    self._dispatch("GET")
            def do_POST(self):   self._dispatch("POST")
            def do_DELETE(self): self._dispatch("DELETE")

            def do_OPTIONS(self):   # CORS preflight for the Expo web preview
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.end_headers()

            def log_message(self, fmt, *args):
                pass   # requests carry photos; keep the console readable

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True, name="mobile-api").start()
        print(f"[MobileAPI] Mobile app: address http://{local_ip()}:{self.server.server_address[1]}"
              f"  pairing code {api.code}")

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


def main(argv=None):
    import argparse
    import time
    ap = argparse.ArgumentParser(prog="python -m basira.mobile_api",
                                 description="Show the pairing code, or run only the mobile API.")
    ap.add_argument("--serve", action="store_true",
                    help="run the API alone (manage faces from the phone without the glasses)")
    args = ap.parse_args(argv)
    if not args.serve:
        print(f"Address:      http://{local_ip()}:{Config.MOBILE_API_PORT}")
        print(f"Pairing code: {pairing_code()}")
        return 0
    from .core.faces import FaceEngine
    if not FaceEngine.available():
        print("Face models missing. Run: python scripts/download_models.py")
        return 1
    server = MobileApiServer(MobileApi(FaceEngine()))
    server.start()
    print("Serving faces API only (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
