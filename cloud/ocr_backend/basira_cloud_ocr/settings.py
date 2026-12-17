"""
Settings of the cloud OCR backend, read once from the environment (never from a file in git).

    OPENAI_API_KEY                server-side only; the phone never sees it
    OPENAI_VISION_MODEL           default gpt-6-luna (cheapest current model with image input)
    OPENAI_IMAGE_DETAIL           low | high | auto | original (default high)
    OPENAI_REASONING_EFFORT       sent only when set (default none: transcription needs no reasoning)
    OPENAI_MAX_OUTPUT_TOKENS      cap on the answer (default 1500)
    OPENAI_MAX_RETRIES            SDK retries of one OpenAI call (default 0: the phone's deadline is short)
    OCR_TIMEOUT_SECONDS           one OpenAI call, end to end (default 25)
    OCR_MAX_IMAGES                images per request (default 3)
    OCR_MAX_IMAGE_BYTES           one JPEG (default 4 MiB)
    OCR_MAX_IMAGE_SIDE            longest side accepted, in pixels (default 4096)
    BASIRA_OCR_CLIENT_TOKEN_SHA256  comma-separated SHA-256 hex digests of the phone tokens
    OCR_RATE_PER_MINUTE           requests per token per minute (default 6)
    OCR_RATE_PER_DAY              requests per token per UTC day (default 300): a cost ceiling
    OCR_SERVICE_PER_DAY           readings sent to OpenAI per UTC day, all phones together (default 200)
    OCR_DAILY_BUDGET_USD          estimated OpenAI spend per UTC day; readings stop once reached
                                  (default 1.00; 0 switches the budget off)
    OPENAI_PRICE_INPUT_PER_M      USD per 1M input tokens used for that estimate (default 0.10)
    OPENAI_PRICE_OUTPUT_PER_M     USD per 1M output tokens (default 0.50)
    OCR_TOTAL_LIMIT               readings sent to OpenAI in total, ever (default 0 = no total cap)
    OCR_TOTAL_BUDGET_USD          estimated OpenAI spend in total, ever (default 0 = no total cap)
    OCR_USAGE_FILE                JSON file that keeps every counter across restarts (e.g. on a
                                  Railway volume: /data/usage.json). If set and it cannot be read
                                  or written, readings are refused. Empty: memory only.

Without OCR_USAGE_FILE the counters live in this process's memory: a restart or redeploy starts
them again from zero. The OpenAI project's own budget (platform.openai.com, Limits) is the ceiling that survives
restarts; set it as well.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

DETAILS = ("low", "high", "auto", "original")
EFFORTS = ("", "none", "minimal", "low", "medium", "high")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _int(name, default):
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


def _float(name, default):
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else default


@dataclass(frozen=True)
class Settings:
    openai_api_key: str = ""
    model: str = "gpt-6-luna"
    detail: str = "high"
    reasoning_effort: str = "none"
    max_output_tokens: int = 1500
    max_retries: int = 0
    timeout_s: float = 25.0
    max_images: int = 3
    max_image_bytes: int = 4 * 1024 * 1024
    max_image_side: int = 4096
    client_token_digests: frozenset = field(default_factory=frozenset)
    rate_per_minute: int = 6
    rate_per_day: int = 300
    service_per_day: int = 200
    daily_budget_usd: float = 1.00
    price_input_per_m: float = 0.10
    price_output_per_m: float = 0.50
    total_limit: int = 0
    total_budget_usd: float = 0.0
    usage_file: str = ""

    @property
    def max_body_bytes(self):
        # Images plus the small text fields and multipart framing.
        return self.max_images * self.max_image_bytes + 64 * 1024

    def problems(self):
        out = []
        if not self.openai_api_key:
            out.append("OPENAI_API_KEY is not set")
        if not self.client_token_digests:
            out.append("BASIRA_OCR_CLIENT_TOKEN_SHA256 has no valid digest: no phone can call the service")
        if self.detail not in DETAILS:
            out.append(f"OPENAI_IMAGE_DETAIL must be one of {', '.join(DETAILS)}")
        if self.reasoning_effort not in EFFORTS:
            out.append(f"OPENAI_REASONING_EFFORT must be empty or one of {', '.join(EFFORTS[1:])}")
        if not 1 <= self.max_images <= 5:
            out.append("OCR_MAX_IMAGES must be 1..5")
        if not 2.0 <= self.timeout_s <= 120.0:
            out.append("OCR_TIMEOUT_SECONDS must be 2..120")
        if not 0 <= self.max_retries <= 2:
            out.append("OPENAI_MAX_RETRIES must be 0..2")
        if not 100_000 <= self.max_image_bytes <= 20 * 1024 * 1024:
            out.append("OCR_MAX_IMAGE_BYTES must be 100000..20971520")
        if self.rate_per_minute < 1 or self.rate_per_day < 1 or self.service_per_day < 1:
            out.append("OCR_RATE_PER_MINUTE, OCR_RATE_PER_DAY and OCR_SERVICE_PER_DAY must be at least 1")
        if not 0 <= self.daily_budget_usd <= 100:
            out.append("OCR_DAILY_BUDGET_USD must be 0..100")
        if self.total_limit < 0 or not 0 <= self.total_budget_usd <= 1000:
            out.append("OCR_TOTAL_LIMIT must be >= 0 and OCR_TOTAL_BUDGET_USD 0..1000")
        if self.price_input_per_m <= 0 or self.price_output_per_m <= 0:
            out.append("OPENAI_PRICE_INPUT_PER_M and OPENAI_PRICE_OUTPUT_PER_M must be above 0")
        return out


def from_env():
    digests = frozenset(d.strip().lower() for d in os.getenv("BASIRA_OCR_CLIENT_TOKEN_SHA256", "").split(",")
                        if _HEX64.fullmatch(d.strip().lower()))
    return Settings(
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        model=os.getenv("OPENAI_VISION_MODEL", "").strip() or "gpt-6-luna",
        detail=os.getenv("OPENAI_IMAGE_DETAIL", "").strip().lower() or "high",
        reasoning_effort=os.getenv("OPENAI_REASONING_EFFORT", "none").strip().lower(),
        max_output_tokens=_int("OPENAI_MAX_OUTPUT_TOKENS", 1500),
        max_retries=_int("OPENAI_MAX_RETRIES", 0),
        timeout_s=_float("OCR_TIMEOUT_SECONDS", 25.0),
        max_images=_int("OCR_MAX_IMAGES", 3),
        max_image_bytes=_int("OCR_MAX_IMAGE_BYTES", 4 * 1024 * 1024),
        max_image_side=_int("OCR_MAX_IMAGE_SIDE", 4096),
        client_token_digests=digests,
        rate_per_minute=_int("OCR_RATE_PER_MINUTE", 6),
        rate_per_day=_int("OCR_RATE_PER_DAY", 300),
        service_per_day=_int("OCR_SERVICE_PER_DAY", 200),
        daily_budget_usd=_float("OCR_DAILY_BUDGET_USD", 1.00),
        price_input_per_m=_float("OPENAI_PRICE_INPUT_PER_M", 0.10),
        price_output_per_m=_float("OPENAI_PRICE_OUTPUT_PER_M", 0.50),
        total_limit=_int("OCR_TOTAL_LIMIT", 0),
        total_budget_usd=_float("OCR_TOTAL_BUDGET_USD", 0.0),
        usage_file=os.getenv("OCR_USAGE_FILE", "").strip(),
    )


def ask_for_api_key():
    """For runs on a person's own PC: when OPENAI_API_KEY is not set, ask for it with hidden input
    and put it in THIS process's environment only (gone when the process ends; never written to
    disk, never printed, never in the shell history). Returns True when a key is available."""
    if os.getenv("OPENAI_API_KEY", "").strip():
        return True
    import getpass
    key = getpass.getpass("OpenAI API key (hidden, kept in memory only; Enter to skip): ").strip()
    if key:
        os.environ["OPENAI_API_KEY"] = key
    return bool(key)
