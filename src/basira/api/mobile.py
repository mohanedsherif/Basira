"""
api/mobile.py — Local WiFi API for the Basira mobile app (mobile/).

The phone and the Pi must be on the same network. Every request needs the
pairing code printed at startup (or: python -m basira.api.mobile):
    Authorization: Bearer <code>
Wrong codes are rate-limited per client address (AuthLimiter): after 5 failures
that address is refused (429) for 30 s, doubling up to 15 min, without the code
even being checked. Other addresses — the paired phone — are not affected.

    GET    /api/info                     {"name", "faces", "camera"}
    GET    /api/faces                    {"people": [{"name", "samples", "updated"}]}
    GET    /api/faces/photo?name=Ahmed   image/jpeg (newest saved face photo; may pass &code=)
    POST   /api/faces                    {"name", "image": <base64 JPEG>} -> {"result", "message"}
    POST   /api/faces/capture            {"name"} — save the face the glasses see now
    DELETE /api/faces?name=Ahmed         {"removed": n}

    SOS (sos/; the wearer who owns this device is the only owner):
    POST   /api/sos                      {"language": "en"|"ar", "idempotency_key",
                                          "location": {"latitude", "longitude", "accuracy_m", "age_seconds"}}
                                         (location optional) → 202 accepted,
                                         200 same key again (original event), 429 cooldown,
                                         503 unavailable, 400 invalid input
    GET    /api/sos/status               {"available", "cooldown_remaining", "delivery_failing", "last_event", ...}
    GET    /api/sos/history?limit=20&before=<cursor>   {"events": [...newest first], "next_cursor"}
    GET    /api/sos/events/<id>          {"event": {...}}, 404 when unknown
    GET    /api/sos/requests/<key>       {"event": {...}} created by that idempotency key, 404 if it never arrived
"""

import base64
import hmac
import json
import math
import os
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from ..config import Config
from ..sos.store import DEFAULT_OWNER
from ..vision.faces import ENROLL_OK, NO_FACE

MAX_BODY  = 12 * 1024 * 1024   # a phone photo as base64
MAX_SIDE  = 1280               # downscale big phone photos before detection
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O/1/I to mistype
_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9_-]{8,100}$")
_EVENT_ID = re.compile(r"^[0-9a-f-]{36}$")
SOS_HTTP_STATUS = {"accepted": 202, "duplicate": 200, "cooldown": 429, "unavailable": 503}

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


class AuthLimiter:
    """
    Wrong pairing codes per client address. Deliberately not global: a guesser
    locks out only its own address, never the phone that is already paired.
    """
    MAX_FAILURES = 5          # within WINDOW seconds
    WINDOW       = 60
    BASE_LOCK    = 30         # seconds; doubles with each lockout, up to MAX_LOCK
    MAX_LOCK     = 15 * 60
    MAX_TRACKED  = 1024       # addresses remembered at most (memory bound)

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._state = {}      # address -> [failures, window_start, locked_until, lockouts]

    def retry_after(self, address):
        """Seconds this address must still wait (0 = may try)."""
        with self._lock:
            st = self._state.get(address)
            return max(0.0, st[2] - self.clock()) if st else 0.0

    def failed(self, address):
        """Record a wrong code; returns the lockout in seconds that just started (0 if none)."""
        now = self.clock()
        with self._lock:
            if len(self._state) >= self.MAX_TRACKED and address not in self._state:
                self._prune(now)
            st = self._state.setdefault(address, [0, now, 0.0, 0])
            if now - st[1] > self.WINDOW:
                st[0], st[1] = 0, now
            st[0] += 1
            if st[0] < self.MAX_FAILURES:
                return 0
            lock = min(self.MAX_LOCK, self.BASE_LOCK * 2 ** st[3])
            st[0], st[1], st[2], st[3] = 0, now, now + lock, st[3] + 1
            return lock

    def succeeded(self, address):
        with self._lock:
            self._state.pop(address, None)

    def _prune(self, now):
        stale = [a for a, st in self._state.items() if st[2] <= now and now - st[1] > self.WINDOW]
        for a in stale:
            del self._state[a]
        if len(self._state) >= self.MAX_TRACKED:            # still full: forget the oldest
            oldest = min(self._state, key=lambda a: self._state[a][1])
            del self._state[oldest]


class MobileApi:
    """Request logic, separate from HTTP so it can be tested directly."""

    def __init__(self, faces, assistant=None, voice=None, code=None, sos=None, limiter=None):
        self.faces     = faces      # None when face recognition isn't installed
        self.assistant = assistant
        self.voice     = voice
        self.sos       = sos        # sos.SosService, optional
        self.code      = code or pairing_code()
        self.limiter   = limiter or AuthLimiter()
        # One pairing code per device and one wearer per device: an authorised
        # request always acts for that wearer, never for an owner named by the client.
        self.owner     = DEFAULT_OWNER

    def authorized(self, header):
        token = (header or "").removeprefix("Bearer ").strip().upper()
        return hmac.compare_digest(token.encode(), self.code.encode())

    def handle(self, method, path, query, body):
        """Returns (status, content_type, bytes)."""
        route = (method, path)
        if route == ("GET", "/api/info"):
            camera = bool(self.assistant and self.assistant.streamer.get_frame() is not None)
            return self._json(200, {"name": "Basira", "faces": len(self.faces.names()) if self.faces else 0,
                                    "camera": camera})
        if path.startswith("/api/sos"):
            return self._sos(route, query, body)
        if self.faces is None and path.startswith("/api/faces"):
            return self._json(503, {"error": "Face recognition is not installed on Basira"})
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

    def _sos(self, route, query, body):
        if route == ("POST", "/api/sos"):
            key = body.get("idempotency_key")
            if key is not None and not (isinstance(key, str) and _IDEMPOTENCY_KEY.match(key)):
                raise ValueError("idempotency_key must be 8-100 letters, digits, - or _")
            language = body.get("language")
            if language is not None and language not in ("en", "ar"):
                raise ValueError("language must be 'en' or 'ar'")
            if not self.sos:
                return self._json(503, self._sos_unavailable())
            # A bad or missing location is dropped by the service, never a reason to refuse an SOS
            result = self.sos.trigger("mobile_app", language, request_id=key, owner=self.owner,
                                      location=body.get("location"))
            data = result.to_dict()
            if not result.accepted:
                data["error"] = data["message"]
            return self._json(SOS_HTTP_STATUS[result.outcome], data)
        if route == ("GET", "/api/sos/status"):
            if not self.sos:
                return self._json(200, {**self._sos_unavailable(), "enabled": False, "configured": False,
                                        "available": False, "cooldown_active": False, "delivery_failing": False,
                                        "cooldown_remaining": 0, "last_event": None})
            return self._json(200, self.sos.status(self.owner))
        if route == ("GET", "/api/sos/history"):
            try:
                limit = int(query.get("limit", 20))
                before = int(query["before"]) if query.get("before") else None
            except ValueError:
                raise ValueError("limit and before must be numbers") from None
            if not self.sos:
                return self._json(200, {"events": [], "next_cursor": None})
            return self._json(200, self.sos.history(self.owner, limit, before))
        if route[0] == "GET" and route[1].startswith("/api/sos/requests/"):
            # Read-only: did the request with this key ever arrive? Never creates an event.
            key = route[1].removeprefix("/api/sos/requests/")
            event = self.sos.event_for_key(key, self.owner) if self.sos and _IDEMPOTENCY_KEY.match(key) else None
            if event is None:
                return self._json(404, {"error": "No SOS request with this key"})
            return self._json(200, {"event": event})
        if route[0] == "GET" and route[1].startswith("/api/sos/events/"):
            event_id = route[1].removeprefix("/api/sos/events/")
            event = self.sos.event(event_id, self.owner) if self.sos and _EVENT_ID.match(event_id) else None
            if event is None:
                return self._json(404, {"error": "No such SOS event"})
            return self._json(200, {"event": event})
        return self._json(404, {"error": "Not found"})

    @staticmethod
    def _sos_unavailable():
        message = "SOS is not running on Basira. Start the full Basira app (python -m basira)."
        return {"outcome": "unavailable", "accepted": False, "error_code": "sos_not_running",
                "unavailable_reason": "sos_not_running", "message": message, "error": message}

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
            def _send(self, status, ctype, data, headers=None):
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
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
                address = self.client_address[0]
                wait = api.limiter.retry_after(address)
                if wait > 0:                      # refused without checking the code
                    self._send(*MobileApi._json(429, {"error": "Too many wrong pairing codes. "
                                                               f"Try again in {math.ceil(wait)} s."}),
                               headers={"Retry-After": str(math.ceil(wait))})
                    return
                if not api.authorized(auth):
                    lock = api.limiter.failed(address)
                    if lock:                      # never log the code that was tried
                        print(f"[MobileAPI] Too many wrong pairing codes from {address} — "
                              f"blocked for {lock} s")
                    self._send(*MobileApi._json(401, {"error": "Wrong pairing code"}))
                    return
                api.limiter.succeeded(address)
                body = {}
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if length < 0:
                    self._send(*MobileApi._json(400, {"error": "Invalid Content-Length"}))
                    return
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
    ap = argparse.ArgumentParser(prog="python -m basira.api.mobile",
                                 description="Show the pairing code, or run only the mobile API.")
    ap.add_argument("--serve", action="store_true",
                    help="run the API alone (manage faces from the phone without the glasses)")
    args = ap.parse_args(argv)
    if not args.serve:
        print(f"Address:      http://{local_ip()}:{Config.MOBILE_API_PORT}")
        print(f"Pairing code: {pairing_code()}")
        return 0
    from ..vision.faces import FaceEngine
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
