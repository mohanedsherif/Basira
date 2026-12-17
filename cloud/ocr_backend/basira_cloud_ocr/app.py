"""
BASIRA cloud OCR backend: the phone sends the glasses' photographs, the backend asks OpenAI to
read them, and only the validated recognition result goes back.

    GET  /healthz       liveness (no auth, reveals nothing)
    GET  /api/v1/status Authorization: Bearer <phone token>. Readiness for the app's indicator:
                        configuration, whether OpenAI accepts the key and model (a free
                        models.retrieve call, cached), and today's limits. Never calls a paid API.
    POST /api/v1/ocr    Authorization: Bearer <phone token>
                        multipart/form-data: images (1..OCR_MAX_IMAGES JPEG files, in order),
                        language (en | ar | auto, optional), job_id (16 hex, optional)

Order of checks, cheapest first, so a stranger costs nothing: token, rate limit, declared size,
then the body is read (in memory only) and every image is decoded, then the service-wide daily
ceilings (request count and estimated spend), and only then OpenAI is called.

Privacy: no image or recognised text is written to disk or to the log. Photographs exist in
this process's memory for the duration of one request. What OpenAI keeps is a separate matter:
see README.md ("Data handling").
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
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


    def used_today(self, key):
        today = int(self._clock() // 86400)
        with self._lock:
            day, count = self._day.get(key, (today, 0))
            return count if day == today else 0


def seconds_to_utc_midnight(now):
    return max(1, int(86400 - now % 86400))


# OpenAI answered (and billed) but the answer was refused here: counted at the conservative estimate.
BILLED_FAILURES = frozenset({"malformed_model_output", "incomplete_model_output", "model_refused",
                             "provider_timeout"})


class UsageStoreError(Exception):
    """The usage file cannot be read or written: readings are refused (fail closed)."""


class UsageStore:
    """Where SpendGuard keeps its counters. path None: memory only (a restart starts from zero).
    With a path (OCR_USAGE_FILE, e.g. on a Railway volume) the counters survive restarts and
    redeploys: every change is written to a temporary file, flushed to disk, then renamed over
    the old one, so a crash leaves either the old or the new state, never half of one."""

    FIELDS = ("day", "count", "cost", "total_count", "total_cost")

    def __init__(self, path=None):
        self.path = path
        self._memory = None

    def load(self):
        if not self.path:
            return dict(self._memory) if self._memory else None
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise UsageStoreError(f"usage file unreadable: {type(exc).__name__}") from exc
        if not isinstance(raw, dict) or any(not isinstance(raw.get(k), (int, float)) or isinstance(raw.get(k), bool)
                                            for k in self.FIELDS):
            raise UsageStoreError("usage file has unexpected contents")
        return {k: raw[k] for k in self.FIELDS}

    def save(self, state):
        if not self.path:
            self._memory = dict(state)
            return
        tmp = f"{self.path}.tmp"
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError as exc:
            raise UsageStoreError(f"usage file not writable: {type(exc).__name__}") from exc


class SpendGuard:
    """All phones together: how many readings went to OpenAI and what they are estimated to have
    cost (token counts from OpenAI's answer times the configured prices), per UTC day and in total.
    Once a ceiling is reached, readings are refused without calling OpenAI: the daily ones until
    midnight UTC, the total ones (OCR_TOTAL_LIMIT, OCR_TOTAL_BUDGET_USD) until they are raised.

    With OCR_USAGE_FILE the counters persist across restarts; if that file cannot be read or
    written, readings are refused (503 usage_store_unavailable) rather than counted from zero.
    The OpenAI project's hard spend limit remains the ceiling enforced by OpenAI itself."""

    def __init__(self, settings, clock=time.time, store=None):
        self.settings, self._clock = settings, clock
        self._store = store if store is not None else UsageStore(getattr(settings, "usage_file", "") or None)
        self._lock = threading.Lock()
        self._broken = None
        self._state = {"day": None, "count": 0, "cost": 0.0, "total_count": 0, "total_cost": 0.0}
        try:
            loaded = self._store.load()
            if loaded:
                self._state.update(loaded)
        except UsageStoreError as exc:
            self._broken = str(exc)
            log.error("spending counters: %s; readings are refused until it is fixed", exc)

    def _roll(self, now):
        today = int(now // 86400)
        if today != self._state["day"]:
            self._state.update(day=today, count=0, cost=0.0)

    def _save(self):
        try:
            self._store.save(self._state)
        except UsageStoreError as exc:
            self._broken = str(exc)
            log.error("spending counters: %s; readings are refused until it is fixed", exc)
            raise

    def estimate(self, input_tokens, output_tokens):
        s = self.settings
        if input_tokens is None or output_tokens is None:
            # Unknown usage: assume the worst a request can cost (full images, the whole output cap).
            input_tokens, output_tokens = s.max_images * 3000 + 1500, s.max_output_tokens
        return input_tokens / 1e6 * s.price_input_per_m + output_tokens / 1e6 * s.price_output_per_m

    def check(self):
        """Reserve one reading, or refuse. Called right before OpenAI, after every free check."""
        now = self._clock()
        s = self.settings
        with self._lock:
            if self._broken:
                raise ApiFailure(503, "usage_store_unavailable", "the reading service cannot record its spending")
            self._roll(now)
            st = self._state
            retry = {"Retry-After": str(seconds_to_utc_midnight(now))}
            if getattr(s, "total_limit", 0) and st["total_count"] >= s.total_limit:
                raise ApiFailure(429, "total_limit", "the service's reading allowance is used up")
            if getattr(s, "total_budget_usd", 0) and st["total_cost"] >= s.total_budget_usd:
                raise ApiFailure(429, "total_budget", "the service's reading budget is used up")
            if st["count"] >= s.service_per_day:
                raise ApiFailure(429, "service_daily_limit", "the service's daily reading limit is reached", retry)
            if s.daily_budget_usd > 0 and st["cost"] >= s.daily_budget_usd:
                raise ApiFailure(429, "daily_budget", "today's reading budget is used up", retry)
            st["count"] += 1
            st["total_count"] += 1
            try:
                self._save()
            except UsageStoreError:
                st["count"] -= 1
                st["total_count"] -= 1
                raise ApiFailure(503, "usage_store_unavailable", "the reading service cannot record its spending")

    def record(self, input_tokens, output_tokens):
        cost = self.estimate(input_tokens, output_tokens)
        with self._lock:
            self._roll(self._clock())
            self._state["cost"] += cost
            self._state["total_cost"] += cost
            try:
                self._save()
            except UsageStoreError:
                pass                              # already logged; the next check() refuses

    def exhausted(self):
        s = self.settings
        with self._lock:
            self._roll(self._clock())
            st = self._state
            return bool(self._broken
                        or (getattr(s, "total_limit", 0) and st["total_count"] >= s.total_limit)
                        or (getattr(s, "total_budget_usd", 0) and st["total_cost"] >= s.total_budget_usd)
                        or st["count"] >= s.service_per_day
                        or (s.daily_budget_usd > 0 and st["cost"] >= s.daily_budget_usd))

    def snapshot(self):
        s = self.settings
        with self._lock:
            self._roll(self._clock())
            st = self._state
            return {"service_per_day": s.service_per_day, "service_used_today": st["count"],
                    "budget_usd": s.daily_budget_usd, "spent_today_usd": round(st["cost"], 4),
                    "total_limit": getattr(s, "total_limit", 0), "total_used": st["total_count"],
                    "total_budget_usd": getattr(s, "total_budget_usd", 0),
                    "total_spent_usd": round(st["total_cost"], 4),
                    "persistent": bool(getattr(self._store, "path", None)),
                    "store_ok": self._broken is None}


class ProviderCheck:
    """Does OpenAI accept the key and know the model? models.retrieve is free. The answer is kept
    for ok_ttl (failure: fail_ttl) seconds, so the app's indicator never hammers OpenAI."""

    def __init__(self, get_client, model, ok_ttl=300.0, fail_ttl=30.0, clock=time.monotonic):
        self._get_client, self.model, self.ok_ttl, self.fail_ttl, self._clock = get_client, model, ok_ttl, fail_ttl, clock
        self._lock = threading.Lock()
        self._result, self._at = None, 0.0

    def __call__(self):
        with self._lock:
            now = self._clock()
            if self._result is not None:
                ttl = self.ok_ttl if self._result["state"] == "ok" else self.fail_ttl
                if now - self._at < ttl:
                    return {**self._result, "checked_s_ago": int(now - self._at)}
            self._result, self._at = self._check(), now
            return {**self._result, "checked_s_ago": 0}

    def _check(self):
        try:
            import openai
        except ImportError:                     # pragma: no cover - the image always has it
            openai = None
        try:
            models = getattr(self._get_client(), "models", None)
            if models is None:
                return {"state": "not_checked", "code": None}
            models.retrieve(self.model)
            return {"state": "ok", "code": None}
        except Exception as exc:              # the class decides the code; details stay here
            code = "provider_error"
            if openai is not None:
                if isinstance(exc, openai.AuthenticationError):
                    code = "provider_auth"
                elif isinstance(exc, openai.NotFoundError):
                    code = "model_unavailable"
                elif isinstance(exc, (openai.APIConnectionError, openai.APITimeoutError)):
                    code = "provider_unreachable"
                elif isinstance(exc, openai.RateLimitError):
                    code = "provider_busy"
            log.warning("provider check failed: code=%s type=%s", code, type(exc).__name__)
            return {"state": "error", "code": code}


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
    spend = SpendGuard(settings)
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

    provider_check = ProviderCheck(client, settings.model)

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

    @app.get("/api/v1/status")
    async def status(request: Request):
        key = authenticate(request)
        provider = {"state": "not_checked", "code": None}
        if not problems:
            provider = await run_in_threadpool(provider_check)
        limits = {"per_minute": settings.rate_per_minute, "per_day": settings.rate_per_day,
                  "used_today": limiter.used_today(key), **spend.snapshot()}
        exhausted = limits["used_today"] >= settings.rate_per_day or spend.exhausted()
        return JSONResponse(
            {"service": "basira-cloud-ocr", "ready": not problems and provider["state"] != "error" and not exhausted,
             "configured": not problems, "problems": problems, "model": settings.model,
             "provider": provider, "limits": limits, "limit_reached": exhausted},
            headers={"Cache-Control": "no-store"})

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
            spend.check()
        except ApiFailure:
            if guard_key:
                guard.release(guard_key)
            raise
        try:
            result, meta = await run_in_threadpool(recognise, client(), settings, images,
                                                   LANGUAGES[language])
            answered = True
            spend.record(meta.get("input_tokens"), meta.get("output_tokens"))
        except VisionError as exc:
            if exc.code in BILLED_FAILURES:
                spend.record(None, None)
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
