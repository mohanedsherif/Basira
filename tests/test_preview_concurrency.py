"""Live preview under concurrency (api/preview.py) and the frame ownership contract it relies on
(camera/frames.py). Deterministic where it matters: barriers, events and controlled clocks decide
the interleavings; the few real-time tests only check bounds that hold with wide margins."""

import base64
import threading
import time

import cv2
import numpy as np
import pytest
import requests

from basira.api.preview import PreviewService
from basira.api.server import ApiServer
from basira.camera.frames import FrameBuffer, owns_memory
from basira.config import Config
from basira.control.controller import Controller
from basira.perception.detector import DetectorThread
from test_api import TOKEN, StubCamera, StubOcr, StubVoice
from test_detector_logic import H, W, FakeModels, FakeVoice, det
from test_preview import Clock, FakeController, PreviewDetector, decode


class GatedEncoder:
    """Wraps PreviewService._encode: each encode waits for `release`, and concurrent encodes are
    counted, so a test decides exactly when an encode ends."""

    def __init__(self, service, gated=True):
        self.inner = service._encode
        self.started = threading.Event()
        self.release = threading.Event()
        if not gated:
            self.release.set()
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.lock = threading.Lock()
        service._encode = self

    def __call__(self, *args):
        with self.lock:
            self.active += 1
            self.calls += 1
            self.max_active = max(self.max_active, self.active)
        self.started.set()
        assert self.release.wait(10), "test never released the encode"
        try:
            return self.inner(*args)
        finally:
            with self.lock:
                self.active -= 1


def run_threads(n, target):
    """n threads released together by a barrier; returns their results in order."""
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        barrier.wait()
        results[i] = target()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    return threads, results


def join(threads):
    for t in threads:
        t.join(10)
        assert not t.is_alive()


# ── One encode at a time, one global rate limit ──────────────

def test_simultaneous_requests_cause_one_encode_and_all_get_the_same_frame():
    controller = FakeController()
    service = PreviewService(controller, enabled=True, max_fps=10, encode_wait_s=5)
    encoder = GatedEncoder(service)
    controller.detector.advance()
    threads, results = run_threads(4, service.snapshot)
    assert encoder.started.wait(5)
    time.sleep(0.1)                              # let the other three reach the wait
    encoder.release.set()
    join(threads)
    assert encoder.calls == 1 and encoder.max_active == 1
    assert {r["frame_id"] for r in results} == {1}
    assert all(r["image"] for r in results)


def test_first_encode_admission_is_bounded():
    """While the very first encode runs (no cache yet), at most MAX_WAITERS requests wait; the
    rest are answered "busy" at once instead of piling up threads."""
    controller = FakeController()
    service = PreviewService(controller, enabled=True, encode_wait_s=5, max_waiters=2)
    encoder = GatedEncoder(service)
    controller.detector.advance()
    first = threading.Thread(target=service.snapshot)
    first.start()
    assert encoder.started.wait(5)
    waiters, waited = run_threads(2, service.snapshot)
    deadline = time.monotonic() + 5
    while service._waiters < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert service._waiters == 2
    started = time.monotonic()
    extra = [service.snapshot() for _ in range(3)]
    assert time.monotonic() - started < 1.0, "extra requests must not wait"
    assert [r["paused"] for r in extra] == ["busy"] * 3
    encoder.release.set()
    first.join(5)
    join(waiters)
    assert all(r["image"] for r in waited)
    assert encoder.calls == 1


def test_waiting_is_bounded_in_time_when_the_first_encode_is_slow():
    controller = FakeController()
    service = PreviewService(controller, enabled=True, encode_wait_s=0.2)
    encoder = GatedEncoder(service)
    controller.detector.advance()
    first = threading.Thread(target=service.snapshot)
    first.start()
    assert encoder.started.wait(5)
    started = time.monotonic()
    reply = service.snapshot()
    assert reply["paused"] == "busy" and 0.15 < time.monotonic() - started < 2.0
    encoder.release.set()
    first.join(5)


def test_global_rate_limit_holds_under_simultaneous_clients():
    """Eight clients ask together at every step; the detector has a new frame every 62.5 ms. With
    max_fps 8 there is at most one encode per 125 ms of the (controlled) clock. (Steps that are
    exact in binary, so float rounding cannot move an encode across a step.)"""
    controller, clock = FakeController(), Clock()
    service = PreviewService(controller, enabled=True, max_fps=8, clock=clock, encode_wait_s=5,
                             max_waiters=8)
    encoder = GatedEncoder(service, gated=False)
    for step in range(16):                        # 1 s of clock time
        controller.detector.advance()
        threads, results = run_threads(8, service.snapshot)
        join(threads)
        assert all(r["image"] for r in results)
        clock.now += 0.0625
    assert service.status()["encodes"] == 8
    assert encoder.max_active == 1


def test_the_rate_limit_also_holds_right_after_the_cached_picture_was_dropped():
    controller, clock = FakeController(), Clock()
    service = PreviewService(controller, enabled=True, max_fps=5, clock=clock)
    controller.detector.advance()
    assert service.snapshot()["image"]
    controller.ocr_jobs.active = {"id": "x", "state": "pending"}
    assert service.snapshot()["paused"] == "ocr"          # drops the cache
    controller.ocr_jobs.active = None
    controller.detector.advance()
    clock.now += 0.05
    assert service.snapshot()["paused"] == "busy"         # 50 ms after the last encode: not yet
    clock.now += 0.2
    assert service.snapshot()["frame_id"] == 2
    assert service.status()["encodes"] == 2


def test_an_older_frame_never_replaces_a_newer_cached_one():
    controller, clock = FakeController(), Clock()
    service = PreviewService(controller, enabled=True, max_fps=10, clock=clock)
    controller.detector.advance()
    controller.detector.advance()
    newer = controller.detector.source
    assert service.snapshot()["frame_id"] == 2
    controller.detector.frame_id = 0
    controller.detector.advance()                         # a delayed source hands frame 1
    clock.now += 1.0
    reply = service.snapshot()
    assert reply["frame_id"] == 2 and service.status()["encodes"] == 1
    assert newer[1] == 2


# ── OCR has priority ───────────────────────────────────────

def test_ocr_starting_during_an_encode_discards_it():
    controller, clock = FakeController(), Clock()
    service = PreviewService(controller, enabled=True, clock=clock)
    encoder = GatedEncoder(service)
    controller.detector.advance()
    box = {}
    t = threading.Thread(target=lambda: box.update(reply=service.snapshot()))
    t.start()
    assert encoder.started.wait(5)
    controller.ocr_jobs.active = {"id": "j", "state": "capturing"}     # OCR begins mid-encode
    encoder.release.set()
    t.join(5)
    assert box["reply"]["paused"] == "ocr" and box["reply"]["image"] is None
    status = service.status()
    assert status["discarded_encodes"] == 1 and status["cached_frame_id"] is None
    controller.ocr_jobs.active = None                                  # reading finished
    controller.detector.advance()
    clock.now += 0.2
    after = service.snapshot()
    assert after["paused"] is None and after["frame_id"] == 2


def test_ocr_that_begins_after_the_encode_but_before_the_reply_still_pauses(monkeypatch):
    controller = FakeController()
    service = PreviewService(controller, enabled=True)
    controller.detector.advance()
    real = service._fresh_encoding

    def encode_then_ocr(source):
        out = real(source)
        controller.ocr_jobs.active = {"id": "j", "state": "capturing"}
        return out

    monkeypatch.setattr(service, "_fresh_encoding", encode_then_ocr)
    reply = service.snapshot()
    assert reply["paused"] == "ocr" and reply["image"] is None
    assert service.status()["cached_frame_id"] is None, "the pre-OCR picture is dropped"


def test_ocr_state_that_cannot_be_read_fails_closed():
    controller = FakeController()
    controller.detector.advance()

    class BrokenJobs:
        def active_job(self):
            raise RuntimeError("database locked")

    controller.ocr_jobs = BrokenJobs()
    service = PreviewService(controller, enabled=True)
    reply = service.snapshot()
    assert reply["paused"] == "ocr_unknown" and reply["image"] is None
    assert service.status()["encodes"] == 0


@pytest.fixture
def real_jobs():
    controller = Controller(StubCamera(), PreviewDetector(), StubVoice(), None, ocr_reader=StubOcr())
    yield controller
    controller.close()


@pytest.mark.parametrize("ending", ["cancel", "capture_failure"])
def test_preview_resumes_after_ocr_is_cancelled_or_its_capture_fails(real_jobs, ending):
    controller, clock = real_jobs, Clock()
    service = PreviewService(controller, enabled=True, clock=clock)
    controller.detector.advance()
    assert service.snapshot()["image"]
    job = controller.ocr_jobs.create("app", "mobile_cloud", "en")
    assert service.snapshot()["paused"] == "ocr"
    job_id = job["id"]
    if ending == "cancel":
        controller.ocr_jobs.cancel(job_id)
    else:
        controller.ocr_jobs.fail(job_id, "capture_failed", "camera timeout")
    assert controller.ocr_jobs.active_job() is None
    controller.detector.advance()
    clock.now += 0.2
    reply = service.snapshot()
    assert reply["paused"] is None and reply["frame_id"] == 2 and reply["image"]


# ── Stale frames, camera loss, detector failure, recovery ──

def test_a_stale_frame_is_never_served_and_the_cache_is_dropped():
    controller, clock = FakeController(), Clock()
    wall = [1000.0]
    service = PreviewService(controller, enabled=True, stale_s=2.0, wall=lambda: wall[0], clock=clock)
    controller.detector.advance()
    frame, fid, objects, info = controller.detector.source
    controller.detector.source = (frame, fid, objects, dict(info, processed_at=999.5))
    assert service.snapshot()["image"]
    wall[0] = 1003.0                                   # detector stopped: 3.5 s without a frame
    reply = service.snapshot()
    assert reply["paused"] == "stale" and reply["image"] is None
    assert service.status()["cached_frame_id"] is None
    controller.camera = type("Cam", (), {"connected": False})()
    assert service.snapshot()["paused"] == "camera"
    controller.camera.connected = True                 # camera recovered, detector runs again
    controller.detector.advance()
    frame, fid, objects, info = controller.detector.source
    controller.detector.source = (frame, fid, objects, dict(info, processed_at=1002.9))
    clock.now += 0.2
    reply = service.snapshot()
    assert reply["paused"] is None and reply["frame_id"] == 2


def test_a_frame_without_processing_time_is_not_called_live():
    controller = FakeController()
    controller.detector.advance()
    frame, fid, objects, info = controller.detector.source
    controller.detector.source = (frame, fid, objects, {k: v for k, v in info.items() if k != "processed_at"})
    assert PreviewService(controller, enabled=True).snapshot()["paused"] == "stale"


# ── Frame ownership (camera/frames.py) ─────────────────────

def test_published_frames_are_read_only_and_reads_with_copy_are_writable():
    buffer = FrameBuffer()
    frame = np.zeros((4, 4, 3), np.uint8)
    buffer._publish(frame)
    shared, _, _ = buffer.get_latest(copy=False)
    assert shared is frame and buffer.ownership_copies == 0       # owned: zero copy
    with pytest.raises(ValueError):
        shared[0, 0, 0] = 255                                      # nobody can draw on it
    copy, _, _ = buffer.get_latest()
    copy[0, 0, 0] = 255                                            # copies are the caller's
    assert buffer.get_frame()[0, 0, 0] == 0


def test_a_frame_on_foreign_memory_is_copied_once_so_its_owner_cannot_change_it():
    """A view onto memory numpy does not own (a mapped camera buffer, here a bytearray) is copied
    at publication: when the owner reuses the memory, the published pixels stay as they were."""
    memory = bytearray(4 * 4 * 3)
    frame = np.frombuffer(memory, np.uint8).reshape(4, 4, 3)
    assert not owns_memory(frame)
    buffer = FrameBuffer()
    buffer._publish(frame)
    memory[:] = b"\xff" * len(memory)                              # the camera reuses its buffer
    published, _, _ = buffer.get_latest(copy=False)
    assert buffer.ownership_copies == 1 and int(published.max()) == 0


def test_owns_memory_follows_views():
    base = np.zeros((10, 10, 3), np.uint8)
    assert owns_memory(base) and owns_memory(base[2:5, :, ::-1])
    assert not owns_memory(np.frombuffer(b"\x00" * 30, np.uint8))


def test_the_real_adapters_hand_over_owned_frames(tmp_path):
    from basira.camera.sources import ImageFolderCamera, SyntheticCamera
    synthetic = SyntheticCamera(width=64, height=48, fps=1000)
    assert owns_memory(synthetic._read())
    cv2.imwrite(str(tmp_path / "a.png"), np.full((8, 8, 3), 9, np.uint8))
    folder = ImageFolderCamera(tmp_path, fps=1000)
    folder._open()
    assert owns_memory(folder._read())
    ok, jpg = cv2.imencode(".jpg", np.zeros((8, 8, 3), np.uint8))
    assert owns_memory(cv2.imdecode(np.frombuffer(jpg.tobytes(), np.uint8), cv2.IMREAD_COLOR))


class PixelModels(FakeModels):
    """A detector model whose single box depends on the frame's pixels: x1 = the frame's grey
    level. So a box from one frame drawn over another frame is detectable."""

    def predict(self, image, conf=0.25, classes=None, max_det=100):
        level = int(image[0, 0, 0])
        self.detections = [det("car", level, 100, level + 100, 300, conf=0.9)]
        return super().predict(image, conf, classes, max_det)


def level_for(frame_id):
    return 20 + (frame_id * 37) % 200


def test_concurrent_publication_detection_and_encoding_keep_pixels_and_boxes_together(monkeypatch):
    """A camera thread publishes frames as fast as it can, the real DetectorThread processes them,
    and four threads encode previews at the same time. Every served picture must show exactly the
    frame its frame_id names, with the boxes computed on that frame."""
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    camera = FrameBuffer()
    detector = DetectorThread(camera, FakeVoice())
    detector._models, detector._calibration, detector._running = PixelModels(), None, True
    detector._active_objects, detector._spoken_objects = detector._select_active_objects()
    controller = FakeController()
    controller.detector = detector
    service = PreviewService(controller, enabled=True, max_fps=1000, width=160, quality=90)
    stop = threading.Event()
    errors = []

    def camera_thread():
        n = 0
        while not stop.is_set():
            n += 1
            camera._publish(np.full((H, W, 3), level_for(n), np.uint8))       # frame_id == n

    def detector_thread():
        last = -1
        while not stop.is_set():
            frame, frame_id, ts = camera.get_latest(copy=False)
            if frame is None or frame_id == last:
                continue
            last = frame_id
            detector._process_frame(frame, frame_id, ts)

    def preview_thread():
        while not stop.is_set():
            reply = service.snapshot()
            if not reply.get("image"):
                continue
            image = decode(reply)
            level = level_for(reply["frame_id"])
            if abs(int(image.mean()) - level) > 2:
                errors.append(f"picture of frame {reply['frame_id']} has level {image.mean():.1f}, not {level}")
            if not reply["objects"] or abs(reply["objects"][0]["bbox"][0] - level) > 2:
                errors.append(f"boxes of another frame over frame {reply['frame_id']}")
            if reply["frame"]["frame_id"] != reply["frame_id"]:
                errors.append("frame info of another frame")

    threads = [threading.Thread(target=f) for f in (camera_thread, detector_thread)]
    threads += [threading.Thread(target=preview_thread) for _ in range(4)]
    for t in threads:
        t.start()
    time.sleep(1.5)
    stop.set()
    for t in threads:
        t.join(10)
    assert not errors, errors[:5]
    assert service.status()["encodes"] > 5
    assert camera.ownership_copies == 0


# ── Several authenticated phones over HTTP at 10 FPS ────────

def test_several_authenticated_clients_at_10_fps():
    detector = PreviewDetector()
    controller = Controller(StubCamera(), detector, StubVoice(), None, ocr_reader=StubOcr())
    service = PreviewService(controller, enabled=True, max_fps=10)
    server = ApiServer(controller, host="127.0.0.1", port=0, token=TOKEN, preview=service)
    server.start()
    stop = threading.Event()
    lock = threading.Lock()

    def advance():
        while not stop.is_set():
            with lock:
                detector.advance()
            time.sleep(1 / 15)                      # a detector at 15 FPS

    results, errors = [], []

    def phone():
        session = requests.Session()               # one session (connection pool) per phone
        session.headers["Authorization"] = f"Bearer {TOKEN}"
        after = sess = None
        for _ in range(20):
            started = time.monotonic()
            params = {} if after is None else {"after": after, "session": sess}
            r = session.get(f"http://127.0.0.1:{server.port}/preview", params=params, timeout=5)
            if r.status_code != 200:
                errors.append(r.status_code)
                continue
            body = r.json()
            results.append(body)
            if body["image"]:
                after, sess = body["frame_id"], body["session"]
                if body["objects"][0]["bbox"][0] != 10 * body["frame_id"]:
                    errors.append("boxes of another frame")
            time.sleep(max(0.0, 0.1 - (time.monotonic() - started)))

    ticker = threading.Thread(target=advance)
    ticker.start()
    started = time.monotonic()
    phones = [threading.Thread(target=phone) for _ in range(4)]
    for t in phones:
        t.start()
    for t in phones:
        t.join(30)
    elapsed = time.monotonic() - started
    stop.set()
    ticker.join(5)
    server.stop()
    controller.close()
    assert not errors, errors[:5]
    assert len(results) == 80
    encodes = service.status()["encodes"]
    assert 1 <= encodes <= 10 * elapsed + 2, (encodes, elapsed)     # one limit for all phones
    assert all(r["paused"] in (None, "busy") for r in results)
