"""
api/server.py — Local control API for the mobile app. Standard library only.

Every route except /health and /pair needs "Authorization: Bearer <BASIRA_API_TOKEN>". Only
clients with a private, loopback or link-local address are served at all (403 otherwise),
whatever address the server is bound to.

This is plain HTTP, meant for the private network between the phone and the glasses. Anyone
on that network who can read the traffic can read the token (and so mute the glasses, change
the threshold or raise an SOS). Use it on a home or phone-hotspot network, never on public
Wi-Fi, and never forward the port to the internet.

Pairing a phone without typing the token: `basira-pair` on the Pi (or an already paired
client) calls POST /pairing/start and gets a 6-digit PIN, valid for API_PAIRING_SECONDS. The
phone sends it to POST /pair and receives the token. A PIN works once, and
PAIRING_MAX_ATTEMPTS wrong PINs close the window. Neither the PIN nor the token is logged.

    GET  /health                 liveness, no auth, reveals nothing
    GET  /health?challenge=<32 hex>  also no auth: {"ok", "service": "basira", "proof"}, where proof
                                 = HMAC-SHA256(key=API token, "basira-discovery-v1:" + challenge).
                                 The app looks for its glasses after an address change with this:
                                 a device that cannot answer with the right proof never receives
                                 the token. The proof does not reveal the token.
    POST /pairing/start          (auth) open a pairing window: {"pin", "expires_in"}
    POST /pair                   {"pin"} -> {"token"} while a window is open, no auth
    GET  /status                 camera, detector, voice and SOS state
    GET  /detections             current boxes and recent spoken alerts
    GET  /diagnostics            demonstration view: models, tracked objects, alert reasons, timings
    GET  /preview[?after=<id>&session=<s>]  optional live preview: the last processed frame as a small JPEG
                                 (base64) with the boxes of that same frame. Opt-in: 403
                                 preview_disabled unless BASIRA_PREVIEW_ENABLED=true; off in
                                 the app until switched on; no image while an OCR job is active
                                 or when the frame is stale (api/preview.py)
    POST /commands/<name>        read | summary | describe | mute
    POST /settings               {"language": ..., "confidence": ..., "voice_rate": ...}
    POST /sos                    {"request_id", "message", "latitude", "longitude", "accuracy_m",
                                 "location_at", "location_source", "location_status"}; a missing
                                 location never blocks the alert
    GET  /sos                    alert list (with recipients / accepted / acknowledged counts)
    GET  /sos/<id>               one alert with its history and per-recipient deliveries
    POST /sos/<id>/cancel        409 with the reason once any recipient's provider accepted it
    POST /sos/<id>/location      a better position after the alert (same fields as POST /sos)
    POST /sos/<id>/false-alarm   {"confirm": true}: tell the recipients that accepted it
    GET  /sos/contacts           emergency contacts (chat ids shown as their last 4 digits)
    POST /sos/contacts           {"name", "address": Telegram chat id}
    POST /sos/contacts/<id>      {"enabled": bool} and/or {"verified": true}
    POST /sos/contacts/<id>/test queue a test message (recorded only in dry run)
    DELETE /sos/contacts/<id>
    GET  /faces                  enrolled people
    DELETE /faces/<id>           forget a person
    GET  /voice                  voice assistant: availability and the current/last question
    POST /voice/start            record a spoken question on the glasses (409 while one runs)
    POST /voice/cancel           stop the current question

Text reading on the phone (audit_reports/MOBILE_OCR_API_CONTRACT.md). Same bearer token; the
picture and the result additionally need the job's claim token, issued to one worker per claim:
    GET  /ocr/capabilities           who reads (pi_easyocr | mobile_cloud | off), phones online, limits
    POST /ocr/request                {"english"} start a reading (same as /commands/read)
    POST /ocr/cancel                 cancel the reading in progress
    GET  /ocr/jobs                   active and recent jobs (text only; never images)
    GET  /ocr/jobs/<id>              one job
    POST /ocr/jobs/<id>/cancel
    POST /ocr/jobs/<id>/speak        read a finished job aloud again (explicit user request only)
    POST /ocr/worker/poll            {"worker_id", "providers", "wait_s"} long poll for pending jobs
    POST /ocr/jobs/<id>/claim        {"worker_id"} -> {"claim_token", "claim_expires_in", "job"}
    GET  /ocr/jobs/<id>/images       header X-Basira-Claim: <token> -> {"images": [{index, bytes, ...}]}
    GET  /ocr/jobs/<id>/images/<n>   header X-Basira-Claim: <token> -> image/jpeg (binary, no-store)
    GET  /ocr/jobs/<id>/image        the same for photograph 0 (older apps)
    POST /ocr/jobs/<id>/result       {"claim_token", "status", "provider", "lines", ...}
"""

import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
import socket
import sqlite3
import threading
import time
from urllib.parse import parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..config import Config
from ..services import sos as sos_service

MAX_BODY_BYTES = 64 * 1024
FACE_ID = re.compile(r"^[A-Za-z0-9_-]+$")
PIN_FORMAT = re.compile(r"^\d{6}$")
PAIRING_MAX_ATTEMPTS = 5
CORS_METHODS = frozenset(("GET", "POST", "DELETE"))
CORS_HEADERS = frozenset(("authorization", "content-type"))   # the web build runs no OCR worker
OCR_JOB_ID = re.compile(r"^[a-f0-9]{16}$")
DISCOVERY_CHALLENGE = re.compile(r"^[a-f0-9]{32}$")
DISCOVERY_CONTEXT = "basira-discovery-v1:"


def json_safe(value):
    """NaN and infinities (statistics with no samples yet) become null: strict JSON."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


def client_allowed(address):
    """Private, loopback and link-local clients only: the phone on the same Wi-Fi, never the
    internet. Carrier-grade NAT space (100.64/10) is not private and is refused."""
    try:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_link_local or ip.is_private


def bind_address(host):
    """BASIRA_API_HOST to a socket address: "lan" listens on every interface (clients are
    still filtered by client_allowed); empty or "localhost" means this machine only."""
    host = str(host or "").strip().lower()
    if host == "lan":
        return "0.0.0.0"
    if host in ("", "localhost"):
        return "127.0.0.1"
    return host


class Pairing:
    """One short pairing window at a time. Thread-safe; holds no secret beyond the PIN."""

    def __init__(self):
        self._lock = threading.Lock()
        self._pin = None
        self._expires = 0.0
        self._attempts = 0

    def start(self):
        with self._lock:
            self._pin = f"{secrets.randbelow(10**6):06d}"
            self._expires = time.monotonic() + Config.API_PAIRING_SECONDS
            self._attempts = 0
            return self._pin, Config.API_PAIRING_SECONDS

    def claim(self, pin):
        """'ok', 'closed' (no window, expired, used or locked) or 'wrong'."""
        with self._lock:
            if self._pin is None or time.monotonic() > self._expires:
                self._pin = None
                return "closed"
            if hmac.compare_digest(self._pin.encode(), pin.encode()):
                self._pin = None                  # one phone per PIN
                return "ok"
            self._attempts += 1
            if self._attempts >= PAIRING_MAX_ATTEMPTS:
                self._pin = None
            return "wrong"


class ApiError(Exception):
    def __init__(self, status, message, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def _number(value, name):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError(400, f"{name} must be a number")
    return float(value)


_SENT = object()      # a route that has already written its own (non-JSON) reply


class Handler(BaseHTTPRequestHandler):
    server_version = "Basira"
    sys_version = ""
    # Socket time-out: a phone that left the Wi-Fi in the middle of a photograph would otherwise
    # keep this request's thread, and the picture in memory, until TCP gives up (many minutes). It
    # limits each read and write, not the long poll (which waits without touching the socket).
    timeout = 30

    def log_message(self, fmt, *args):
        pass        # request lines can carry ids; the app logs what matters itself

    @property
    def controller(self):
        return self.server.controller

    def _cors_origin(self):
        """Return the request's explicitly trusted browser origin, if any."""
        origin = self.headers.get("Origin")
        if origin and origin in self.server.cors_origins:
            return origin
        return None

    def _cors_headers(self):
        origin = self._cors_origin()
        if not origin:
            return ()
        # Vary prevents a proxy from reusing an allowlisted response for another origin.
        return (("Access-Control-Allow-Origin", origin), ("Vary", "Origin"))

    def _reply(self, status, body):
        # allow_nan=False: a bare NaN is not JSON, and the app's JSON parser rejects the whole reply.
        payload = json.dumps(json_safe(body), ensure_ascii=False, default=str, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        for name, value in self._cors_headers():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def _reply_jpeg(self, data):
        """The OCR picture as raw bytes (no base64 on the Wi-Fi), never cached anywhere."""
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in self._cors_headers():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)
        return _SENT

    def _send_photo(self, jobs, job_id, index, data):
        """Write one OCR photograph and record how long the socket took and whether it broke."""
        started = time.monotonic()
        ok = False
        try:
            self._reply_jpeg(data)
            ok = True
        finally:
            recorder = getattr(jobs, "image_sent", None)
            if recorder:
                recorder(job_id, index, time.monotonic() - started, len(data), ok)
        return _SENT

    def _preflight(self):
        """Answer a trusted browser's CORS preflight without weakening API auth."""
        if not client_allowed(self.client_address[0]):
            return self._reply(403, {"error": "private network clients only"})
        origin = self.headers.get("Origin")
        requested_method = self.headers.get("Access-Control-Request-Method", "").upper()
        requested_headers = {
            header.strip().lower()
            for header in self.headers.get("Access-Control-Request-Headers", "").split(",")
            if header.strip()
        }
        if origin not in self.server.cors_origins or requested_method not in CORS_METHODS or not requested_headers <= CORS_HEADERS:
            return self._reply(403, {"error": "CORS origin, method, or headers not allowed"})
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", ", ".join(sorted(CORS_METHODS)))
        self.send_header("Access-Control-Allow-Headers", ", ".join(sorted(CORS_HEADERS)))
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "invalid Content-Length")
        if length > MAX_BODY_BYTES:
            raise ApiError(413, "body too large")
        if length == 0:
            return {}
        try:
            body = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "body must be JSON")
        if not isinstance(body, dict):
            raise ApiError(400, "body must be a JSON object")
        return body

    def _authorised(self):
        expected = f"Bearer {self.server.token}".encode()
        supplied = (self.headers.get("Authorization") or "").encode()
        return bool(self.server.token) and hmac.compare_digest(expected, supplied)

    def _dispatch(self, method):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        try:
            if not client_allowed(self.client_address[0]):
                return self._reply(403, {"error": "private network clients only"})
            # Once development CORS is enabled, reject an Origin header outside its explicit
            # allowlist. Requests without Origin (Expo Go, curl, the pairing utility) retain
            # the existing native-client behavior.
            if self.headers.get("Origin") and self.headers.get("Origin") not in self.server.cors_origins:
                return self._reply(403, {"error": "CORS origin not allowed"})
            if method == "GET" and path == "/health":
                return self._reply(200, self._health())
            if method == "POST" and path == "/pair":
                return self._reply(200, self._pair(self._read_json()))
            if not self._authorised():
                return self._reply(401, {"error": "unauthorized"})
            seen = getattr(getattr(self.controller, "ocr_jobs", None), "phone_seen", None)
            if seen:
                seen()                  # OCR diagnostics: the longest silence from the phone
            result = self._route(method, path)
            if result is not _SENT:
                self._reply(200, result)
        except ApiError as e:
            self._reply(e.status, {"error": str(e), **({"code": e.code} if e.code else {})})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            # The client left (a phone off the Wi-Fi during a long poll): nobody to answer.
            self.close_connection = True
        except Exception as e:
            print(f"[API] {method} {path}: {type(e).__name__}: {e}")
            self._reply(500, {"error": "internal error"})

    def _health(self):
        query = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
        challenge = (query.get("challenge") or [""])[0]
        if not DISCOVERY_CHALLENGE.fullmatch(challenge) or not self.server.token:
            return {"ok": True}
        proof = hmac.new(self.server.token.encode(), f"{DISCOVERY_CONTEXT}{challenge}".encode(), hashlib.sha256)
        return {"ok": True, "service": "basira", "proof": proof.hexdigest()}

    def _route(self, method, path):
        parts = path.strip("/").split("/")
        if method == "GET" and path == "/status":
            out = self.controller.status()
            # The app keeps <hostname>.local as a second way to find the glasses after an IP change.
            out["network"] = {"hostname": socket.gethostname()}
            return out
        if method == "GET" and path == "/detections":
            return self.controller.detections()
        if method == "GET" and path == "/diagnostics":
            out = self.controller.diagnostics(self.server.voice_assistant)
            out["preview"] = self.server.preview.status()
            return out
        if method == "GET" and path == "/preview":
            return self._preview()
        if method == "POST" and len(parts) == 2 and parts[0] == "commands":
            return self._command(parts[1])
        if method == "POST" and path == "/settings":
            return self._settings(self._read_json())
        if method == "POST" and path == "/pairing/start":
            pin, seconds = self.server.pairing.start()
            print(f"[API] Pairing window open for {seconds:g} s")     # never the PIN
            return {"pin": pin, "expires_in": seconds}
        if parts[0] == "sos":
            return self._sos(method, parts[1:])
        if parts[0] == "faces":
            return self._faces(method, parts[1:])
        if parts[0] == "voice":
            return self._voice(method, parts[1:])
        if parts[0] == "ocr":
            return self._ocr(method, parts[1:])
        raise ApiError(404, "not found")

    def _ocr(self, method, rest):
        from ..perception.ocr_jobs import JobError
        jobs = self.controller.ocr_jobs
        try:
            if method == "GET" and rest == ["capabilities"]:
                status = self.controller.ocr_status()
                return {"mode": status["mode"], "allow_cloud": status["allow_cloud"],
                        "worker_online": status["worker_online"], "workers": status["workers"],
                        "languages_online": status["languages_online"], "job_timeout_s": status["job_timeout_s"],
                        "claim_seconds": jobs.claim_seconds, "max_image_bytes": jobs.max_image_bytes,
                        "worker_presence": status["worker_presence"], "capture_count": status["capture_count"]}
            if method == "POST" and rest == ["request"]:
                body = self._read_json()
                english = body.get("english", False)
                language = body.get("language")
                if not isinstance(english, bool):
                    raise ApiError(400, "english must be true or false")
                if language not in (None, "en", "ar"):
                    raise ApiError(400, "language must be en, ar or null")
                accepted = self.controller.request_read(english=english, origin="app", language=language) is not False
                return {"accepted": accepted, "mode": self.controller.ocr_mode, "job": jobs.active_job(),
                        "result": None if accepted else self.controller.last_result}
            if method == "POST" and rest == ["cancel"]:
                return {"cancelled": bool(self.controller.cancel_read())}
            if method == "GET" and rest == ["jobs"]:
                return jobs.jobs()
            if method == "POST" and rest == ["worker", "poll"]:
                body = self._read_json()
                jobs.heartbeat(body.get("worker_id"), body.get("providers"), body.get("platform"),
                               body.get("app_version"))
                wait = _number(body.get("wait_s"), "wait_s") or 0.0
                pending = jobs.wait_for_pending(body["worker_id"], max(0.0, min(wait, 20.0)))
                return {"jobs": pending, "mode": self.controller.ocr_mode,
                        "allow_cloud": self.controller.ocr_mode == "mobile_cloud"}
            if len(rest) >= 2 and rest[0] == "jobs":
                job_id = rest[1]
                if not OCR_JOB_ID.fullmatch(job_id):
                    raise ApiError(404, "no such job", "not_found")
                action = rest[2:]
                if method == "GET" and not action:
                    return jobs.get(job_id)
                if method == "POST" and action == ["cancel"]:
                    jobs.get(job_id)                  # 404 for an unknown id
                    return {"cancelled": jobs.cancel(job_id, "cancelled"), "job": jobs.get(job_id)}
                if method == "POST" and action == ["speak"]:
                    # Explicit "read it again" from the app; automatic results are spoken once.
                    if not self.controller.repeat_read(job_id):
                        raise ApiError(409, "only a finished reading with text can be read again", "not_repeatable")
                    return {"speaking": True}
                if method == "POST" and action == ["claim"]:
                    return jobs.claim(job_id, self._read_json().get("worker_id"))
                if method == "GET" and action == ["image"]:
                    return self._send_photo(jobs, job_id, 0, jobs.image(job_id, self.headers.get("X-Basira-Claim")))
                if method == "GET" and action == ["images"]:
                    return {"images": jobs.images(job_id, self.headers.get("X-Basira-Claim"))}
                if method == "GET" and len(action) == 2 and action[0] == "images":
                    if not re.fullmatch(r"[0-9]", action[1]):
                        raise ApiError(404, "no such image", "not_found")
                    return self._send_photo(jobs, job_id, int(action[1]),
                                            jobs.image(job_id, self.headers.get("X-Basira-Claim"), int(action[1])))
                if method == "POST" and action == ["result"]:
                    body = self._read_json()
                    token = body.pop("claim_token", None)
                    job, duplicate = jobs.submit(job_id, token, body)
                    return {"accepted": not duplicate, "duplicate": duplicate, "job": job}
            raise ApiError(404, "not found")
        except JobError as e:
            raise ApiError(e.status, str(e), e.code) from e

    def _preview(self):
        from .preview import PreviewDisabled
        query = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
        after = None
        if query.get("after"):
            try:
                after = int(query["after"][0])
            except ValueError:
                raise ApiError(400, "after must be a frame id")
        session = (query.get("session") or [None])[0]
        if session is not None and not re.fullmatch(r"[0-9a-f]{1,32}", session):
            raise ApiError(400, "session must be the preview session id")
        try:
            body = self.server.preview.snapshot(after, session)
        except PreviewDisabled as e:
            raise ApiError(403, str(e), "preview_disabled") from e
        # Camera pictures: never cached by the phone, a browser or anything in between.
        self.send_response(200)
        payload = json.dumps(json_safe(body), ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for name, value in self._cors_headers():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)
        return _SENT

    def _voice(self, method, rest):
        from ..voice_assistant.assistant import Busy, Unavailable
        assistant = self.server.voice_assistant
        if assistant is None:
            raise ApiError(503, "voice assistant is not running")
        if method == "GET" and not rest:
            return assistant.snapshot()
        if method == "POST" and rest == ["start"]:
            try:
                return {"started": True, "session": assistant.start()}
            except Busy as e:
                raise ApiError(409, "a voice question is already in progress") from e
            except Unavailable as e:
                raise ApiError(503, f"voice assistant unavailable: {e}") from e
        if method == "POST" and rest == ["cancel"]:
            session = assistant.cancel()
            return {"cancelled": session is not None, "session": session}
        raise ApiError(404, "not found")

    def _pair(self, body):
        pin = body.get("pin")
        if not isinstance(pin, str) or not PIN_FORMAT.fullmatch(pin):
            raise ApiError(400, "pin must be 6 digits")
        outcome = self.server.pairing.claim(pin)
        if outcome == "closed":
            raise ApiError(409, "pairing is not open; run basira-pair on the glasses")
        if outcome == "wrong":
            raise ApiError(403, "wrong pairing code")
        print("[API] A phone was paired")
        return {"token": self.server.token}

    def _command(self, name):
        commands = {
            "read": self.controller.request_read,
            "summary": self.controller.request_summary,
            "describe": self.controller.request_description,
        }
        if name == "mute":
            return {"muted": self.controller.toggle_mute()}
        if name not in commands:
            raise ApiError(404, "unknown command")
        return {"accepted": commands[name]() is not False}

    def _settings(self, body):
        try:
            if "language" in body:
                self.controller.set_language(body["language"])
            if "confidence" in body:
                self.controller.set_confidence(_number(body["confidence"], "confidence"))
            if "voice_rate" in body:
                if not re.fullmatch(r"[+-]\d{1,2}%", str(body["voice_rate"])):
                    raise ApiError(400, "voice_rate looks like +10%")
                self.controller.set_voice_rate(body["voice_rate"])
        except ValueError as e:
            raise ApiError(400, str(e))
        return {"language": Config.LANGUAGE, "confidence": Config.CONFIDENCE, "voice_rate": Config.VOICE_RATE}

    def _sos(self, method, rest):
        service = self.controller.sos
        if service is None:
            raise ApiError(503, "SOS service is not running")
        if rest and rest[0] == "contacts":
            return self._sos_contacts(service, method, rest[1:])
        if method == "POST" and not rest:
            body = self._read_json()
            message = str(body.get("message") or "")[:500]
            request_id = body.get("request_id")
            try:
                # A bad location is dropped, never a reason to refuse the alert itself.
                location = sos_service.validate_location(body)
            except ValueError as e:
                print(f"[SOS] Location ignored: {e}")
                location = {"status": "unavailable"}
            event, created = self.controller.trigger_sos(
                "mobile", message, location.get("latitude"), location.get("longitude"),
                str(request_id)[:64] if request_id else None, location=location)
            return {"created": created, "event": event}
        if method == "GET" and not rest:
            return {"events": service.store.list(), "dry_run": service.dry_run}
        if method == "GET" and len(rest) == 1:
            event = service.store.get(rest[0])
            if event is None:
                raise ApiError(404, "no such alert")
            return event
        if method == "POST" and len(rest) == 2 and rest[1] == "cancel":
            event, reason = service.cancel_with_reason(rest[0])
            if event is None:
                raise ApiError(404 if reason == "no such alert" else 409, f"alert cannot be cancelled: {reason}")
            return event
        if method == "POST" and len(rest) == 2 and rest[1] == "location":
            try:
                location = sos_service.validate_location(self._read_json())
            except ValueError as e:
                raise ApiError(400, str(e))
            event = service.update_location(rest[0], location)
            if event is None:
                raise ApiError(404, "no such alert")
            return event
        if method == "POST" and len(rest) == 2 and rest[1] == "false-alarm":
            if self._read_json().get("confirm") is not True:
                raise ApiError(400, 'send {"confirm": true} to tell the contacts it was a false alarm')
            queued = service.false_alarm(rest[0])
            if queued is None:
                raise ApiError(404, "no such alert")
            return {"queued": queued, "dry_run": service.dry_run, "event": service.store.get(rest[0])}
        raise ApiError(404, "not found")

    def _sos_contacts(self, service, method, rest):
        store = service.store
        if method == "GET" and not rest:
            return {"contacts": [sos_service.public_contact(c) for c in store.contacts()],
                    "fallback_configured": bool(Config.TELEGRAM_CHAT_ID), "dry_run": service.dry_run}
        if method == "POST" and not rest:
            if len(store.contacts()) >= Config.SOS_MAX_CONTACTS:
                raise ApiError(409, f"at most {Config.SOS_MAX_CONTACTS} contacts")
            try:
                name, address, channel = sos_service.validate_contact(self._read_json())
            except ValueError as e:
                raise ApiError(400, str(e))
            try:
                return sos_service.public_contact(store.add_contact(name, address, channel))
            except sqlite3.IntegrityError:
                raise ApiError(409, "this chat id is already a contact")
        if not rest or store.contact(rest[0]) is None:
            raise ApiError(404, "no such contact")
        contact_id = rest[0]
        if method == "DELETE" and len(rest) == 1:
            store.delete_contact(contact_id)
            return {"deleted": contact_id}
        if method == "POST" and len(rest) == 1:
            body, fields = self._read_json(), {}
            if "enabled" in body:
                if not isinstance(body["enabled"], bool):
                    raise ApiError(400, "enabled must be true or false")
                fields["enabled"] = int(body["enabled"])
            if body.get("verified") is True:
                fields["verified_at"] = time.time()   # the user says the contact received the test
            elif body.get("verified") is False:
                fields["verified_at"] = None
            if not fields:
                raise ApiError(400, "nothing to change")
            return sos_service.public_contact(store.update_contact(contact_id, **fields))
        if method == "POST" and len(rest) == 2 and rest[1] == "test":
            return service.test_contact(contact_id)
        raise ApiError(404, "not found")

    def _faces(self, method, rest):
        directory = Path(Config.FACE_DATABASE_DIR)
        if method == "GET" and not rest:
            return {"faces": sorted(p.stem for p in directory.glob("*.npz"))}
        if method == "DELETE" and len(rest) == 1:
            if not FACE_ID.fullmatch(rest[0]):
                raise ApiError(400, "invalid face id")
            target = directory / f"{rest[0]}.npz"
            if not target.is_file():
                raise ApiError(404, "no such person")
            target.unlink()
            self.controller.detector.reload_faces()
            return {"deleted": rest[0]}
        raise ApiError(404, "not found")

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_OPTIONS(self):
        self._preflight()


class ApiServer:
    def __init__(self, controller, host=None, port=None, token=None, cors_origins=None, voice_assistant=None,
                 preview=None):
        self._server = ThreadingHTTPServer(
            (bind_address(host or Config.API_HOST), Config.API_PORT if port is None else port), Handler)
        self._server.daemon_threads = True
        self._server.controller = controller
        self._server.token = Config.API_TOKEN if token is None else token
        self._server.pairing = Pairing()
        self._server.voice_assistant = voice_assistant
        from .preview import PreviewService
        self._server.preview = PreviewService(controller) if preview is None else preview
        # Empty is the secure default: CORS support is a local development opt-in only.
        self._server.cors_origins = frozenset(
            Config.API_DEV_CORS_ORIGINS if cors_origins is None else cors_origins)
        self._thread = None

    @property
    def alive(self):
        """The serving thread runs (checked by the systemd watchdog in control/headless.py)."""
        return self._thread is not None and self._thread.is_alive()

    @property
    def port(self):
        return self._server.server_address[1]

    def start(self):
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="api")
        self._thread.start()
        print(f"[API] Listening on {self._server.server_address[0]}:{self.port}")

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
