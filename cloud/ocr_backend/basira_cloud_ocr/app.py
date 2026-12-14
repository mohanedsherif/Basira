"""
BASIRA cloud OCR backend: the phone sends the glasses' photographs, the backend asks OpenAI to
read them, and only the validated recognition result goes back.

    GET  /healthz       liveness (no auth, reveals nothing)
    POST /api/v1/ocr    Authorization: Bearer <phone token>
                        multipart/form-data: images (1..OCR_MAX_IMAGES JPEG files, in order),
                        language (en | ar | auto, optional), job_id (16 hex, optional)

Order of checks, cheapest first, so a stranger costs nothing: token, rate limit, declared size,
then the body is read (in memory only) and every image is decoded, and only then OpenAI is called.

Privacy: no image or recognised text is written to disk or to the log. Photographs exist in
this process's memory for the duration of one request. What OpenAI keeps is a separate matter:
see README.md ("Data handling").
"""

from __future__ import annotations

import hashlib
import hmac
import io
import logging
import re
import threading
import time
from collections import deque

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from PIL import Image
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartParser

from . import settings as settings_module
from .vision import VisionError, recognise

log = logging.getLogger("basira_cloud_ocr")
JOB_ID = re.compile(r"^[a-f0-9]{16}$")
LANGUAGES = {"en": "en", "ar": "ar", "auto": None, "": None}


class ApiFailure(Exception):
    def __init__(self, status, code, message, headers=None):
        super().__init__(message)
        self.status, self.code, self.headers = status, code, headers or {}


class RateLimiter:
    """Per phone token: requests per minute (abuse) and per UTC day (a cost ceiling). In memory,
    so it holds per process: run ONE instance, or put a shared limiter in front of several."""

    def __init__(self, per_minute, per_day, clock=time.time):
        self.per_minute, self.per_day, self._clock = per_minute, per_day, clock
        self._minute = {}
        self._day = {}
        self._lock = threading.Lock()

    def check(self, key):
        now = self._clock()
        today = int(now // 86400)
        with self._lock:
            recent = self._minute.setdefault(key, deque())
            while recent and now - recent[0] >= 60.0:
                recent.popleft()
            day, count = self._day.get(key, (today, 0))
            if day != today:
                count = 0
            if len(recent) >= self.per_minute:
                retry = max(1, int(60.0 - (now - recent[0])) + 1)
                raise ApiFailure(429, "rate_limited", "too many reading requests; wait a moment",
                                 {"Retry-After": str(retry)})
            if count >= self.per_day:
                raise ApiFailure(429, "daily_limit", "the daily reading limit is reached")
            recent.append(now)
            self._day[key] = (today, count + 1)


class JobGuard:
    """Duplicate request protection: one glasses job is read at most once. Only job ids are kept
    (never images or text), for ttl seconds."""

    def __init__(self, ttl=600.0, clock=time.monotonic):
        self.ttl, self._clock = ttl, clock
        self._seen = {}
        self._lock = threading.Lock()

    def claim(self, key):
        now = self._clock()
        with self._lock:
            for old in [k for k, t in self._seen.items() if now - t > self.ttl]:
                del self._seen[old]
            if key in self._seen:
                raise ApiFailure(409, "duplicate_request", "this reading was already requested")
            self._seen[key] = now

    def release(self, key):
        """A request that failed before OpenAI answered may be retried with the same job id."""
        with self._lock:
            self._seen.pop(key, None)


def check_jpeg(data, settings):
    """Real JPEG content, within limits. Returns (width, height). The bytes are decoded in full,
    so a truncated or disguised file is refused here, not by OpenAI after it was paid for."""
    if len(data) > settings.max_image_bytes:
        raise ApiFailure(413, "image_too_large", "an image exceeds the size limit")
    if len(data) < 128 or not data.startswith(b"\xff\xd8\xff"):
        raise ApiFailure(415, "not_jpeg", "every image must be a JPEG")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != "JPEG":
                raise ApiFailure(415, "not_jpeg", "every image must be a JPEG")
            width, height = image.size
            if max(width, height) > settings.max_image_side or min(width, height) < 64:
                raise ApiFailure(400, "bad_dimensions", "an image is too large or too small")
            image.load()                       # full decode: catches truncated data
    except ApiFailure:
        raise
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ApiFailure(400, "invalid_image", "an image could not be decoded") from exc
    return width, height


def create_app(settings=None, client_factory=None):
    """client_factory() returns an object with .responses.create (the OpenAI client by default;
    a stand-in in tests). It is called once, on the first reading."""
    settings = settings or settings_module.from_env()
    problems = settings.problems()
    for problem in problems:
        log.warning("configuration: %s", problem)
    limiter = RateLimiter(settings.rate_per_minute, settings.rate_per_day)
    guard = JobGuard()
    # Starlette writes uploads above spool_max_size (1 MiB) to a temporary file. Photographs must
    # stay in memory, so the threshold is raised to the per-image limit for this process.
    MultiPartParser.spool_max_size = settings.max_image_bytes + 1
    state = {"client": None}
    client_lock = threading.Lock()

    def client():
        with client_lock:
            if state["client"] is None:
                if client_factory is not None:
                    state["client"] = client_factory()
                else:
                    import openai
                    state["client"] = openai.OpenAI(api_key=settings.openai_api_key, timeout=settings.timeout_s,
                                                    max_retries=settings.max_retries)
            return state["client"]

    app = FastAPI(title="BASIRA cloud OCR", docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(ApiFailure)
    async def failure(_request, exc):
        return JSONResponse({"error": {"code": exc.code, "message": str(exc)}}, status_code=exc.status,
                            headers={"Cache-Control": "no-store", **exc.headers})

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    def authenticate(request):
        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest() if token else ""
        # Every digest is compared, in constant time, so the timing reveals nothing.
        matched = False
        for known in settings.client_token_digests:
            matched |= hmac.compare_digest(known, digest)
        if not token or not matched:
            raise ApiFailure(401, "unauthorized", "a valid phone token is required",
                             {"WWW-Authenticate": "Bearer"})
        return digest

    @app.post("/api/v1/ocr")
    async def ocr(request: Request):
        started = time.monotonic()
        key = authenticate(request)
        if problems:
            raise ApiFailure(503, "not_configured", "the reading service is not configured")
        limiter.check(key)
        declared = request.headers.get("content-length")
        if declared is None or not declared.isdigit():
            raise ApiFailure(411, "length_required", "Content-Length is required")
        if int(declared) > settings.max_body_bytes:
            raise ApiFailure(413, "request_too_large", "the request exceeds the size limit")
        if not request.headers.get("content-type", "").startswith("multipart/form-data"):
            raise ApiFailure(415, "multipart_required", "send the images as multipart/form-data")
        try:
            form = await request.form(max_files=settings.max_images + 1, max_fields=4, max_part_size=1024)
        except Exception as exc:
            raise ApiFailure(400, "bad_multipart", "the multipart body could not be read") from exc
        try:
            uploads = form.getlist("images")
            if any(not isinstance(u, UploadFile) for u in uploads) or \
                    any(k not in ("images", "language", "job_id") for k in form.keys()):
                raise ApiFailure(400, "bad_request", "unexpected form fields")
            if not 1 <= len(uploads) <= settings.max_images:
                raise ApiFailure(400, "wrong_image_count", f"send 1 to {settings.max_images} images")
            language = form.get("language") or ""
            if not isinstance(language, str) or language not in LANGUAGES:
                raise ApiFailure(400, "bad_request", "language must be en, ar or auto")
            job_id = form.get("job_id") or ""
            if job_id and (not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id)):
                raise ApiFailure(400, "bad_request", "job_id must be 16 hexadecimal characters")
            images, sizes = [], []
            for upload in uploads:
                data = await upload.read(settings.max_image_bytes + 1)
                sizes.append(check_jpeg(data, settings))
                images.append(data)
        finally:
            await form.close()
        guard_key = f"{key}:{job_id}" if job_id else None
        if guard_key:
            guard.claim(guard_key)
        answered = False
        try:
            result, meta = await run_in_threadpool(recognise, client(), settings, images,
                                                   LANGUAGES[language])
            answered = True
        except VisionError as exc:
            # Provider details stay in this log (no image, no text); the phone gets a stable code.
            log.warning("ocr failed: code=%s images=%d bytes=%d ms=%d", exc.code, len(images),
                        sum(map(len, images)), int((time.monotonic() - started) * 1000))
            raise ApiFailure(exc.http_status, exc.code, str(exc)) from exc
        finally:
            images.clear()                     # the request's only references to the photographs
            if guard_key and not answered:
                guard.release(guard_key)
        processing_ms = int((time.monotonic() - started) * 1000)
        log.info("ocr ok: status=%s images=%d model_ms=%s total_ms=%d tokens_in=%s tokens_out=%s",
                 result["status"], len(sizes), meta["model_ms"], processing_ms,
                 meta["input_tokens"], meta["output_tokens"])
        return JSONResponse(
            {**result, "image_count": len(sizes), "processing_ms": processing_ms, "model_ms": meta["model_ms"],
             "model": meta["model"],
             "usage": {"input_tokens": meta["input_tokens"], "output_tokens": meta["output_tokens"]}},
            headers={"Cache-Control": "no-store"})

    return app
