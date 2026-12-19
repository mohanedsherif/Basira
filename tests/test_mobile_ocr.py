"""Phone-assisted text reading: job lifecycle, API, speech, voice assistant, camera, safety.

Every OCR "provider" here is a deterministic stand-in written in this file. These tests prove
the glasses-side logic; they say nothing about the accuracy of any real OCR engine.
"""

import json
import threading
import time

import cv2
import numpy as np
import pytest
import requests

from basira.api.server import ApiServer
from basira.camera import sources
from basira.camera.sources import CaptureCamera
from basira.config import Config
from basira.control.controller import Controller
from basira.perception import ocr_jobs as J
from basira.perception.ocr_capture import assess, encode_jpeg
from basira.services import sos as S
from basira.speech import phrases
from basira.voice_assistant import assistant as A
from basira.voice_assistant.recorder import Recording
from basira.voice_assistant.transcriber import Transcript

TOKEN = "ocr-test-token"
PROVIDERS = [{"id": "mlkit_latin", "languages": ["en"], "offline": True, "available": True}]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def manager(clock=None, **kw):
    clock = clock or Clock()
    finished = []
    m = J.OcrJobManager(clock=clock, wall_clock=lambda: 1.7e9, on_finished=finished.append, **kw)
    return m, clock, finished


def text_frame():
    frame = np.full((480, 640, 3), 235, np.uint8)
    cv2.putText(frame, "WELCOME TO BASIRA", (40, 240), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (20, 20, 20), 4)
    return frame


JPEG = encode_jpeg(text_frame())[0]


def ready_job(m, origin="app"):
    job = m.create(origin, "mobile", context={"speak": True})
    assert m.attach_image(job["id"], JPEG, {"width": 640, "height": 480}, {"hints": []}, 12)
    m.heartbeat("phone-1", PROVIDERS)
    return job["id"]


def result(text="Welcome to Basira", status="completed", **extra):
    body = {"status": status, "provider": "mlkit_latin", "processing_ms": 420,
            "lines": [{"text": text, "language": "en", "confidence": None}] if text else []}
    body.update(extra)
    return body


# ── Job manager ──────────────────────────────────────────────────────────────

def test_full_lifecycle_and_image_is_dropped_at_the_end():
    m, _, finished = manager()
    job_id = ready_job(m)
    assert m.get(job_id)["state"] == J.PENDING
    claim = m.claim(job_id, "phone-1")
    assert m.get(job_id)["state"] == J.CLAIMED
    assert m.image(job_id, claim["claim_token"]) == JPEG
    assert m.get(job_id)["state"] == J.PROCESSING
    view, duplicate = m.submit(job_id, claim["claim_token"], result())
    assert not duplicate and view["state"] == J.COMPLETED and view["text"] == "Welcome to Basira"
    assert view["image"] is None and "claim_token" not in str(view)
    assert len(finished) == 1 and finished[0]["lines"][0]["confidence"] is None   # never invented
    with pytest.raises(J.JobError) as e:
        m.image(job_id, claim["claim_token"])
    assert e.value.status == 410


def test_only_the_claim_holder_gets_the_image_or_posts_a_result():
    m, _, finished = manager()
    job_id = ready_job(m)
    claim = m.claim(job_id, "phone-1")
    valid = claim["claim_token"]
    # One character off, always: token_urlsafe may itself end in "x", and then valid[:-1] + "x"
    # would be the valid token (about 1 run in 64).
    near_miss = valid[:-1] + ("y" if valid.endswith("x") else "x")
    assert near_miss != valid and len(near_miss) == len(valid)
    for token in (None, "", "guess", near_miss):
        with pytest.raises(J.JobError) as e:
            m.image(job_id, token)
        assert e.value.code == "stale_claim"
        with pytest.raises(J.JobError):
            m.submit(job_id, token, result())
    with pytest.raises(J.JobError) as e:           # a second phone cannot claim it too
        m.claim(job_id, "phone-2")
    assert e.value.status == 409
    assert finished == []


def test_repeated_result_is_idempotent_and_spoken_once():
    m, _, finished = manager()
    job_id = ready_job(m)
    token = m.claim(job_id, "phone-1")["claim_token"]
    m.submit(job_id, token, result())
    view, duplicate = m.submit(job_id, token, result())        # retry after a lost reply
    assert duplicate and view["state"] == J.COMPLETED
    with pytest.raises(J.JobError) as e:                         # a different answer is refused
        m.submit(job_id, token, result("Something else"))
    assert e.value.code == "conflicting_result"
    with pytest.raises(J.JobError):
        m.submit(job_id, "other-token", result())
    assert len(finished) == 1 and m.counters["duplicate_results"] == 1


def test_one_job_at_a_time_and_rate_limit():
    m, clock, _ = manager(max_per_minute=2)
    job_id = ready_job(m)
    with pytest.raises(J.Busy):
        m.create("voice", "mobile")
    m.cancel(job_id)
    m.create("app", "mobile")
    m.cancel_active()
    with pytest.raises(J.RateLimited):
        m.create("app", "mobile")
    clock.now += 61
    m.create("app", "mobile")


def test_job_expires_and_the_user_is_told_once():
    m, clock, finished = manager(timeout=10)
    job_id = ready_job(m)
    m.claim(job_id, "phone-1")
    clock.now += 10.1
    m.reap()
    m.reap()
    assert [f["state"] for f in finished] == [J.EXPIRED] and finished[0]["error_code"] == "timeout"


def test_lapsed_claim_is_retried_then_fails():
    m, clock, finished = manager(timeout=60, claim_seconds=5, max_attempts=2)
    job_id = ready_job(m)
    stale = m.claim(job_id, "phone-1")["claim_token"]
    clock.now += 5.1
    m.reap()
    assert m.get(job_id)["state"] == J.PENDING and finished == []
    with pytest.raises(J.JobError):                       # the lapsed claim cannot post any more
        m.submit(job_id, stale, result())
    m.claim(job_id, "phone-2")
    clock.now += 5.1
    m.reap()
    assert finished[0]["state"] == J.FAILED and finished[0]["error_code"] == "worker_timeout"


def test_cancel_during_capture_drops_the_picture_and_refuses_a_late_result():
    m, _, finished = manager()
    job = m.create("app", "mobile")
    m.cancel(job["id"])
    assert m.attach_image(job["id"], JPEG) is False
    assert finished[0]["state"] == J.CANCELLED
    job_id = ready_job(m)
    token = m.claim(job_id, "phone-1")["claim_token"]
    m.cancel(job_id)
    with pytest.raises(J.JobError) as e:
        m.submit(job_id, token, result())
    assert e.value.status == 409 and len(finished) == 2


@pytest.mark.parametrize("body", [
    None, [], {"status": "done", "provider": "x"}, {"status": "completed", "provider": "Bad Provider!"},
    {"status": "completed", "provider": "p", "lines": "text"},
    {"status": "completed", "provider": "p", "lines": [{"text": 5}]},
    {"status": "completed", "provider": "p", "lines": [{"text": "a", "confidence": 1.5}]},
    {"status": "completed", "provider": "p", "lines": [{"text": "a", "confidence": True}]},
    {"status": "completed", "provider": "p", "processing_ms": -1},
    {"status": "completed", "provider": "p", "lines": [{"text": "x"}] * (J.MAX_LINES + 1)},
    {"status": "failed", "provider": "p"},
    {"status": "failed", "provider": "p", "error_code": "Not A Code"},
])
def test_malformed_results_are_rejected_and_the_job_stays_open(body):
    m, _, finished = manager()
    job_id = ready_job(m)
    token = m.claim(job_id, "phone-1")["claim_token"]
    with pytest.raises(J.JobError) as e:
        m.submit(job_id, token, body)
    assert e.value.status == 400 and finished == []
    m.submit(job_id, token, result())             # the phone can still post a valid one
    assert finished[0]["state"] == J.COMPLETED


def test_arabic_mixed_and_hostile_unicode():
    m, _, finished = manager()
    job_id = ready_job(m)
    token = m.claim(job_id, "phone-1")["claim_token"]
    body = {"status": "completed", "provider": "vision", "lines": [
        {"text": "مرحبا بكم في بصيرة", "language": "xx"},
        {"text": "Room 204 الغرفة", "language": "en", "confidence": 0.91},
        {"text": "safe‮evil\u0000\u0007 text\n", "language": "en"},
        {"text": "   ​‪  "},
    ]}
    view, _ = m.submit(job_id, token, body)
    lines = view["lines"]
    assert lines[0] == {"text": "مرحبا بكم في بصيرة", "language": "ar", "confidence": None}
    # Mixed line: the script with more letters picks the voice (6 Arabic letters vs 4 Latin).
    assert lines[1]["language"] == "ar" and lines[1]["confidence"] == 0.91
    assert lines[2] == {"text": "safeevil text", "language": "en", "confidence": None}
    assert all("‮" not in l["text"] and "\x00" not in l["text"] for l in lines)
    assert len(lines) == 3


def test_completed_without_text_is_no_text_and_failure_codes_kept():
    m, _, finished = manager()
    job_id = ready_job(m)
    token = m.claim(job_id, "phone-1")["claim_token"]
    m.submit(job_id, token, result(text=""))
    assert finished[-1]["state"] == J.NO_TEXT
    job_id = ready_job(m)
    token = m.claim(job_id, "phone-1")["claim_token"]
    m.submit(job_id, token, {"status": "failed", "provider": "mlkit_latin", "error_code": "unsupported_language",
                             "error": "Arabic is not supported on this phone"})
    assert finished[-1]["state"] == J.FAILED and finished[-1]["error_code"] == "unsupported_language"


def test_worker_presence_needs_a_working_provider_and_goes_stale():
    m, clock, _ = manager(worker_stale_seconds=10)
    assert not m.worker_online()
    m.heartbeat("phone-1", [{"id": "mlkit_latin", "languages": ["en"], "available": False}])
    assert not m.worker_online()
    m.heartbeat("phone-1", PROVIDERS)
    assert m.worker_online() and m.online_languages() == ["en"]
    clock.now += 10.5
    assert not m.worker_online()
    for bad in (None, "", "x" * 65, "../etc", "a b"):
        with pytest.raises(J.JobError):
            m.heartbeat(bad, PROVIDERS)


def test_restart_loses_jobs_and_images_by_design():
    m, _, _ = manager()
    job_id = ready_job(m)
    fresh, _, _ = manager()                       # a restarted process: nothing survives
    with pytest.raises(J.JobError) as e:
        fresh.get(job_id)
    assert e.value.status == 404


def test_concurrent_claims_have_exactly_one_winner():
    m, _, _ = manager()
    job_id = ready_job(m)
    wins, errors = [], []

    def grab(i):
        try:
            wins.append(m.claim(job_id, f"phone-{i}"))
        except J.JobError as e:
            errors.append(e.status)

    threads = [threading.Thread(target=grab, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1 and errors == [409] * 19


def test_long_poll_wakes_when_a_job_is_published():
    m, _, _ = manager(clock=time.monotonic)
    m.heartbeat("phone-1", PROVIDERS)
    job = m.create("app", "mobile")
    threading.Timer(0.2, lambda: m.attach_image(job["id"], JPEG)).start()
    started = time.monotonic()
    jobs = m.wait_for_pending("phone-1", 5)
    assert jobs and jobs[0]["id"] == job["id"] and time.monotonic() - started < 2
    assert "context" not in jobs[0] and "capture" not in jobs[0]


# ── Capture quality and encoding ─────────────────────────────────────────────

def test_quality_hints_are_conservative():
    assert assess(text_frame())["hints"] == []
    dark = (text_frame() * 0.1).astype(np.uint8)
    assert "too_dark" in assess(dark)["hints"]
    blurred = cv2.GaussianBlur(text_frame(), (51, 51), 20)
    assert "blurred" in assess(blurred)["hints"]
    assert assess(text_frame())["thresholds"] == "provisional"


def test_jpeg_respects_the_size_limit():
    noisy = np.random.default_rng(1).integers(0, 255, (1296, 2304, 3), np.uint8)
    data, w, h, q = encode_jpeg(noisy, 95, 400_000)
    assert len(data) <= 400_000 and data[:2] == b"\xff\xd8" and w < 2304


# ── Camera ───────────────────────────────────────────────────────────────────

class ManualCamera(CaptureCamera):
    def __init__(self):
        super().__init__("manual")

    def push(self, frame):
        self._publish(frame)


def test_still_is_a_new_frame_never_the_old_one():
    cam = ManualCamera()
    cam.push(np.zeros((10, 10, 3), np.uint8))
    with pytest.raises(RuntimeError, match="No fresh camera frame"):
        cam.capture_still(timeout=0.15)                      # frozen camera: refused, not stale
    threading.Timer(0.05, lambda: cam.push(np.ones((10, 10, 3), np.uint8))).start()
    frame, info = cam.capture_still(timeout=2)
    assert frame.max() == 1 and info["fresh"] is True and info["interruption_ms"] == 0


@pytest.fixture
def picam(monkeypatch):
    from fake_picamera2 import install
    fake = install(monkeypatch)
    monkeypatch.setattr(Config, "CAMERA_ROTATION", 180)
    return fake


def _started_picamera(picam):
    cam = sources.Picamera2Camera(width=64, height=48)
    cam._open()
    return cam, picam.instances[-1]


def test_csi_still_autofocuses_holds_focus_and_restores_continuous_af(picam):
    cam, device = _started_picamera(picam)
    frame, info = cam.capture_still(timeout=2)
    assert frame.shape == (Config.CAMERA_STILL_HEIGHT, Config.CAMERA_STILL_WIDTH, 3)
    assert info["autofocus"] == "focused" and info["LensPosition"] == 3.5
    assert device.still_configs[-1]["controls"] == {"AfMode": 0, "LensPosition": 3.5}
    assert device.set_controls_calls[-1] == {"AfMode": 2}
    assert cam.still_interruptions_ms and info["interruption_ms"] == cam.still_interruptions_ms[-1]


def test_csi_still_failure_still_restores_af_and_records_the_pause(picam, monkeypatch):
    cam, device = _started_picamera(picam)

    def broken(*a, **k):
        raise RuntimeError("pipeline handler error")

    monkeypatch.setattr(device, "switch_mode_and_capture_request", broken)
    with pytest.raises(RuntimeError):
        cam.capture_still(timeout=1)
    assert device.set_controls_calls[-1] == {"AfMode": 2} and len(cam.still_interruptions_ms) == 1


def test_csi_autofocus_wait_is_bounded(picam, monkeypatch):
    monkeypatch.setattr(Config, "OCR_AUTOFOCUS_TIMEOUT", 0.2)
    cam, device = _started_picamera(picam)
    device.af_never_settles = True
    started = time.monotonic()
    frame, info = cam.capture_still(timeout=2)
    assert info["autofocus"] == "timeout" and time.monotonic() - started < 1.5
    assert device.still_configs[-1]["controls"] == {}       # no focus to hold: camera default


# ── Controller, API and speech ───────────────────────────────────────────────

class StubCamera:
    connected, last_error = True, None

    def __init__(self, fail=False, dark=False):
        self.fail, self.dark = fail, dark

    def capture_still(self):
        if self.fail:
            raise RuntimeError("camera gone")
        frame = text_frame()
        if self.dark == "black":
            return (frame * 0.02).astype(np.uint8), {"source": "stub", "fresh": True}
        return ((frame * 0.15).astype(np.uint8) if self.dark else frame), {"source": "stub", "fresh": True}

    def capture_high_resolution(self):
        return text_frame()

    def get_frame(self):
        return text_frame()


class StubDetector:
    recent_alerts = []

    def status(self):
        return {"detection_state": "ACTIVE"}

    def diagnostics(self):
        return {}

    def get_boxes(self):
        return []

    def request_scene_summary(self, english_only=False):
        pass


class RecordingVoice:
    muted = False

    def __init__(self):
        self.said, self.read = [], []

    def status(self):
        return {"running": True}

    def say(self, en, ar=None, priority="medium"):
        self.said.append((en, priority))

    def read_aloud(self, text, language="en"):
        self.read.append((text, language))


class NeverOcr:
    def read(self, image):
        raise AssertionError("EasyOCR must not run in mobile mode")


@pytest.fixture
def mobile(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    monkeypatch.setattr(Config, "OCR_PROVIDER", "mobile")         # the old name of mobile_cloud
    monkeypatch.setattr(Config, "OCR_ALLOW_CLOUD", False)
    monkeypatch.setattr(Config, "OCR_CAPTURE_INTERVAL_MS", 0)
    sos = S.SosService(S.SosStore(tmp_path / "db.sqlite3"), None)
    sos.start()
    controller = Controller(StubCamera(), StubDetector(), RecordingVoice(), sos, ocr_reader=NeverOcr())
    server = ApiServer(controller, host="127.0.0.1", port=0, token=TOKEN)
    server.start()
    base = f"http://127.0.0.1:{server.port}"
    http = requests.Session()
    http.headers["Authorization"] = f"Bearer {TOKEN}"
    yield base, http, controller
    server.stop()
    controller.close()
    sos.stop()


def until(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


def phone_reads(base, http, answer, worker="phone-1"):
    """One worker round as the app does it. Returns (job_id, claim token, image bytes, reply)."""
    jobs = http.post(f"{base}/ocr/worker/poll", json={"worker_id": worker, "providers": PROVIDERS,
                                                      "wait_s": 3}).json()["jobs"]
    assert len(jobs) == 1
    job_id = jobs[0]["id"]
    claim = http.post(f"{base}/ocr/jobs/{job_id}/claim", json={"worker_id": worker})
    assert claim.status_code == 200, claim.text
    token = claim.json()["claim_token"]
    image = http.get(f"{base}/ocr/jobs/{job_id}/image", headers={"X-Basira-Claim": token})
    assert image.status_code == 200
    reply = http.post(f"{base}/ocr/jobs/{job_id}/result", json={"claim_token": token, **answer})
    return job_id, token, image, reply


def register(base, http, worker="phone-1"):
    http.post(f"{base}/ocr/worker/poll", json={"worker_id": worker, "providers": PROVIDERS, "wait_s": 0})


@pytest.mark.parametrize("method,path", [
    ("GET", "/ocr/capabilities"), ("POST", "/ocr/request"), ("POST", "/ocr/cancel"), ("GET", "/ocr/jobs"),
    ("POST", "/ocr/worker/poll"), ("GET", "/ocr/jobs/0123456789abcdef"),
    ("POST", "/ocr/jobs/0123456789abcdef/claim"), ("GET", "/ocr/jobs/0123456789abcdef/image"),
    ("POST", "/ocr/jobs/0123456789abcdef/result"), ("POST", "/ocr/jobs/0123456789abcdef/cancel"),
])
def test_every_ocr_route_needs_the_api_token(mobile, method, path):
    base, _, _ = mobile
    assert requests.request(method, base + path, json={}).status_code == 401
    assert requests.request(method, base + path, json={}, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_phone_reads_and_the_glasses_speak_once(mobile):
    base, http, controller = mobile
    register(base, http)
    assert http.get(f"{base}/ocr/capabilities").json()["worker_online"] is True
    body = http.post(f"{base}/ocr/request", json={}).json()
    assert body["accepted"] is True and body["mode"] == "mobile_cloud"
    job_id, token, image, reply = phone_reads(base, http, result("Room 204"))
    assert image.headers["Content-Type"] == "image/jpeg" and image.headers["Cache-Control"] == "no-store"
    assert image.content[:2] == b"\xff\xd8"
    assert reply.status_code == 200 and reply.json()["accepted"] is True
    again = http.post(f"{base}/ocr/jobs/{job_id}/result", json={"claim_token": token, **result("Room 204")})
    assert again.json()["duplicate"] is True
    voice = controller.voice
    assert voice.read == [("Room 204", "en")]                      # exactly one spoken result
    assert (phrases.READING[0], "medium") in voice.said
    assert controller.last_result["ok"] and controller.last_result["job_id"] == job_id
    job = http.get(f"{base}/ocr/jobs/{job_id}").json()
    assert job["state"] == "completed" and job["image"] is None
    assert http.get(f"{base}/ocr/jobs/{job_id}/image", headers={"X-Basira-Claim": token}).status_code in (409, 410)


def test_without_a_phone_the_user_hears_why_at_once(mobile):
    base, http, controller = mobile
    body = http.post(f"{base}/commands/read").json()
    assert body["accepted"] is False
    assert controller.voice.said == [(phrases.READ_NO_PHONE[0], "medium")]
    assert controller.ocr_jobs.active_job() is None


def test_ids_and_claims_are_validated(mobile):
    base, http, _ = mobile
    for path in ("/ocr/jobs/..%2F..%2Fetc", "/ocr/jobs/ZZZZ", "/ocr/jobs/0123456789abcdef"):
        assert http.get(base + path).status_code == 404
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    assert until(lambda: http.get(f"{base}/ocr/jobs").json()["active"][0]["state"] == "pending")
    job_id = http.get(f"{base}/ocr/jobs").json()["active"][0]["id"]
    assert http.get(f"{base}/ocr/jobs/{job_id}/image").status_code == 409          # no claim yet
    assert http.post(f"{base}/ocr/jobs/{job_id}/claim", json={}).status_code == 400
    assert http.post(f"{base}/ocr/request", json={"english": "yes"}).status_code == 400
    claim = http.post(f"{base}/ocr/jobs/{job_id}/claim", json={"worker_id": "phone-1"}).json()
    wrong = http.get(f"{base}/ocr/jobs/{job_id}/image", headers={"X-Basira-Claim": "x" + claim["claim_token"]})
    assert wrong.status_code == 409 and wrong.json()["code"] == "stale_claim"
    huge = {"claim_token": claim["claim_token"], "status": "completed", "provider": "p",
            "lines": [{"text": "a" * 70_000}]}
    assert http.post(f"{base}/ocr/jobs/{job_id}/result", json=huge).status_code == 413


def test_second_request_while_reading_is_busy(mobile):
    base, http, controller = mobile
    register(base, http)
    assert http.post(f"{base}/ocr/request", json={}).json()["accepted"] is True
    assert http.post(f"{base}/ocr/request", json={}).json()["accepted"] is False
    assert (phrases.READING_BUSY[0], "low") in controller.voice.said


def test_cancel_stops_the_job_and_a_late_result_is_not_spoken(mobile):
    base, http, controller = mobile
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    jobs = http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "providers": PROVIDERS,
                                                      "wait_s": 3}).json()["jobs"]
    job_id = jobs[0]["id"]
    token = http.post(f"{base}/ocr/jobs/{job_id}/claim", json={"worker_id": "phone-1"}).json()["claim_token"]
    assert http.post(f"{base}/ocr/cancel").json()["cancelled"] is True
    late = http.post(f"{base}/ocr/jobs/{job_id}/result", json={"claim_token": token, **result()})
    assert late.status_code == 409
    assert controller.voice.read == [] and (phrases.READ_CANCELLED[0], "medium") in controller.voice.said


def test_camera_failure_is_announced_and_never_published(mobile):
    base, http, controller = mobile
    controller.camera.fail = True
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    assert until(lambda: (phrases.READ_CAMERA_FAILED[0], "medium") in controller.voice.said)
    assert http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "wait_s": 0}).json()["jobs"] == []


def test_no_text_on_a_dark_picture_gives_the_dark_hint(mobile):
    base, http, controller = mobile
    controller.camera.dark = True
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    phone_reads(base, http, result(text="", status="no_text"))
    said = [s for s, _ in controller.voice.said]
    assert said[-2:] == [phrases.NO_TEXT[0], phrases.READ_TOO_DARK[0]]


def test_all_black_photographs_are_never_sent_and_the_user_is_told(mobile):
    base, http, controller = mobile
    controller.camera.dark = "black"
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    assert until(lambda: controller.ocr_jobs.active_job() is None)
    assert http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "wait_s": 0}).json()["jobs"] == []
    assert controller.voice.said[-1] == (phrases.READ_UNCLEAR[0], "medium")
    assert http.get(f"{base}/ocr/jobs").json()["recent"][-1]["error_code"] == "images_unusable"


def test_phone_failure_codes_become_plain_speech(mobile):
    base, http, controller = mobile
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    phone_reads(base, http, {"status": "failed", "provider": "mlkit_latin", "error_code": "unsupported_language"})
    assert controller.voice.said[-1] == (phrases.READ_LANGUAGE[0], "medium")
    assert controller.last_result["ok"] is False


def test_spoken_text_is_capped(mobile, monkeypatch):
    base, http, controller = mobile
    monkeypatch.setattr(Config, "OCR_MAX_SPOKEN_CHARS", 30)
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    lines = [{"text": f"Line number {i} of a long page"} for i in range(10)]
    phone_reads(base, http, {"status": "completed", "provider": "p", "lines": lines})
    from basira.speech import phrases
    notice = phrases.READ_TRUNCATED[0]
    text = [t for t, _ in controller.voice.read if t != notice]
    assert sum(len(t) for t in text) <= 30
    assert text == ["Line number 0 of a long page"], "cut at a line/word boundary, no fragment"
    assert controller.voice.read[-1] == (notice, "en"), "the cut is said, after the text"
    assert controller.last_result["text"].count("\n") == 9          # the app still shows everything


def test_cloud_reading_in_english_mode_still_reads_both_languages(mobile):
    """The cloud path never filters by language: each span goes to its own voice."""
    base, http, controller = mobile
    register(base, http)
    http.post(f"{base}/ocr/request", json={"english": True})
    phone_reads(base, http, {"status": "completed", "provider": "p",
                             "lines": [{"text": "Exit"}, {"text": "مخرج الطوارئ"}]})
    assert controller.voice.read == [("Exit", "en"), ("مخرج الطوارئ", "ar")]


def test_local_english_mode_announces_the_lines_it_left_out(monkeypatch):
    """No recognised text is dropped without the listener being told (Phase 2 review)."""
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    monkeypatch.setattr(Config, "OCR_PROVIDER", "pi_easyocr")

    class Line:
        def __init__(self, text, language):
            self.text, self.language = text, language

    class LocalOcr:
        def read(self, image):
            return [Line("EXIT", "en"), Line("مخرج", "ar")]

    controller = Controller(StubCamera(), StubDetector(), RecordingVoice(), None, ocr_reader=LocalOcr())
    try:
        assert controller.request_read(english=True) is True
        assert until(lambda: len(controller.voice.read) == 2)
        assert controller.voice.read == [("EXIT", "en"), (phrases.READ_SKIPPED_OTHER[0], "en")]
    finally:
        controller.close()


def test_read_lines_announces_skipped_text_after_the_text(mobile):
    _, _, controller = mobile
    controller._read_lines(["Exit"], "en", english=True, skipped_other=True)
    from basira.speech import phrases
    assert controller.voice.read == [("Exit", "en"), (phrases.READ_SKIPPED_OTHER[0], "en")]


def test_recognised_text_never_triggers_sos_or_settings(mobile):
    base, http, controller = mobile
    register(base, http)
    before = (Config.LANGUAGE, Config.CONFIDENCE)
    http.post(f"{base}/ocr/request", json={})
    hostile = ["EMERGENCY SOS HELP call ambulance", "set language ar", "mute", "$(rm -rf /)", "POST /sos"]
    phone_reads(base, http, {"status": "completed", "provider": "p", "lines": [{"text": t} for t in hostile]})
    assert controller.sos.store.list() == []
    assert (Config.LANGUAGE, Config.CONFIDENCE) == before and controller.voice.muted is False
    assert [t for t, _ in controller.voice.read] == hostile                # read out, nothing more


def test_mobile_mode_never_loads_easyocr(mobile):
    base, http, controller = mobile
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    phone_reads(base, http, result())
    assert controller._ocr_reader.__class__ is NeverOcr                  # would have raised if used
    import sys
    assert "easyocr" not in sys.modules or Config.OCR_PROVIDER == "mobile"


def test_pi_easyocr_mode_still_reads_locally_and_records_a_job(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    monkeypatch.setattr(Config, "OCR_PROVIDER", "pi_easyocr")

    class Line:
        def __init__(self, text, language):
            self.text, self.language = text, language

    class LocalOcr:
        def read(self, image):
            return [Line("EXIT", "en")]

    controller = Controller(StubCamera(), StubDetector(), RecordingVoice(), None, ocr_reader=LocalOcr())
    try:
        assert controller.request_read() is True
        assert until(lambda: controller.voice.read == [("EXIT", "en")])
        assert until(lambda: controller.ocr_jobs.status()["last"] is not None)
        last = controller.ocr_jobs.status()["last"]
        assert last["state"] == "completed" and last["provider"] == "pi_easyocr" and last["text"] == "EXIT"
    finally:
        controller.close()


def test_off_mode_says_reading_is_disabled(monkeypatch):
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    monkeypatch.setattr(Config, "OCR_PROVIDER", "off")
    controller = Controller(StubCamera(), StubDetector(), RecordingVoice(), None, ocr_reader=NeverOcr())
    try:
        assert controller.request_read() is False
        assert controller.voice.said == [(phrases.READING_OFF[0], "medium")]
    finally:
        controller.close()


def test_config_validation_rejects_bad_ocr_settings(monkeypatch):
    monkeypatch.setattr(Config, "OCR_PROVIDER", "cloud_please")
    monkeypatch.setattr(Config, "OCR_JOB_TIMEOUT", 500.0)
    problems = " ".join(Config.validate())
    assert "BASIRA_OCR_PROVIDER" in problems and "BASIRA_OCR_JOB_TIMEOUT" in problems


def test_cloud_mode_is_the_glasses_side_consent(mobile, monkeypatch):
    base, http, _ = mobile
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    # mobile_cloud: choosing the provider on the glasses is their consent (the legacy flag is
    # ignored); the user's own consent is the cloud switch in the app (mobile/tests).
    job = http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "wait_s": 3}).json()["jobs"][0]
    assert job["cloud_allowed"] is True
    assert http.get(f"{base}/ocr/capabilities").json()["allow_cloud"] is True


# ── Real voice queue: hazard warnings outrank narration ──────────────────────

def test_danger_interrupts_ocr_narration_which_then_resumes(tmp_path, monkeypatch):
    from test_voice_pipeline import ScriptedPlayer, WritingEngine, wait_for
    from basira.speech import voice as voice_module
    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    monkeypatch.setattr(Config, "TTS_ENGINE", "null")
    monkeypatch.setattr(Config, "AUDIO_OUTPUT", "null")
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    monkeypatch.setattr(Config, "OCR_PROVIDER", "mobile")
    engine = voice_module.VoiceEngine()
    engine._engines = [WritingEngine()]
    engine._player = ScriptedPlayer(duration=0.2)
    engine.start()
    controller = Controller(StubCamera(), StubDetector(), engine, None, ocr_reader=NeverOcr())
    try:
        jobs = controller.ocr_jobs
        jobs.heartbeat("phone-1", PROVIDERS)
        assert controller.request_read() is True
        assert until(lambda: jobs.active_job() and jobs.active_job()["state"] == "pending")
        job_id = jobs.active_job()["id"]
        token = jobs.claim(job_id, "phone-1")["claim_token"]
        jobs.submit(job_id, token, {"status": "completed", "provider": "p",
                                    "lines": [{"text": "first line"}, {"text": "second line"}]})
        assert wait_for(lambda: engine._playing_priority == 2.5)
        engine.say("Danger, car ahead", None, "danger")
        assert wait_for(lambda: "second line" in list(engine.spoken_log), 5)
        log = list(engine.spoken_log)
        assert "Danger, car ahead" in log
        assert log.index("Danger, car ahead") < log.index("second line")
        assert engine._player.interrupted, "the warning cut into the narration"
        jobs.submit(job_id, token, {"status": "completed", "provider": "p",
                                    "lines": [{"text": "first line"}, {"text": "second line"}]})
        time.sleep(0.3)
        assert list(engine.spoken_log).count("second line") == 1      # duplicate result: no repeat
    finally:
        controller.close()
        engine.stop()


# ── Voice assistant: the whole question, with a simulated phone ──────────────

class FixedRecorder:
    source = "test"

    def problems(self):
        return []

    def record(self, workdir, seconds, cancel):
        return Recording(f"{workdir}/q.wav", seconds, 12000)


class FixedTranscriber:
    def __init__(self, text):
        self.text = text

    def problems(self):
        return []

    def transcribe(self, path, cancel):
        return Transcript(self.text, 0.9)


def simulated_phone(jobs, answer, stop, delay=0.05, refused=None):
    """A worker thread doing what the app's worker does, with a scripted OCR result."""
    refused = [] if refused is None else refused

    def run():
        jobs.heartbeat("phone-sim", PROVIDERS)
        while not stop.is_set():
            for job in jobs.wait_for_pending("phone-sim", 0.2):
                claim = jobs.claim(job["id"], "phone-sim")
                jobs.image(job["id"], claim["claim_token"])
                time.sleep(delay)
                if answer is not None:
                    try:
                        jobs.submit(job["id"], claim["claim_token"], answer)
                    except J.JobError as e:       # cancelled meanwhile: the app drops it too
                        refused.append(e.status)
            jobs.heartbeat("phone-sim", PROVIDERS)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def voice_session(controller, text):
    assistant = A.VoiceAssistant(controller, recorder=FixedRecorder(), transcriber=FixedTranscriber(text),
                                 enabled=True, cue=False)
    assistant.start()
    assert until(lambda: assistant.snapshot()["session"]["state"] not in A.ACTIVE_STATES, 15)
    return assistant, assistant.snapshot()["session"]


@pytest.fixture
def mobile_controller(monkeypatch):
    monkeypatch.setattr(Config, "OCR_ENABLED", True)
    monkeypatch.setattr(Config, "OCR_PROVIDER", "mobile")
    controller = Controller(StubCamera(), StubDetector(), RecordingVoice(), None, ocr_reader=NeverOcr())
    yield controller
    controller.close()


@pytest.mark.parametrize("question", ["read this text", "can you read this", "read the text in front of me"])
def test_voice_question_is_read_by_the_phone_end_to_end(mobile_controller, question):
    stop = threading.Event()
    simulated_phone(mobile_controller.ocr_jobs, result("Pharmacy open 24 hours"), stop)
    try:
        assert until(mobile_controller.ocr_jobs.worker_online)
        _, session = voice_session(mobile_controller, question)
    finally:
        stop.set()
    assert session["state"] == "done" and session["action"] == "read"
    assert session["response"] == "Pharmacy open 24 hours"
    assert mobile_controller.voice.read == [("Pharmacy open 24 hours", "en")]
    said = [s for s, _ in mobile_controller.voice.said]
    assert said.index(phrases.READING[0]) == 0                       # acknowledged before the answer


def test_voice_question_without_a_phone_is_a_failed_session(mobile_controller):
    _, session = voice_session(mobile_controller, "read this text")
    assert session["state"] == "failed" and session["error_code"] == "read_unavailable"
    assert mobile_controller.voice.read == []


def test_voice_question_when_the_phone_never_answers(mobile_controller):
    mobile_controller.ocr_jobs.timeout = 1.0
    mobile_controller.ocr_jobs.claim_seconds = 0.5
    stop = threading.Event()
    simulated_phone(mobile_controller.ocr_jobs, None, stop)
    try:
        assert until(mobile_controller.ocr_jobs.worker_online)
        _, session = voice_session(mobile_controller, "read this text")
    finally:
        stop.set()
    assert session["state"] == "failed" and session["error_code"] == "read_failed"
    assert mobile_controller.voice.read == []
    assert mobile_controller.voice.said[-1][0] in (phrases.READ_TIMEOUT[0],)


def test_voice_arabic_result_is_read_by_the_arabic_voice(mobile_controller):
    stop = threading.Event()
    simulated_phone(mobile_controller.ocr_jobs, {"status": "completed", "provider": "vision",
                                                 "lines": [{"text": "صيدلية"}]}, stop)
    try:
        assert until(mobile_controller.ocr_jobs.worker_online)
        _, session = voice_session(mobile_controller, "read this text")
    finally:
        stop.set()
    # Cloud reading: the Arabic line is spoken by the Arabic Piper voice, never the English one.
    assert mobile_controller.voice.read == [("صيدلية", "ar")]
    assert (phrases.TEXT_NOT_ENGLISH[0], "medium") not in mobile_controller.voice.said


def test_cancelling_the_voice_question_cancels_the_phone_job(mobile_controller):
    stop, refused = threading.Event(), []
    simulated_phone(mobile_controller.ocr_jobs, result("late"), stop, delay=1.5, refused=refused)
    try:
        assert until(mobile_controller.ocr_jobs.worker_online)
        assistant = A.VoiceAssistant(mobile_controller, recorder=FixedRecorder(),
                                     transcriber=FixedTranscriber("read this text"), enabled=True, cue=False)
        assistant.start()
        assert until(lambda: (assistant.snapshot()["session"] or {}).get("state") == "processing")
        assert until(lambda: (mobile_controller.ocr_jobs.active_job() or {}).get("state") == "processing")
        assistant.cancel()
        assert until(lambda: mobile_controller.ocr_jobs.active_job() is None)
        time.sleep(1.8)
    finally:
        stop.set()
    assert mobile_controller.voice.read == [] and refused == [409]
    assert assistant.snapshot()["session"]["state"] == "cancelled"


def test_language_hint_and_explicit_repeat(mobile):
    base, http, controller = mobile
    register(base, http)
    assert http.post(f"{base}/ocr/request", json={"language": "fr"}).status_code == 400
    http.post(f"{base}/ocr/request", json={"language": "ar"})
    jobs = http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "wait_s": 3}).json()["jobs"]
    assert jobs[0]["language_hint"] == "ar"
    claim = http.post(f"{base}/ocr/jobs/{jobs[0]['id']}/claim", json={"worker_id": "phone-1"}).json()
    http.post(f"{base}/ocr/jobs/{jobs[0]['id']}/result",
              json={"claim_token": claim["claim_token"], "status": "completed", "provider": "vision",
                    "lines": [{"text": "صيدلية"}]})
    assert controller.voice.read == [("صيدلية", "ar")]
    assert http.post(f"{base}/ocr/jobs/{jobs[0]['id']}/speak").json() == {"speaking": True}
    assert controller.voice.read == [("صيدلية", "ar")] * 2
    assert http.post(f"{base}/ocr/jobs/0123456789abcdef/speak").status_code == 409


def test_slow_local_reading_is_not_expired_by_the_phone_deadline():
    m, clock, finished = manager(timeout=25)
    job = m.create("app", "pi_easyocr", timeout=180)
    m.start_local(job["id"])
    clock.now += 60                                   # EasyOCR on the Pi: tens of seconds
    m.reap()
    assert finished == [] and m.get(job["id"])["state"] == J.PROCESSING
    assert m.complete_local(job["id"], ["EXIT"], 49000)
    assert finished[0]["state"] == J.COMPLETED and finished[0]["timings_ms"]["processing"] == 49000



# ── Connectivity diagnostics (audit_reports/OCR_CONNECTIVITY.md) ─────────────

@pytest.mark.parametrize("code, pair", [
    ("glasses_unreachable", phrases.READ_PHONE_LINK),
    ("wifi_lost", phrases.READ_PHONE_LINK),
    ("cloud_upload_failed", phrases.READ_UPLOAD_FAILED),
    ("no_internet", phrases.READ_NO_INTERNET),
    ("backend_timeout", phrases.READ_TIMEOUT),
])
def test_connectivity_failures_are_spoken_by_which_link_broke(mobile, code, pair):
    base, http, controller = mobile
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    phone_reads(base, http, {"status": "failed", "provider": "cloud_openai", "error_code": code})
    assert controller.voice.said[-1] == (pair[0], "medium")
    # A lost link is never described as unclear photographs any more.
    assert controller.voice.said[-1][0] != phrases.READ_UNCLEAR[0]


def test_connectivity_phrases_exist_in_both_languages():
    for pair in (phrases.READ_PHONE_LINK, phrases.READ_UPLOAD_FAILED):
        assert pair in phrases.READ_PHRASES
        assert pair[0] and any("\u0600" <= c <= "\u06ff" for c in pair[1])


def test_phone_stage_timings_are_kept_and_unknown_ones_ignored():
    parsed = J.parse_result(result(timings_ms={"claim": 40, "list": 30, "download": 900, "image_max": 850,
                                                "image_retries": 2, "cloud": 4100, "model": 3000, "probe": 1200,
                                                "secret": 5}))
    assert parsed["timings"] == {"claim": 40, "list": 30, "download": 900, "image_max": 850, "image_retries": 2,
                                 "cloud": 4100, "model": 3000, "probe": 1200}
    with pytest.raises(J.JobError):
        J.parse_result(result(timings_ms={"probe": "slow"}))


def test_photograph_sends_and_the_longest_phone_silence_are_measured():
    m, clock, finished = manager()
    job_id = ready_job(m)
    clock.now += 1.0
    m.phone_seen()
    claim = m.claim(job_id, "phone-1")
    m.image(job_id, claim["claim_token"])
    m.image_sent(job_id, 0, 0.25, len(JPEG), True)
    m.image_sent(job_id, 1, 2.5, len(JPEG), False)
    clock.now += 7.0                       # the phone says nothing for 7 s (Wi-Fi gone)
    m.phone_seen()
    clock.now += 0.5
    m.submit(job_id, claim["claim_token"], result())
    timings = finished[-1]["timings_ms"]
    assert timings["send_max"] == 2500 and timings["send_failures"] == 1
    assert timings["phone_gap_max"] == 7000
    assert m.status()["counters"]["image_send_failures"] == 1
    # Only times and sizes: never image bytes in what is kept.
    assert "sends" not in finished[-1]


def test_local_jobs_report_no_phone_silence():
    m, clock, finished = manager()
    job = m.create("button", "pi_easyocr", context={})
    m.attach_image(job["id"], JPEG, {"width": 640, "height": 480}, {"hints": []}, 12)
    clock.now += 30
    m.cancel(job["id"])
    assert "phone_gap_max" not in finished[-1]["timings_ms"]


def test_the_api_records_each_photograph_written_and_the_job_log_line_names_the_stages(mobile, capsys):
    base, http, controller = mobile
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    timings = {"claim": 12, "list": 8, "download": 300, "image_max": 280, "image_retries": 0, "cloud": 4000}
    phone_reads(base, http, {"status": "failed", "provider": "cloud_openai", "error_code": "cloud_upload_failed",
                             "timings_ms": timings})
    job = http.get(f"{base}/ocr/jobs").json()["recent"][-1]
    assert job["timings_ms"]["send_failures"] == 0 and "send_max" in job["timings_ms"]
    assert "phone_gap_max" in job["timings_ms"]
    assert job["timings_ms"]["cloud"] == 4000
    out = capsys.readouterr().out
    assert "(cloud_upload_failed)" in out and "claim=12" in out and "send_failures=0" in out


def test_a_retried_result_is_spoken_once_and_a_stale_retry_never_reopens_the_job():
    m, clock, finished = manager()
    job_id = ready_job(m)
    claim = m.claim(job_id, "phone-1")
    m.image(job_id, claim["claim_token"])
    body = result(timings_ms={"claim": 10, "download": 300, "cloud": 4000, "probe": 0})
    m.submit(job_id, claim["claim_token"], body)
    for _ in range(3):                         # the phone retried through a Wi-Fi gap
        view, duplicate = m.submit(job_id, claim["claim_token"], dict(body))
        assert duplicate and view["state"] == J.COMPLETED
    assert len(finished) == 1


def test_a_claim_that_lapses_during_result_retries_ends_the_job_once_and_drops_the_photographs():
    m, clock, finished = manager(max_attempts=1)
    job_id = ready_job(m)
    claim = m.claim(job_id, "phone-1")
    m.image(job_id, claim["claim_token"])
    m.image_sent(job_id, 0, 0.1, len(JPEG), True)
    clock.now += m.claim_seconds + 1           # the phone is cut off past its claim
    m.reap()
    assert len(finished) == 1 and finished[0]["state"] == J.FAILED
    assert finished[0]["error_code"] == "worker_timeout"
    assert m.active_job() is None              # not stuck: the next reading can start
    with pytest.raises(J.JobError) as e:       # the late result is refused, never spoken
        m.submit(job_id, claim["claim_token"], result())
    assert e.value.status == 409 and len(finished) == 1
    record = json.dumps(m.jobs(), default=str)
    assert "jpeg" not in record and "sends" not in record and claim["claim_token"] not in record


def test_cancelled_and_expired_jobs_keep_no_photograph_or_send_record():
    for end in ("cancel", "expire"):
        m, clock, finished = manager()
        job_id = ready_job(m)
        claim = m.claim(job_id, "phone-1")
        m.image(job_id, claim["claim_token"])
        m.image_sent(job_id, 0, 0.1, len(JPEG), False)
        if end == "cancel":
            m.cancel(job_id)
        else:
            clock.now += m.timeout + 1
            m.reap()
        assert len(finished) == 1
        with pytest.raises(J.JobError):
            m.image(job_id, claim["claim_token"])
        assert m._jobs == {}                   # the photographs went with the job
        assert all("jpeg" not in json.dumps(entry, default=str) for entry in m._history)


def test_the_job_log_line_has_no_text_or_token(mobile, capsys):
    base, http, controller = mobile
    register(base, http)
    http.post(f"{base}/ocr/request", json={})
    job_id, token, _, reply = phone_reads(base, http, result(text="Secret label 42",
                                                             timings_ms={"claim": 5, "download": 50}))
    assert reply.status_code == 200
    line = [l for l in capsys.readouterr().out.splitlines() if l.startswith("[OCR] Job")][-1]
    assert "Secret label" not in line and token not in line and TOKEN not in line
    assert "claim=5" in line
