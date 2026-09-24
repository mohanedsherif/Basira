"""Fakes shared by the SOS tests: no real time, camera, speaker, network or caregiver."""

import numpy as np
import requests

TOKEN = "123456789:AAH-test_token_value_abcdefghijklmnopqrstu"
CHAT  = "-1001234567890"


class FakeClock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class FakeTimer:
    """threading.Timer stand-in; tests fire it explicitly."""
    created = []

    def __init__(self, interval, fn, args=()):
        self.interval, self.fn, self.args = interval, fn, args
        self.cancelled = self.started = False
        self.daemon = True
        FakeTimer.created.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn(*self.args)


class FakeVoice:
    def __init__(self, fail=False):
        self.said, self.fail = [], fail

    def say_lang(self, text, lang, priority="high", fallback=None, keep=False):
        if self.fail:
            raise RuntimeError("audio device gone")
        self.said.append((lang, text))
        self.calls = getattr(self, "calls", []) + [(text, priority, fallback, keep)]


class FakeFrameSource:
    def __init__(self, clock, frame=None, age=0.0):
        self.clock = clock
        self.frame = np.full((480, 640, 3), 90, np.uint8) if frame is None else frame
        self.age = age

    def get_frame_with_time(self):
        if self.frame is None:
            return None, None
        return self.frame.copy(), self.clock() - self.age


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def ok(message_id=42):
    return FakeResponse(200, {"ok": True, "result": {"message_id": message_id, "chat": {"id": int(CHAT)}}})


def error(status, description="", retry_after=None):
    body = {"ok": False, "error_code": status, "description": description}
    if retry_after is not None:
        body["parameters"] = {"retry_after": retry_after}
    return FakeResponse(status, body)


def connect_failure():
    """What requests raises when DNS / TCP connect fails (the URL, with the token, is in the text)."""
    from urllib3.exceptions import MaxRetryError, NewConnectionError
    url = f"/bot{TOKEN}/sendPhoto"
    reason = NewConnectionError(None, "Failed to establish a new connection")
    return requests.ConnectionError(MaxRetryError(None, url, reason), request=None)


class FakeSession:
    """requests.Session stand-in: answers (or raises) from a script, records every call."""

    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def post(self, url, data=None, files=None, timeout=None):
        self.calls.append({"url": url, "method": url.rsplit("/", 1)[1], "data": data,
                           "files": files, "timeout": timeout})
        item = self.script.pop(0) if self.script else ok()
        if isinstance(item, BaseException):
            raise item
        return item
