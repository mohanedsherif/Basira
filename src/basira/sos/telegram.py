"""
sos/telegram.py — Deliver an SOS to the caregiver through the official Telegram Bot API.

    POST https://api.telegram.org/bot<token>/sendPhoto    multipart: chat_id, caption, photo
    POST https://api.telegram.org/bot<token>/sendMessage  text-only fallback

Every response is checked for both the HTTP status and Telegram's {"ok": true,
"result": {"message_id": ...}} body. Outcomes are honest:

    sent              Telegram accepted the message (not: the caregiver read it)
    failed            definitely not delivered (bad token/chat, network down before sending,
                      retries used up)
    delivery_unknown  the request may have reached Telegram (read timeout, dropped
                      connection, 5xx, unreadable answer) — never retried, and never
                      followed by a text fallback, so the caregiver can't get duplicates

The Bot API has no idempotency key, so exactly-once delivery is impossible to
guarantee over the network; Basira instead never repeats a request that may
already have arrived, and reports that case honestly.

Only requests that certainly did not reach Telegram are retried: connection
failures before sending and 429 flood control (honouring retry_after), with a
bounded number of attempts.

The token is part of the request URL, so neither the URL nor raw exception text
(which requests fills with the URL) is ever printed or stored.
"""

import re
import threading
from dataclasses import dataclass

import requests

API_BASE        = "https://api.telegram.org"
CONNECT_TIMEOUT = 5
READ_TIMEOUT    = 20
MAX_ATTEMPTS    = 3        # per request, only for failures that certainly didn't send
MAX_RETRY_AFTER = 30       # seconds; longer flood-control waits are reported as failed
NETWORK_BACKOFF = (2, 4)   # seconds between connection retries

TOKEN_RE   = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
CHAT_ID_RE = re.compile(r"^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31})$")


@dataclass
class Delivery:
    status: str                    # "sent" | "failed" | "delivery_unknown" | "aborted" (lost ownership)
    delivery_kind: str = None      # "photo" | "text_only" | None
    message_id: int = None
    error_code: str = None
    attempts: int = 0


class _Answer:
    """Classified result of one HTTP request."""

    def __init__(self, kind, error_code=None, message_id=None, retry_after=None):
        # kind: ok | retry | failed | unknown | photo_rejected | aborted
        self.kind, self.error_code = kind, error_code
        self.message_id, self.retry_after = message_id, retry_after


def validate_credentials(token, chat_id):
    """Names of the settings that are missing or malformed (values are never echoed)."""
    problems = []
    if not token:
        problems.append("TELEGRAM_BOT_TOKEN is not set")
    elif not TOKEN_RE.match(token):
        problems.append("TELEGRAM_BOT_TOKEN is not a valid bot token (expected 123456:ABC...)")
    if not chat_id:
        problems.append("TELEGRAM_CHAT_ID is not set")
    elif not CHAT_ID_RE.match(chat_id):
        problems.append("TELEGRAM_CHAT_ID is not a numeric chat ID or @channel name")
    return problems


class TelegramClient:
    def __init__(self, token, chat_id, session=None, sleep=None, stop_event=None):
        self._token  = token
        self.chat_id = chat_id
        self.http    = session or requests.Session()
        self._stop   = stop_event or threading.Event()
        self._sleep  = sleep or self._stop.wait     # interruptible by shutdown

    def __repr__(self):                              # never show the token
        return f"TelegramClient(chat_id={self.chat_id!r})"

    def redact(self, text):
        return str(text).replace(self._token, "<token>") if self._token else str(text)

    # ── Public ────────────────────────────────────────

    def deliver(self, text, photo_jpeg=None, before_send=None):
        """
        Send the alert: photo + caption, or text only. Returns a Delivery.
        before_send() runs right before every outbound request; if it returns False
        nothing more is sent and the Delivery is "aborted" (another worker owns the event).
        """
        attempts = 0
        if photo_jpeg:
            answer, n = self._request("sendPhoto", {"chat_id": self.chat_id, "caption": text},
                                      files={"photo": ("basira_sos.jpg", photo_jpeg, "image/jpeg")},
                                      before_send=before_send)
            attempts += n
            if answer.kind == "ok":
                return Delivery("sent", "photo", answer.message_id, None, attempts)
            if answer.kind != "photo_rejected":
                return self._final(answer, attempts)
            print("[SOS] Telegram rejected the photo — sending the alert as text")
        answer, n = self._request("sendMessage", {"chat_id": self.chat_id, "text": text},
                                  before_send=before_send)
        attempts += n
        if answer.kind == "ok":
            return Delivery("sent", "text_only", answer.message_id, None, attempts)
        return self._final(answer, attempts)

    def send_test_message(self, text):
        """Plain message for a manual setup check; no SOS event is involved."""
        answer, n = self._request("sendMessage", {"chat_id": self.chat_id, "text": text})
        if answer.kind == "ok":
            return Delivery("sent", "text_only", answer.message_id, None, n)
        return self._final(answer, n)

    # ── HTTP ──────────────────────────────────────────

    @staticmethod
    def _final(answer, attempts):
        status = {"unknown": "delivery_unknown", "aborted": "aborted"}.get(answer.kind, "failed")
        return Delivery(status, None, None, answer.error_code, attempts)

    def _request(self, method, data, files=None, before_send=None):
        """(answer, attempts). Retries only what certainly did not reach Telegram."""
        url = f"{API_BASE}/bot{self._token}/{method}"
        network_retries = 0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if before_send is not None and not before_send():
                return _Answer("aborted"), attempt - 1
            answer = self._post_once(url, method, data, files)
            if answer.kind != "retry" or attempt == MAX_ATTEMPTS or self._stop.is_set():
                if answer.kind == "retry":                       # out of attempts
                    answer = _Answer("failed", answer.error_code)
                return answer, attempt
            if answer.retry_after is not None:
                wait = answer.retry_after
                print(f"[SOS] Telegram flood control — retrying {method} in {wait}s")
            else:
                wait = NETWORK_BACKOFF[min(network_retries, len(NETWORK_BACKOFF) - 1)]
                network_retries += 1
                print(f"[SOS] Can't reach Telegram — retrying {method} in {wait}s")
            self._sleep(wait)
        return answer, MAX_ATTEMPTS

    def _post_once(self, url, method, data, files):
        try:
            resp = self.http.post(url, data=data, files=files, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        except requests.ConnectTimeout:
            return _Answer("retry", "network_error")                    # never connected: not sent
        except requests.ReadTimeout:
            return _Answer("unknown", "timeout")                        # sent, answer lost
        except requests.ConnectionError as e:
            if _never_connected(e):
                return _Answer("retry", "network_error")
            return _Answer("unknown", "connection_lost")
        except requests.RequestException:
            return _Answer("unknown", "connection_lost")
        return self._classify(method, resp)

    @staticmethod
    def _classify(method, resp):
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            body = {}
        status = resp.status_code
        if status == 200 and body.get("ok") is True:
            result = body.get("result")
            message_id = result.get("message_id") if isinstance(result, dict) else None
            if isinstance(message_id, int):
                return _Answer("ok", message_id=message_id)
            return _Answer("unknown", "invalid_response")
        description = str(body.get("description") or "").lower()
        if status == 429:
            params = body.get("parameters") if isinstance(body.get("parameters"), dict) else {}
            retry_after = params.get("retry_after")
            if isinstance(retry_after, int) and 0 <= retry_after <= MAX_RETRY_AFTER:
                return _Answer("retry", "rate_limited", retry_after=retry_after)
            return _Answer("failed", "rate_limited")
        if status in (401, 404):
            return _Answer("failed", "invalid_credentials")   # Telegram answers 404 for a malformed token
        if status == 403:
            return _Answer("failed", "chat_forbidden")
        if status == 400:
            if "chat not found" in description or "chat_id" in description:
                return _Answer("failed", "chat_not_found")
            if "blocked" in description or "can't initiate" in description:
                return _Answer("failed", "chat_forbidden")
            if method == "sendPhoto":
                return _Answer("photo_rejected", "bad_request")
            return _Answer("failed", "bad_request")
        if status == 200:
            return _Answer("unknown", "invalid_response")      # HTTP OK but body not ok/unreadable
        if 500 <= status < 600:
            return _Answer("unknown", "provider_error")
        return _Answer("failed", "bad_request")


def _never_connected(error):
    """True for DNS / refused / unreachable errors, where no byte of the request was sent."""
    from urllib3.exceptions import MaxRetryError, NameResolutionError, NewConnectionError
    reason = error.args[0] if error.args else None
    if isinstance(reason, MaxRetryError):
        reason = reason.reason
    return isinstance(reason, (NewConnectionError, NameResolutionError))
