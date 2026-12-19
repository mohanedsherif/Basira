"""Live camera preview (GET /preview, api/preview.py): authenticated, off when the glasses say so,
synchronized with the boxes of the same frame, rate limited, paused during OCR, and never touching
the camera itself."""

import base64
import os
import sys
import threading
import time

import cv2
import numpy as np
import pytest
import requests

from basira.api.preview import PreviewDisabled, PreviewService, lower_thread_priority
from basira.api.server import ApiServer
from basira.config import Config
from basira.control.controller import Controller
from basira.perception import detector as detector_module
from basira.perception.detector import DetectorThread
from test_api import TOKEN, StubDetector, StubOcr, StubVoice
from test_detector_logic import FakeCamera, FakeModels, FakeVoice, det


class CountingCamera:
    """Every camera call is counted: the preview must make none."""
    connected = True
    last_error = None

    def __init__(self):
        self.calls = []

    def _record(self, name):
        self.calls.append(name)
        return np.zeros((100, 100, 3), np.uint8)

    def get_frame(self):
        return self._record("get_frame")

    def get_latest(self, copy=True):
        return self._record("get_latest"), 1, 0.0

    def get_frame_with_id(self):
        return self._record("get_frame_with_id"), 1

    def capture_high_resolution(self):
        return self._record("capture_high_resolution")

    def capture_still(self, timeout=None):
        return self._record("capture_still"), {}

    def capture_burst(self, count, interval_s, timeout=None, cancelled=None):
        return [(self._record("capture_burst"), {})]


def frame_with_marker(frame_id, width=640, height=480):
    frame = np.zeros((height, width, 3), np.uint8)
    frame[:, : (frame_id * 40) % width + 10] = (0, 0, 255)     # a different picture per frame
    return frame


class PreviewDetector(StubDetector):
    def __init__(self):
        super().__init__()
        self.frame_id = 0
        self.source = None

    def advance(self, width=640, height=480):
        self.frame_id += 1
        objects = [{"label": "car", "confidence": 0.81, "bbox": [10 * self.frame_id, 20, 200, 220],
                    "track_id": 7, "confirmed": True, "direction": "ahead", "priority": "high",
                    "source": "coco", "status": "supported"}]
        self.source = (frame_with_marker(self.frame_id, width, height), self.frame_id, objects,
                       {"frame_id": self.frame_id, "width": width, "height": height,
                        "processed_at": time.time(), "inference_ms": 30.0})

    def preview_source(self):
        return self.source


class FakeJobs:
    def __init__(self):
        self.active = None

    def active_job(self):
        return self.active


class FakeController:
    def __init__(self):
        self.detector = PreviewDetector()
        self.ocr_jobs = FakeJobs()


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def decode(reply):
    data = base64.b64decode(reply["image"])
    assert data[:2] == b"\xff\xd8"
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    assert image is not None
    return image


# ── PreviewService ────────────────────────────────────

def test_no_frame_yet_is_said_plainly():
    service = PreviewService(FakeController(), enabled=True)
    reply = service.snapshot()
    assert reply["paused"] == "no_frame" and reply["image"] is None and reply["objects"] == []


def test_image_and_boxes_belong_to_the_same_frame():
    controller = FakeController()
    service = PreviewService(controller, enabled=True, max_fps=10, width=320, quality=60)
    controller.detector.advance()
    reply = service.snapshot()
    assert reply["frame_id"] == 1 and reply["frame"]["frame_id"] == 1
    assert reply["objects"][0]["bbox"] == [10, 20, 200, 220]
    assert (reply["width"], reply["height"]) == (640, 480)               # box coordinates
    assert (reply["image_width"], reply["image_height"]) == (320, 240)   # downscaled picture
    image = decode(reply)
    assert image.shape == (240, 320, 3)
    assert reply["bytes"] == len(base64.b64decode(reply["image"]))


def test_never_upscales_a_small_frame():
    controller = FakeController()
    controller.detector.advance(width=320, height=240)
    reply = PreviewService(controller, enabled=True, width=480).snapshot()
    assert (reply["image_width"], reply["image_height"]) == (320, 240)


def test_rate_limit_serves_the_cached_frame_with_its_own_boxes():
    controller, clock = FakeController(), Clock()
    service = PreviewService(controller, enabled=True, max_fps=5, clock=clock)
    controller.detector.advance()
    first = service.snapshot()
    controller.detector.advance()                 # detector moved on ...
    clock.now += 0.1                              # ... but only 0.1 s later: under 1/5 s
    second = service.snapshot()
    assert second["frame_id"] == 1 and second["objects"] == first["objects"]   # still in sync
    assert service.status()["encodes"] == 1
    clock.now += 0.11                             # 0.21 s since the encode: allowed again
    third = service.snapshot()
    assert third["frame_id"] == 2 and third["objects"][0]["bbox"][0] == 20
    assert service.status()["encodes"] == 2


def test_same_frame_is_encoded_once_for_many_requests():
    controller, clock = FakeController(), Clock()
    service = PreviewService(controller, enabled=True, max_fps=10, clock=clock)
    controller.detector.advance()
    for _ in range(5):
        clock.now += 1.0
        service.snapshot()
    assert service.status()["encodes"] == 1


def test_after_the_shown_frame_sends_no_image():
    controller = FakeController()
    service = PreviewService(controller, enabled=True)
    controller.detector.advance()
    shown = service.snapshot()
    again = service.snapshot(after=shown["frame_id"])
    assert again["unchanged"] is True and again["image"] is None and again["frame_id"] == shown["frame_id"]


def test_paused_while_text_is_being_read():
    controller = FakeController()
    service = PreviewService(controller, enabled=True)
    controller.detector.advance()
    controller.ocr_jobs.active = {"id": "a" * 16, "state": "capturing"}
    reply = service.snapshot()
    assert reply["paused"] == "ocr" and reply["image"] is None
    assert service.status()["encodes"] == 0 and service.status()["paused_for_ocr"] == 1
    controller.ocr_jobs.active = None
    assert service.snapshot()["image"]


def test_disabled_on_the_glasses_refuses():
    controller = FakeController()
    controller.detector.advance()
    with pytest.raises(PreviewDisabled):
        PreviewService(controller, enabled=False).snapshot()


def test_status_reports_viewing_and_cost():
    controller, clock = FakeController(), Clock()
    service = PreviewService(controller, enabled=True, clock=clock)
    assert service.status()["active"] is False
    controller.detector.advance()
    service.snapshot()
    status = service.status()
    assert status["active"] is True and status["last_bytes"] > 0 and status["encode_median_ms"] is not None
    clock.now += 10
    assert service.status()["active"] is False


def test_lower_thread_priority_is_best_effort_and_only_affects_the_calling_thread():
    # Run in a throwaway thread: never lower the priority of the pytest runner itself.
    main_id = threading.get_native_id()
    before = os.getpriority(os.PRIO_PROCESS, main_id) if sys.platform.startswith("linux") else None
    result, nice = [], []

    def worker():
        result.append(lower_thread_priority())
        if sys.platform.startswith("linux"):
            nice.append(os.getpriority(os.PRIO_PROCESS, threading.get_native_id()))

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    if not sys.platform.startswith("linux"):
        assert result == [False]
        return
    assert os.getpriority(os.PRIO_PROCESS, main_id) == before          # the runner is untouched
    if result[0]:
        assert nice[0] == 10                                            # only the worker thread


def test_preview_is_opt_in_on_the_glasses():
    if os.environ.get("BASIRA_PREVIEW_ENABLED") is None:
        assert Config.PREVIEW_ENABLED is False
    controller = FakeController()
    controller.detector.advance()
    with pytest.raises(PreviewDisabled):
        PreviewService(controller).snapshot()                      # the configured default


@pytest.mark.parametrize("name,value", [("PREVIEW_MAX_FPS", 0.5), ("PREVIEW_MAX_FPS", 11.0),
                                        ("PREVIEW_WIDTH", 100), ("PREVIEW_JPEG_QUALITY", 95),
                                        ("PREVIEW_STALE_S", 0.1), ("PREVIEW_STALE_S", 30.0)])
def test_config_bounds(monkeypatch, name, value):
    monkeypatch.setattr(Config, name, value)
    assert any(name[:12] in p.replace("BASIRA_", "") for p in Config.validate())


def test_defaults_are_valid():
    assert 5 <= Config.PREVIEW_MAX_FPS <= 10
    assert not [p for p in Config.validate() if "PREVIEW" in p]


# ── The real detector keeps the processed frame with its boxes ──

def test_detector_preview_source_is_the_processed_frame(monkeypatch):
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    d = DetectorThread(FakeCamera(), FakeVoice())
    d._models, d._calibration, d._running = FakeModels(), None, True
    d._active_objects, d._spoken_objects = d._select_active_objects()
    assert d.preview_source() is None
    d._models.detections = [det("car", 270, 150, 370, 260, conf=0.6)]
    frame = d.streamer.frame
    d._process_frame(frame, 41, detector_module.time.monotonic())
    shared, frame_id, objects, info = d.preview_source()
    assert shared is frame                        # a reference: no copy, no camera access
    assert frame_id == 41 and info["frame_id"] == 41
    assert objects == [DetectorThread.object_view(b) for b in d.get_boxes()]
    assert objects and objects[0]["label"] == "car" and objects[0]["confidence"] == 0.6


# ── Over HTTP ─────────────────────────────────────────

@pytest.fixture
def api():
    camera = CountingCamera()
    detector = PreviewDetector()
    controller = Controller(camera, detector, StubVoice(), None, ocr_reader=StubOcr())
    server = ApiServer(controller, host="127.0.0.1", port=0, token=TOKEN,
                       cors_origins={"http://localhost:8081"},
                       preview=PreviewService(controller, enabled=True))
    server.start()
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {TOKEN}"
    yield f"http://127.0.0.1:{server.port}", session, controller, camera
    server.stop()
    controller.close()


def test_http_preview_requires_the_token(api):
    base, _, controller, _ = api
    controller.detector.advance()
    assert requests.get(f"{base}/preview").status_code == 401
    assert requests.get(f"{base}/preview", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_http_preview_serves_a_jpeg_with_its_boxes_and_no_store(api):
    base, s, controller, camera = api
    camera.calls.clear()
    controller.detector.advance()
    r = s.get(f"{base}/preview")
    assert r.status_code == 200
    assert r.headers["Cache-Control"] == "no-store"
    body = r.json()
    assert body["frame_id"] == 1 and body["objects"][0]["track_id"] == 7
    decode(body)
    assert s.get(f"{base}/preview?after=1").json()["unchanged"] is True
    assert s.get(f"{base}/preview?after=1&session={body['session']}").json()["unchanged"] is True
    assert s.get(f"{base}/preview?after=1&session=0badc0de").json()["image"]     # another run of the glasses
    assert camera.calls == []                     # the preview never touched the camera


def test_http_preview_rejects_a_bad_after(api):
    base, s, controller, _ = api
    controller.detector.advance()
    r = s.get(f"{base}/preview?after=abc")
    assert r.status_code == 400
    assert s.get(f"{base}/preview?after=1&session=../../x").status_code == 400


def test_http_preview_disabled_is_403_with_a_code():
    controller = Controller(CountingCamera(), PreviewDetector(), StubVoice(), None, ocr_reader=StubOcr())
    server = ApiServer(controller, host="127.0.0.1", port=0, token=TOKEN,
                       preview=PreviewService(controller, enabled=False))
    server.start()
    try:
        r = requests.get(f"http://127.0.0.1:{server.port}/preview", headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 403 and r.json()["code"] == "preview_disabled"
    finally:
        server.stop()
        controller.close()


def test_http_preview_paused_during_a_real_ocr_job(api):
    base, s, controller, _ = api
    controller.detector.advance()
    controller.ocr_jobs.create("app", "mobile_cloud", "en")       # the burst is being captured
    assert controller.ocr_jobs.active_job() is not None
    reply = s.get(f"{base}/preview").json()
    assert reply["paused"] == "ocr" and reply["image"] is None


def test_http_preview_works_for_an_allowed_web_origin(api):
    base, s, controller, _ = api
    controller.detector.advance()
    r = s.get(f"{base}/preview", headers={"Origin": "http://localhost:8081"})
    assert r.status_code == 200 and r.headers["Access-Control-Allow-Origin"] == "http://localhost:8081"
    pre = requests.options(f"{base}/preview", headers={
        "Origin": "http://localhost:8081", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization,content-type"})
    assert pre.status_code == 204
    assert requests.get(f"{base}/preview", headers={"Origin": "http://evil.example",
                                                    "Authorization": f"Bearer {TOKEN}"}).status_code == 403


def test_diagnostics_reports_the_preview_state(api):
    base, s, controller, _ = api
    assert s.get(f"{base}/diagnostics").json()["preview"]["active"] is False
    controller.detector.advance()
    s.get(f"{base}/preview")
    preview = s.get(f"{base}/diagnostics").json()["preview"]
    assert preview["active"] is True and preview["enabled"] is True and preview["encodes"] == 1


# ── Stale frames and readings ─────────────────────────

def test_the_age_of_a_frame_does_not_depend_on_the_wall_clock():
    controller, clock = FakeController(), Clock()
    service = PreviewService(controller, enabled=True, clock=clock, wall=lambda: time.time() + 3600)
    controller.detector.advance()
    controller.detector.source[3]["processed_mono"] = 99.5
    reply = service.snapshot()
    assert reply["paused"] is None and reply["age_s"] == 0.5 and "processed_mono" not in reply["frame"]
    clock.now = 103.0
    reply = service.snapshot()
    assert reply["paused"] == "stale" and reply["image"] is None


def test_a_camera_that_stopped_delivering_is_named_as_the_reason():
    from basira.camera.frames import FrameBuffer
    controller, clock = FakeController(), Clock()
    service = PreviewService(controller, enabled=True, clock=clock)
    controller.camera = FrameBuffer()
    controller.camera._publish(np.zeros((4, 4, 3), np.uint8))
    controller.detector.advance()
    controller.detector.source[3]["processed_mono"] = 90.0
    assert service.snapshot()["paused"] == "stale"      # the camera is fine, the detector is late
    controller.camera._frame_ts -= 60                   # open, but no frames any more
    assert service.snapshot()["paused"] == "camera"


@pytest.mark.parametrize("job, paused", [
    ({"photos_fetched": False, "cloud_allowed": True}, "ocr"),
    ({"photos_fetched": True, "cloud_allowed": True}, None),
    ({"photos_fetched": True, "cloud_allowed": False}, "ocr"),      # read by this device
    ({}, "ocr"),                                                    # unknown: fail closed
])
def test_the_preview_waits_for_the_photographs_not_for_the_cloud(job, paused):
    controller = FakeController()
    service = PreviewService(controller, enabled=True)
    controller.detector.advance()
    controller.ocr_jobs.active = job
    assert service.snapshot()["paused"] == paused
