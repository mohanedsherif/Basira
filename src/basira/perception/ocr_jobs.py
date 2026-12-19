"""
perception/ocr_jobs.py — Text-reading jobs handed from the glasses to the paired phone.

    request -> capturing -> pending -> claimed -> processing -> completed | no_text | failed
                                                               (or cancelled / expired at any point)

One job at a time. The glasses capture fresh stills (three by default, BASIRA_OCR_CAPTURE_COUNT)
and publish the job; a phone worker claims it (getting a random claim token), downloads the JPEGs
with that token, has them read (the BASIRA cloud OCR backend) and posts the result with the same
token. Every rule here exists for a failure seen or expected:

* The images live in memory only, never on the SD card, and are dropped the moment the job ends
  (or the process restarts). Nothing is retained by default.
* A claim lapses after claim_seconds (the phone was locked, left the Wi-Fi...). The job goes back
  to pending for another attempt, up to max_attempts, then fails with "worker_timeout".
* The whole job has a deadline (timeout). Past it, it ends as "expired" and the user is told,
  instead of waiting forever for a phone that is gone.
* A result is accepted once, from the current claim. The same result sent again (a retry after a
  lost reply) is answered as a duplicate and changes nothing; a different one is refused (409).
* on_finished(job) runs exactly once per job, after it ends, whatever ended it. The controller
  speaks from there, so a job can never be spoken twice.

Recognised text is untrusted data: it is normalised, stripped of control and bidi-override
characters, length-limited, and never interpreted as a command anywhere.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata
from collections import deque

CAPTURING, PENDING, CLAIMED, PROCESSING = "capturing", "pending", "claimed", "processing"
COMPLETED, NO_TEXT, FAILED, CANCELLED, EXPIRED = "completed", "no_text", "failed", "cancelled", "expired"
ACTIVE = (CAPTURING, PENDING, CLAIMED, PROCESSING)
TERMINAL = (COMPLETED, NO_TEXT, FAILED, CANCELLED, EXPIRED)

JOB_ID = re.compile(r"^[a-f0-9]{16}$")
CODE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MAX_IMAGES = 5
# What a reader may report. partial, unreadable and inconsistent_images come from the cloud model:
# partial ends as completed with uncertain=True; the other two end as failed with that code.
RESULT_STATUSES = (COMPLETED, "partial", NO_TEXT, "unreadable", "inconsistent_images", FAILED)
# Stage measures a phone may report (milliseconds; image_retries is a count). claim, list, image_max,
# image_retries and probe are the connectivity diagnostics (mobile/src/ocr.js); older apps send fewer.
PHONE_TIMINGS = ("claim", "list", "download", "image_max", "image_retries", "upload", "cloud", "model", "probe")
WORKER_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
MAX_LINES = 200
MAX_LINE_CHARS = 1000
MAX_TEXT_CHARS = 8000
MAX_WORKERS = 8
HISTORY = 10          # finished jobs kept (text only, no image) for the app to show

_ARABIC = re.compile(r"[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]")
_LATIN = re.compile(r"[A-Za-zÀ-ɏ]")
# Bidi embeddings/overrides/isolates can make displayed text read differently from its bytes.
_BIDI_CONTROLS = dict.fromkeys(map(ord, "‪‫‬‭‮⁦⁧⁨⁩"))


class JobError(Exception):
    """status is the HTTP status the API answers with."""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


class Busy(JobError):
    def __init__(self, job):
        super().__init__(409, "busy", "a text reading is already in progress")
        self.job = job


class RateLimited(JobError):
    def __init__(self):
        super().__init__(429, "rate_limited", "too many reading requests; wait a moment")


def script_language(text):
    """'ar' when the line has more Arabic than Latin letters, else 'en' (the two scripts read)."""
    arabic, latin = len(_ARABIC.findall(text)), len(_LATIN.findall(text))
    return "ar" if arabic > latin or (arabic and not latin) else "en"


def clean_text(value):
    """Untrusted OCR text -> one safe display/speech line ('' when nothing is left)."""
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFC", value).translate(_BIDI_CONTROLS)
    # Cc (control) and Cs (surrogates) go; Cf is kept only for ZWNJ/ZWJ, which Arabic script uses.
    text = "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c for c in text
                   if unicodedata.category(c) not in ("Cs", "Co") and
                   (unicodedata.category(c) != "Cf" or c in "‌‍"))
    return re.sub(r"\s+", " ", text).strip()[:MAX_LINE_CHARS]


def parse_result(body):
    """Validate a phone's result body. Returns a dict: state, lines, provider, processing_ms, code,
    message, uncertain, recognition, timings. Raises JobError(400) for anything malformed; never
    trusts a field it did not check."""
    if not isinstance(body, dict):
        raise JobError(400, "bad_request", "result must be a JSON object")
    status = body.get("status")
    if status not in RESULT_STATUSES:
        raise JobError(400, "bad_request", f"status must be one of {', '.join(RESULT_STATUSES)}")
    provider = body.get("provider")
    if not isinstance(provider, str) or not CODE.fullmatch(provider):
        raise JobError(400, "bad_request", "provider must be a short lowercase identifier")
    processing_ms = body.get("processing_ms")
    if processing_ms is not None and (isinstance(processing_ms, bool) or not isinstance(processing_ms, (int, float))
                                      or not 0 <= processing_ms <= 600_000):
        raise JobError(400, "bad_request", "processing_ms must be a number of milliseconds")
    uncertain = body.get("uncertain", False)
    if not isinstance(uncertain, bool):
        raise JobError(400, "bad_request", "uncertain must be true or false")
    timings = {}
    raw_timings = body.get("timings_ms") or {}
    if not isinstance(raw_timings, dict):
        raise JobError(400, "bad_request", "timings_ms must be an object")
    for key, value in raw_timings.items():
        if key not in PHONE_TIMINGS:
            continue                                     # unknown measures are ignored, not stored
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 600_000:
            raise JobError(400, "bad_request", "timings_ms values must be milliseconds")
        timings[key] = int(value)
    raw_lines = body.get("lines", [])
    if not isinstance(raw_lines, list) or len(raw_lines) > MAX_LINES:
        raise JobError(400, "bad_request", f"lines must be a list of at most {MAX_LINES}")
    lines, total = [], 0
    for item in raw_lines:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise JobError(400, "bad_request", "each line needs a text string")
        confidence = item.get("confidence")
        if confidence is not None and (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
                                       or not 0.0 <= confidence <= 1.0):
            raise JobError(400, "bad_request", "confidence must be null or between 0 and 1")
        text = clean_text(item["text"])
        if not text:
            continue
        total += len(text)
        if total > MAX_TEXT_CHARS:
            uncertain = True                             # cut short: the user is told
            break
        # The phone's language label is a hint; the script of the text decides what voice reads it.
        lines.append({"text": text, "language": script_language(text),
                      "confidence": None if confidence is None else round(float(confidence), 3)})
    recognition = status
    code = message = None
    if status == FAILED:
        code = body.get("error_code")
        if not isinstance(code, str) or not CODE.fullmatch(code):
            raise JobError(400, "bad_request", "a failed result needs an error_code")
        message = clean_text(body.get("error") or "")[:200] or None
        lines, recognition = [], None
    elif status in ("unreadable", "inconsistent_images"):
        # Not a fault of the system, but nothing to speak: the reason is the code.
        status, code, lines, uncertain = FAILED, status, [], True
    elif status in (COMPLETED, "partial"):
        if status == "partial":
            uncertain = True
        status = COMPLETED if lines else NO_TEXT       # "completed" with nothing readable is stated plainly
    elif status == NO_TEXT:
        lines = []
    return {"state": status, "lines": lines, "provider": provider,
            "processing_ms": None if processing_ms is None else int(processing_ms), "code": code,
            "message": message, "uncertain": bool(uncertain and lines), "recognition": recognition,
            "timings": timings}


class OcrJobManager:
    def __init__(self, timeout=45.0, claim_seconds=40.0, max_attempts=2, worker_stale_seconds=20.0,
                 max_image_bytes=3 * 1024 * 1024, max_per_minute=6, on_finished=None, clock=time.monotonic,
                 wall_clock=time.time):
        self.timeout = float(timeout)
        self.claim_seconds = float(claim_seconds)
        self.max_attempts = int(max_attempts)
        self.worker_stale_seconds = float(worker_stale_seconds)
        self.max_image_bytes = int(max_image_bytes)
        self.max_per_minute = int(max_per_minute)
        self.on_finished = on_finished
        self._clock, self._wall = clock, wall_clock
        self._lock = threading.Condition()
        self._jobs = {}                      # id -> job dict (internal; never returned directly)
        self._history = deque(maxlen=HISTORY)
        self._requests = deque()             # creation times, for the rate limit
        self._workers = {}                   # worker_id -> {last_seen, providers, ...}
        self._reaper = None
        self._running = False
        self.counters = {"created": 0, "completed": 0, "no_text": 0, "failed": 0, "cancelled": 0,
                         "expired": 0, "claims": 0, "claim_timeouts": 0, "duplicate_results": 0,
                         "rejected_results": 0}

    # ── Lifecycle ─────────────────────────────────────
    def start(self, interval=0.5):
        if self._reaper:
            return
        self._running = True
        self._reaper = threading.Thread(target=self._reap_loop, args=(interval,), daemon=True, name="ocr-jobs")
        self._reaper.start()

    def stop(self):
        self._running = False
        with self._lock:
            self._lock.notify_all()
        if self._reaper and self._reaper is not threading.current_thread():
            self._reaper.join(timeout=2.0)
        self._reaper = None
        # Shut down: whatever is still active ends now, and its picture is dropped.
        for job in list(self._jobs.values()):
            self.cancel(job["id"], "shutdown")

    def _reap_loop(self, interval):
        while self._running:
            try:
                self.reap()
            except Exception as exc:          # the reaper must survive anything
                print(f"[OCR jobs] reaper error: {type(exc).__name__}: {exc}")
            with self._lock:
                self._lock.wait(interval)

    # ── Views ─────────────────────────────────────────
    def _view(self, job, for_worker=False):
        now = self._clock()
        out = {
            "id": job["id"], "state": job["state"], "origin": job["origin"], "provider": job["provider"],
            "created_at": job["created_wall"], "captured_at": job["captured_wall"],
            "expires_in": round(max(0.0, job["deadline"] - now), 1) if job["state"] in ACTIVE else 0.0,
            "attempts": job["attempts"], "max_attempts": self.max_attempts,
            "language_hint": job["language_hint"], "cloud_allowed": job["cloud_allowed"],
            # "image" is the first photograph (older apps); "images" lists them all.
            "image": self._image_meta(job["images"][0]) if job["images"] else None,
            "images": [self._image_meta(i) for i in job["images"]],
            "image_count": job["image_count"],
            # The current claim holder has fetched every photograph: what remains is the cloud's work.
            "photos_fetched": bool(job["image_count"]) and len(job["served"]) >= job["image_count"],
            "lines": list(job["lines"]), "text": "\n".join(l["text"] for l in job["lines"]),
            "uncertain": job["uncertain"], "recognition": job["recognition"],
            "error_code": job["error_code"], "error": job["error"],
            "timings_ms": dict(job["timings"]),
            "quality": job["quality"],
            "worker": job["result_worker"] or job["claim_worker"],
        }
        if not for_worker:
            out["capture"] = {k: v for k, v in job["capture"].items() if k not in ("width", "height")}
        return out

    @staticmethod
    def _image_meta(entry):
        return {"index": entry["index"], "bytes": len(entry["jpeg"]), "width": entry["width"],
                "height": entry["height"], "captured_at": entry["captured_at"],
                "sensor_timestamp": entry["sensor_timestamp"], "content_type": "image/jpeg"}

    def get(self, job_id):
        """An active job's view, or a finished job's record (text kept, image already deleted)."""
        with self._lock:
            for old in self._history:
                if old["id"] == job_id:
                    return self._public(old)
            return self._view(self._find(job_id))

    def jobs(self):
        with self._lock:
            active = [self._view(j) for j in self._jobs.values()]
            return {"active": active, "recent": [dict(j) for j in reversed(self._history)]}

    def capturing(self, job_id):
        """The job still waits for its photographs (False once it was cancelled or expired)."""
        with self._lock:
            job = self._jobs.get(job_id)
            return job is not None and job["state"] == CAPTURING

    def active_job(self):
        with self._lock:
            job = self._current()
            return self._view(job) if job else None

    def _find(self, job_id):
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            raise JobError(404, "not_found", "no such job")
        job = self._jobs.get(job_id)
        if job is None:
            for old in self._history:
                if old["id"] == job_id:
                    raise JobError(410, "finished", "the job has ended and its image was deleted")
            raise JobError(404, "not_found", "no such job")
        return job

    def finished(self, job_id):
        with self._lock:
            for old in self._history:
                if old["id"] == job_id:
                    return dict(old)
        return None

    def _current(self):
        for job in self._jobs.values():
            if job["state"] in ACTIVE:
                return job
        return None

    # ── Workers (phones) ──────────────────────────────
    def heartbeat(self, worker_id, providers=None, platform=None, app_version=None):
        if not isinstance(worker_id, str) or not WORKER_ID.fullmatch(worker_id):
            raise JobError(400, "bad_request", "worker_id must be 1-64 letters, digits, '.', '_' or '-'")
        clean = []
        for p in (providers or [])[:8]:
            if not isinstance(p, dict) or not isinstance(p.get("id"), str) or not CODE.fullmatch(p["id"]):
                continue
            languages = [l for l in (p.get("languages") or []) if isinstance(l, str) and re.fullmatch(r"[a-z]{2,3}", l)][:16]
            clean.append({"id": p["id"], "languages": languages, "offline": bool(p.get("offline")),
                          "available": bool(p.get("available", True))})
        with self._lock:
            if worker_id not in self._workers and len(self._workers) >= MAX_WORKERS:
                oldest = min(self._workers, key=lambda w: self._workers[w]["last_seen"])
                del self._workers[oldest]
            self._workers[worker_id] = {
                "last_seen": self._clock(), "providers": clean,
                "platform": platform if isinstance(platform, str) and len(platform) <= 16 else None,
                "app_version": app_version if isinstance(app_version, str) and len(app_version) <= 32 else None,
            }

    def workers(self):
        now = self._clock()
        with self._lock:
            return [{"id": wid, "seconds_since_seen": round(now - w["last_seen"], 1),
                     "online": now - w["last_seen"] <= self.worker_stale_seconds,
                     "providers": w["providers"], "platform": w["platform"]}
                    for wid, w in self._workers.items()]

    def worker_online(self):
        """A phone that polled recently and has at least one working OCR provider."""
        now = self._clock()
        with self._lock:
            return any(now - w["last_seen"] <= self.worker_stale_seconds and
                       any(p["available"] for p in w["providers"]) for w in self._workers.values())

    def worker_presence(self):
        """'ready' (a phone can read now), 'disabled' (a phone is polling but its reader is
        switched off, e.g. cloud reading not enabled in the app) or 'none' (no phone polling)."""
        now = self._clock()
        with self._lock:
            online = [w for w in self._workers.values() if now - w["last_seen"] <= self.worker_stale_seconds]
        if any(p["available"] for w in online for p in w["providers"]):
            return "ready"
        return "disabled" if online else "none"

    def online_languages(self):
        now = self._clock()
        with self._lock:
            return sorted({l for w in self._workers.values() if now - w["last_seen"] <= self.worker_stale_seconds
                           for p in w["providers"] if p["available"] for l in p["languages"]})

    def wait_for_pending(self, worker_id, timeout):
        """Long poll for a worker: return the claimable jobs, waiting up to timeout seconds."""
        deadline = self._clock() + max(0.0, min(float(timeout), 25.0))
        with self._lock:
            while True:
                pending = [self._view(j, for_worker=True) for j in self._jobs.values() if j["state"] == PENDING]
                remaining = deadline - self._clock()
                if pending or remaining <= 0 or not self._running_or_unstarted():
                    if worker_id in self._workers:
                        self._workers[worker_id]["last_seen"] = self._clock()
                    return pending
                self._lock.wait(min(remaining, 1.0))

    def _running_or_unstarted(self):
        return self._running or self._reaper is None

    # ── Glasses side ──────────────────────────────────
    def create(self, origin, provider, language_hint=None, cloud_allowed=False, context=None, timeout=None):
        """New job in 'capturing'. Raises Busy (one at a time) or RateLimited. timeout overrides
        the deadline (EasyOCR on the Pi runs far longer than a phone job may)."""
        now = self._clock()
        with self._lock:
            current = self._current()
            if current:
                raise Busy(self._view(current))
            while self._requests and now - self._requests[0] > 60.0:
                self._requests.popleft()
            if len(self._requests) >= self.max_per_minute:
                raise RateLimited()
            self._requests.append(now)
            job_id = secrets.token_hex(8)
            self._jobs[job_id] = {
                "id": job_id, "state": CAPTURING, "origin": str(origin)[:16], "provider": provider,
                "language_hint": language_hint if language_hint in ("en", "ar") else None,
                "cloud_allowed": bool(cloud_allowed), "context": dict(context or {}),
                "created": now, "created_wall": self._wall(), "captured_wall": None,
                "deadline": now + (self.timeout if timeout is None else float(timeout)),
                "images": [], "image_count": 0, "served": set(), "capture": {}, "quality": None,
                "uncertain": False, "recognition": None,
                "attempts": 0, "claim_token": None, "claim_worker": None, "claim_expires": 0.0,
                "result_token": None, "result_digest": None, "result_worker": None,
                "lines": [], "error_code": None, "error": None,
                "timings": {}, "notified": False,
                # Connectivity diagnostics: photographs written to the phone, and the longest
                # silence from the phone while the job is open (measured here, not reported).
                "sends": [], "phone_last": None, "phone_gap": 0.0,
            }
            self.counters["created"] += 1
            return self._view(self._jobs[job_id])

    def context(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job["context"]) if job else {}

    def attach_image(self, job_id, jpeg, capture=None, quality=None, capture_ms=None):
        """One still (the single-photograph form of attach_images)."""
        capture = dict(capture or {})
        return self.attach_images(job_id, [{"jpeg": jpeg, "width": capture.get("width"),
                                            "height": capture.get("height")}], capture, quality, capture_ms)

    def attach_images(self, job_id, images, capture=None, quality=None, capture_ms=None):
        """The stills are ready: the job becomes claimable. images: [{"jpeg", "width", "height",
        "captured_at", "sensor_timestamp"}] in capture order. A job cancelled meanwhile stays ended."""
        if not isinstance(images, (list, tuple)) or not 1 <= len(images) <= MAX_IMAGES:
            return self.fail(job_id, "camera_failed", "the capture produced no usable photograph")
        entries = []
        for index, image in enumerate(images):
            jpeg = image.get("jpeg") if isinstance(image, dict) else None
            if not isinstance(jpeg, (bytes, bytearray)) or not jpeg.startswith(b"\xff\xd8"):
                return self.fail(job_id, "camera_failed", "the capture is not a JPEG image")
            if len(jpeg) > self.max_image_bytes:
                return self.fail(job_id, "image_too_large", "the capture exceeds the image size limit")
            entries.append({"index": index, "jpeg": bytes(jpeg), "width": image.get("width"),
                            "height": image.get("height"), "captured_at": image.get("captured_at"),
                            "sensor_timestamp": image.get("sensor_timestamp")})
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job["state"] != CAPTURING:
                return False          # cancelled or expired while the camera worked: drop the pictures
            job.update(images=entries, image_count=len(entries), capture=dict(capture or {}), quality=quality,
                       captured_wall=self._wall(), state=PENDING)
            if capture_ms is not None:
                job["timings"]["capture"] = int(capture_ms)
            job["published"] = self._clock()
            job["phone_last"], job["phone_gap"] = job["published"], 0.0   # silence counted from here
            self._lock.notify_all()
            return True

    def start_local(self, job_id):
        """Pi-side provider (pi_easyocr): the job is processed here, no claim involved."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job["state"] not in (CAPTURING, PENDING):
                return False
            job["state"] = PROCESSING
            job["images"] = []               # the Pi reads its own frame; nothing to serve
            return True

    def complete_local(self, job_id, lines, processing_ms=None):
        lines = [{"text": t, "language": script_language(t), "confidence": None}
                 for t in (clean_text(l) for l in lines) if t]
        state = COMPLETED if lines else NO_TEXT
        return self._finish(job_id, state, lines=lines, timings={"processing": processing_ms},
                            allowed=(PROCESSING,))

    def fail(self, job_id, code, message=None):
        return self._finish(job_id, FAILED, code=code, message=message, allowed=ACTIVE)

    def cancel(self, job_id, reason="cancelled"):
        return self._finish(job_id, CANCELLED, code=reason, allowed=ACTIVE)

    def cancel_active(self, reason="cancelled"):
        with self._lock:
            job = self._current()
            job_id = job["id"] if job else None
        return self.cancel(job_id, reason) if job_id else False

    # ── Phone side ────────────────────────────────────
    def claim(self, job_id, worker_id):
        if not isinstance(worker_id, str) or not WORKER_ID.fullmatch(worker_id):
            raise JobError(400, "bad_request", "worker_id is required")
        with self._lock:
            job = self._find(job_id)
            if job["state"] != PENDING:
                raise JobError(409, "not_claimable", f"the job is {job['state']}, not pending")
            if job["attempts"] >= self.max_attempts:
                raise JobError(409, "not_claimable", "no attempts left")
            token = secrets.token_urlsafe(24)
            now = self._clock()
            job.update(state=CLAIMED, claim_token=token, claim_worker=worker_id,
                       claim_expires=min(now + self.claim_seconds, job["deadline"]))
            job["attempts"] += 1
            job["served"] = set()                 # this worker has to download them itself
            job["timings"]["queue"] = int((now - job.get("published", now)) * 1000)
            job["claimed_at"] = now
            self.counters["claims"] += 1
            return {"job": self._view(job, for_worker=True), "claim_token": token,
                    "claim_expires_in": round(job["claim_expires"] - now, 1)}

    def _check_claim(self, job, token):
        current = job["claim_token"]
        if not current or not isinstance(token, str) or not hmac.compare_digest(current.encode(), token.encode()):
            raise JobError(409, "stale_claim", "this claim is not current (expired, replaced or never issued)")

    def _claimed_images(self, job, token):
        if job["state"] not in (CLAIMED, PROCESSING):
            raise JobError(409, "not_claimed", f"the job is {job['state']}")
        self._check_claim(job, token)
        if not job["images"]:
            raise JobError(410, "finished", "the images were deleted")
        return job["images"]

    def images(self, job_id, token):
        """The photographs' descriptions (no bytes), only for the current claim holder."""
        with self._lock:
            job = self._find(job_id)
            return [self._image_meta(i) for i in self._claimed_images(job, token)]

    def image(self, job_id, token, index=0):
        """One photograph's JPEG bytes, only for the current claim holder. Moves the job to processing."""
        with self._lock:
            job = self._find(job_id)
            images = self._claimed_images(job, token)
            if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(images):
                raise JobError(404, "not_found", "no such image")
            if job["state"] == CLAIMED:
                job["state"] = PROCESSING
                job["download_started"] = self._clock()
            job["served"].add(index)
            return images[index]["jpeg"]

    def submit(self, job_id, token, body):
        """Accept a result once. Returns (view, duplicate)."""
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str)
                                .encode("utf-8")).hexdigest() if isinstance(body, dict) else None
        with self._lock:
            # A retry of the result that ended the job: answered from history, changes nothing.
            for old in self._history:
                if old["id"] == job_id and old.get("_result_token"):
                    if isinstance(token, str) and hmac.compare_digest(old["_result_token"].encode(), token.encode()):
                        if old.get("_result_digest") == digest:
                            self.counters["duplicate_results"] += 1
                            return self._public(old), True
                        self.counters["rejected_results"] += 1
                        raise JobError(409, "conflicting_result", "a different result was already accepted")
                    self.counters["rejected_results"] += 1
                    raise JobError(409, "stale_claim", "the job has already ended")
            try:
                job = self._find(job_id)
            except JobError as exc:
                if exc.status == 410:
                    self.counters["rejected_results"] += 1
                    raise JobError(409, "stale_claim", "the job has already ended") from exc
                raise
            if job["state"] not in (CLAIMED, PROCESSING):
                self.counters["rejected_results"] += 1
                raise JobError(409, "stale_claim", f"the job is {job['state']}")
            try:
                self._check_claim(job, token)
            except JobError:
                self.counters["rejected_results"] += 1
                raise
        parsed = parse_result(body)
        now = self._clock()
        with self._lock:
            started = job.get("claimed_at", now)
        timings = dict(parsed["timings"], processing=parsed["processing_ms"],
                       phone_total=int((now - started) * 1000))
        ended = self._finish(job_id, parsed["state"], lines=parsed["lines"], code=parsed["code"],
                             message=parsed["message"], provider=parsed["provider"], timings=timings,
                             allowed=(CLAIMED, PROCESSING), token=token, digest=digest,
                             uncertain=parsed["uncertain"], recognition=parsed["recognition"])
        if not ended:
            raise JobError(409, "stale_claim", "the job ended before the result arrived")
        return self._public(self.finished(job_id) or {}), False

    @staticmethod
    def _public(entry):
        return {k: v for k, v in entry.items() if not k.startswith("_")}

    # ── Ending ────────────────────────────────────────
    def phone_seen(self):
        """Any authenticated request from a phone arrived (api/server.py). While a job is open this
        measures the longest silence from the phone: a Wi-Fi drop shows up here even when the
        phone never manages to report it."""
        now = self._clock()
        with self._lock:
            for job in self._jobs.values():
                if job["state"] in (PENDING, CLAIMED, PROCESSING) and job.get("phone_last") is not None:
                    job["phone_gap"] = max(job["phone_gap"], now - job["phone_last"])
                    job["phone_last"] = now

    def image_sent(self, job_id, index, seconds, size, ok):
        """How writing one photograph to the phone went: time, bytes, whether the socket accepted it."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and len(job.get("sends", ())) < 20:
                job["sends"].append({"index": index, "ms": int(seconds * 1000), "bytes": int(size), "ok": bool(ok)})
                if not ok:
                    self.counters["image_send_failures"] = self.counters.get("image_send_failures", 0) + 1

    def _finish(self, job_id, state, lines=(), code=None, message=None, provider=None, timings=None,
                allowed=ACTIVE, token=None, digest=None, uncertain=False, recognition=None):
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job["state"] not in allowed:
                return False
            sends = job.get("sends") or []
            if sends:
                job["timings"]["send_max"] = max(s["ms"] for s in sends)
                job["timings"]["send_failures"] = sum(1 for s in sends if not s["ok"])
            if job.get("phone_last") is not None and job.get("attempts"):   # a phone's job
                gap = max(job["phone_gap"], self._clock() - job["phone_last"])
                job["timings"]["phone_gap_max"] = int(gap * 1000)
            job.update(state=state, lines=list(lines), error_code=code, error=message,
                       images=[], claim_token=None,           # the pictures are gone from here on
                       uncertain=bool(uncertain), recognition=recognition)
            if provider:
                job["provider_used"] = provider
            for key, value in (timings or {}).items():
                if value is not None:
                    job["timings"][key] = value
            job["timings"]["total"] = int((self._clock() - job["created"]) * 1000)
            job["result_worker"] = job["claim_worker"] if token else None
            view = self._view(job)
            if provider:
                view["provider"] = provider
            view["context"] = dict(job["context"])
            entry = dict(view, _result_token=token, _result_digest=digest)
            del self._jobs[job_id]
            self._history.append(entry)
            self.counters[state] = self.counters.get(state, 0) + 1
            self._lock.notify_all()
        callback = self.on_finished
        if callback:
            try:
                callback(self._public(entry))
            except Exception as exc:          # speaking must never break the job system
                print(f"[OCR jobs] on_finished failed: {type(exc).__name__}: {exc}")
        return True

    def reap(self):
        """Expire jobs past their deadline and release lapsed claims. Safe to call any time."""
        now = self._clock()
        expire, timeouts = [], []
        with self._lock:
            for job in list(self._jobs.values()):
                if job["state"] not in ACTIVE:
                    continue
                if now >= job["deadline"]:
                    expire.append(job["id"])
                elif job["claim_worker"] is not None and job["state"] in (CLAIMED, PROCESSING)                         and now >= job["claim_expires"]:     # a phone's claim (local jobs have none)
                    self.counters["claim_timeouts"] += 1
                    if job["attempts"] < self.max_attempts and job["images"]:
                        # Give another phone (or the same one, back on Wi-Fi) a chance.
                        job.update(state=PENDING, claim_token=None, claim_worker=None, claim_expires=0.0,
                                   served=set())
                        job["published"] = now
                        self._lock.notify_all()
                    else:
                        timeouts.append(job["id"])
        for job_id in expire:
            self._finish(job_id, EXPIRED, code="timeout", message="no result before the deadline")
        for job_id in timeouts:
            self._finish(job_id, FAILED, code="worker_timeout", message="the phone stopped responding")
        return len(expire) + len(timeouts)

    def status(self):
        with self._lock:
            current = self._current()
            active = self._view(current) if current else None
            last = self._public(self._history[-1]) if self._history else None
            counters = dict(self.counters)
        return {"active": active, "last": last,
                "workers": self.workers(), "worker_online": self.worker_online(), "counters": counters}
