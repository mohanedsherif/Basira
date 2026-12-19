"""Live video after a text reading: whatever happens to the photographs, the cloud or the phone, the
camera goes back to the live configuration and detection carries on.

The camera is tests/fake_picamera2.py, which refuses any wait without a time limit and any call made
behind a job that is stuck in the queue. It proves the adapter's logic, not a real sensor."""

import importlib.util
import threading
import time
from pathlib import Path

import pytest
import requests

import fake_picamera2
from basira.api.preview import PreviewService
from basira.api.server import ApiServer
from basira.camera import sources
from basira.camera.frames import FrameBuffer, camera_state
from basira.config import Config
from basira.control.controller import Controller
from basira.control.headless import HeadlessLoop
from test_cloud_ocr import CLOUD, cloud_result
from test_detector_logic import FakeModels, FakeVoice, det
from test_face_identity import AHMED, FakeRecognizer, obs


class ReadingVoice(FakeVoice):
    muted = False

    def status(self):
        return {"running": True}

    def read_aloud(self, text, language="en"):
        self.said.append((text, language, "reading"))


def wait_for(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def picam(monkeypatch):
    fake = fake_picamera2.install(monkeypatch)
    monkeypatch.setattr(Config, "CAMERA_RETRY_DELAY", 0.01)
    monkeypatch.setattr(Config, "OCR_AUTOFOCUS", False)
    monkeypatch.setattr(Config, "CAMERA_STILL_WIDTH", 320)
    monkeypatch.setattr(Config, "CAMERA_STILL_HEIGHT", 240)
    # The fake delivers at once; a real sensor takes 33 ms per frame.
    original = fake.capture_array

    def paced(self, name="main", wait=None, signal_function=None):
        time.sleep(0.002)
        return original(self, name, wait, signal_function)
    monkeypatch.setattr(fake, "capture_array", paced)
    request = fake.capture_request

    def with_detail(self, wait=None, signal_function=None, flush=None):
        result = request(self, wait, signal_function, flush)
        result.frame[::4] = 255                         # a blank photograph would be refused
        return result
    monkeypatch.setattr(fake, "capture_request", with_detail)
    return fake


@pytest.fixture
def camera(picam):
    cam = sources.Picamera2Camera(width=64, height=48)
    cam.start()
    assert wait_for(lambda: cam.connected)
    yield cam
    picam.hang = frozenset()
    cam.stop()


def live_again(cam, timeout=5.0):
    """New frames arrive, in the live size."""
    before = cam.get_latest(copy=False)[1]
    assert wait_for(lambda: cam.get_latest(copy=False)[1] > before + 3, timeout), "live video did not resume"
    assert cam.get_latest(copy=False)[0].shape == (48, 64, 3)
    assert not cam.capturing_still and camera_state(cam)["state"] == "live"


# ── The camera adapter ────────────────────────────────

def test_live_video_resumes_after_every_successful_burst(camera):
    for _ in range(5):
        assert len(camera.capture_burst(3, 0.0, timeout=2)) == 3
        live_again(camera)
    assert camera.camera_reconnects == 0, "a normal reading never reopens the camera"
    assert wait_for(lambda: len(camera.still_recovery_ms) == 5)
    assert all(r >= p for r, p in zip(camera.still_recovery_ms, camera.still_interruptions_ms))


@pytest.mark.parametrize("hang", ["switch_mode:still", "capture_request"])
def test_a_photograph_that_never_comes_is_given_up_and_live_video_restored(camera, picam, hang):
    """Regression: switch_mode() without a time limit waited for ever while holding the device lock,
    and a capture that timed out stayed queued in front of the switch back."""
    picam.hang = frozenset([hang])
    with pytest.raises(TimeoutError):
        camera.capture_burst(3, 0.0, timeout=2)
    picam.hang = frozenset()
    live_again(camera)
    assert camera.camera_reconnects == 0 and picam.instances[-1].configured["kind"] == "video"
    assert len(camera.capture_burst(3, 0.0, timeout=2)) == 3, "the next reading works"


@pytest.mark.parametrize("capture", ["capture_still", "capture_high_resolution"])
def test_single_stills_are_bounded_and_restored_too(camera, picam, capture):
    picam.hang = frozenset(["switch_mode_and_capture"])
    with pytest.raises(TimeoutError):
        getattr(camera, capture)()
    picam.hang = frozenset()
    live_again(camera)


def test_a_camera_that_cannot_return_to_live_mode_is_reopened(camera, picam):
    picam.hang = frozenset(["switch_mode:video"])
    camera.capture_burst(3, 0.0, timeout=2)
    picam.hang = frozenset()
    assert wait_for(lambda: camera.camera_reconnects == 1)
    live_again(camera)
    assert len(picam.instances) == 2 and picam.instances[0].closed


def test_still_size_frames_never_reach_the_detector(camera, picam):
    device = picam.instances[-1]
    device.configured = camera._still_config            # the device was left in the still mode
    assert wait_for(lambda: len(picam.instances) == 2), "reopened"
    live_again(camera)


def test_a_cancelled_reading_stops_the_burst_at_once(camera):
    cancelled = threading.Event()
    threading.Timer(0.1, cancelled.set).start()
    started = time.monotonic()
    with pytest.raises(sources.CaptureCancelled):
        camera.capture_burst(3, 1.0, timeout=5, cancelled=cancelled.is_set)
    assert time.monotonic() - started < 0.6
    live_again(camera)


def test_a_reading_cancelled_before_the_first_photograph_never_pauses_live_video(camera, picam, monkeypatch):
    monkeypatch.setattr(Config, "OCR_AUTOFOCUS", True)
    with pytest.raises(sources.CaptureCancelled):
        camera.capture_burst(3, 0.0, timeout=5, cancelled=lambda: True)
    assert not camera.still_interruptions_ms
    assert picam.instances[-1].set_controls_calls[-1] == {"AfMode": 2}, "continuous autofocus again"


def test_a_sensor_that_stops_is_closed_and_reopened(camera, picam):
    """The timed-out capture must be flushed, or stop() waits behind it for ever."""
    picam.hang = frozenset(["capture_array"])
    assert wait_for(lambda: camera.camera_reconnects >= 1)
    assert camera.capture_failures >= camera.MAX_READ_FAILURES
    picam.hang = frozenset()
    live_again(camera)


# ── What the app is told about the camera ─────────────

def test_camera_state_reports_what_is_really_happening(monkeypatch):
    import numpy as np
    cam = FrameBuffer()
    assert camera_state(cam) == {"state": "starting", "connected": False, "frame_age_s": None}
    cam._publish(np.zeros((4, 4, 3), np.uint8))
    assert camera_state(cam)["state"] == "live"
    cam.capturing_still = True
    cam._frame_ts -= Config.CAMERA_STALL_SECONDS + 1
    assert camera_state(cam)["state"] == "capturing" and camera_state(cam)["connected"]
    cam.capturing_still = False
    state = camera_state(cam)                           # open device, no frames: not "connected"
    assert state["state"] == "stalled" and state["connected"] is False and state["frame_age_s"] > 3
    cam.connected = False
    assert camera_state(cam)["state"] == "lost"


def test_a_capture_that_hangs_is_not_reported_as_a_reading_for_ever():
    import numpy as np
    cam = FrameBuffer()
    cam._publish(np.zeros((4, 4, 3), np.uint8))
    cam.capturing_still = True
    cam._frame_ts -= 60
    assert camera_state(cam)["state"] == "stalled"


def test_a_reader_stuck_inside_the_camera_stack_withholds_the_watchdog_ping(monkeypatch):
    from basira.control import headless
    pings = []
    monkeypatch.setattr(headless, "notify_systemd", pings.append)
    cam = sources.SyntheticCamera(width=64, height=48, fps=100)
    cam._running, cam._reader_tick = True, time.monotonic()
    detector = type("D", (), {"alive": True})()
    check = lambda: not getattr(cam, "reader_stuck", False)         # as app.py passes it

    def run_once():
        pings.clear()
        HeadlessLoop(cam, detector, FakeVoice(), max_seconds=0.5, health_checks=[check]).run()
        return "WATCHDOG=1" in pings
    assert run_once()
    cam._reader_tick -= cam.READER_STUCK_S + 5
    assert not run_once(), "systemd restarts the service"


# ── The whole path: detector, faces, preview, API and a phone ──

class BusyRecognizer(FakeRecognizer):
    def identify(self, roi):
        self.calls += 1
        time.sleep(0.02)
        return obs(AHMED), None


@pytest.fixture
def glasses(camera, monkeypatch, tmp_path):
    from basira.perception.detector import DetectorThread
    for key, value in {"OCR_ENABLED": True, "OCR_PROVIDER": "mobile_cloud", "OCR_CAPTURE_COUNT": 3,
                       "OCR_CAPTURE_INTERVAL_MS": 20, "FACE_RECOGNITION": True, "INFERENCE_INTERVAL": 0.01,
                       "CONFIDENCE": 0.4, "PREVIEW_ENABLED": True, "OCR_MAX_REQUESTS_PER_MINUTE": 100}.items():
        monkeypatch.setattr(Config, key, value)
    voice = ReadingVoice()
    detector = DetectorThread(camera, voice)
    detector._models, detector._calibration = FakeModels([det("person", 200, 50, 300, 400)]), None
    detector._active_objects, detector._spoken_objects = detector._select_active_objects()
    detector._face_recognizer = BusyRecognizer()
    # The real loop without the model load that start() does first.
    detector._running = True
    loop = threading.Thread(target=lambda: _run(detector), daemon=True)
    loop.start()
    controller = Controller(camera, detector, voice, sos=None, ocr_reader=object())
    api = ApiServer(controller, host="localhost", port=0, token="t" * 24, preview=PreviewService(controller, enabled=True))
    api.start()
    http = requests.Session()
    http.headers["Authorization"] = "Bearer " + "t" * 24
    yield f"http://127.0.0.1:{api.port}", http, controller
    api.stop()
    controller.close()
    detector._running = False
    loop.join(2)


def _run(detector):
    while detector._running:
        detector._tick()
        time.sleep(0.001)


def poll(base, http):
    return http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "providers": CLOUD, "wait_s": 2}).json()["jobs"]


def start_reading(base, http):
    poll_body = {"worker_id": "phone-1", "providers": CLOUD, "wait_s": 0}
    http.post(f"{base}/ocr/worker/poll", json=poll_body)
    assert http.post(f"{base}/ocr/request", json={}).json()["accepted"] is True
    job = poll(base, http)[0]
    token = http.post(f"{base}/ocr/jobs/{job['id']}/claim", json={"worker_id": "phone-1"}).json()["claim_token"]
    return job, token


def download(base, http, job, token):
    for i in range(job["image_count"]):
        assert http.get(f"{base}/ocr/jobs/{job['id']}/images/{i}", headers={"X-Basira-Claim": token}).status_code == 200


def processed(controller):
    return controller.detector._monitor.frames_processed


def test_detection_preview_and_faces_run_while_the_cloud_is_waited_for(glasses):
    base, http, controller = glasses
    assert wait_for(lambda: processed(controller) > 5)
    job, token = start_reading(base, http)
    assert http.get(f"{base}/preview").json()["paused"] == "ocr"          # photographs not fetched yet
    download(base, http, job, token)
    # Railway/OpenAI takes its time from here on; nothing on the glasses waits for it.
    before, faces = processed(controller), controller.detector._face_recognizer.calls
    assert wait_for(lambda: processed(controller) > before + 10)
    assert wait_for(lambda: controller.detector._face_recognizer.calls > faces)
    reply = http.get(f"{base}/preview").json()
    assert reply["paused"] is None and reply["image"] and reply["age_s"] < 1
    assert "processed_mono" not in reply["frame"]
    assert http.get(f"{base}/status").json()["camera"]["state"] == "live"
    result = http.post(f"{base}/ocr/jobs/{job['id']}/result", json=dict(cloud_result(), claim_token=token))
    assert result.status_code == 200


def test_repeated_readings_with_every_kind_of_ending(glasses, camera):
    base, http, controller = glasses
    for ending in ("completed", "upload_failed", "no_internet", "cancelled", "completed", "cancelled_early"):
        assert wait_for(lambda: not controller._busy)
        if ending == "cancelled_early":
            http.post(f"{base}/ocr/request", json={})
            assert http.post(f"{base}/ocr/cancel").json()["cancelled"] is True
        else:
            job, token = start_reading(base, http)
            download(base, http, job, token)
            if ending == "cancelled":
                http.post(f"{base}/ocr/cancel")
            else:
                body = cloud_result() if ending == "completed" else {
                    "status": "failed", "provider": "cloud_openai", "lines": [],
                    "error_code": "no_internet" if ending == "no_internet" else "cloud_unavailable"}
                reply = http.post(f"{base}/ocr/jobs/{job['id']}/result", json=dict(body, claim_token=token))
                assert reply.status_code == 200
        before = processed(controller)
        assert wait_for(lambda: processed(controller) > before + 5), f"detection stopped after {ending}"
        assert wait_for(lambda: http.get(f"{base}/preview").json()["paused"] is None), f"preview stuck after {ending}"
        assert controller.ocr_jobs.active_job() is None
    assert camera.camera_reconnects == 0


def test_a_phone_that_vanishes_mid_reading_frees_the_glasses(glasses):
    base, http, controller = glasses
    controller.ocr_jobs.claim_seconds, controller.ocr_jobs.max_attempts = 0.3, 1
    start_reading(base, http)                           # claimed, then no sign of life
    before = processed(controller)
    assert wait_for(lambda: controller.ocr_jobs.active_job() is None, 4)
    assert processed(controller) > before + 5
    assert http.get(f"{base}/ocr/jobs").json()["recent"][0]["error_code"] == "worker_timeout"
    assert wait_for(lambda: http.get(f"{base}/preview").json()["paused"] is None)


def test_a_camera_fault_during_a_reading_is_told_and_survived(glasses, camera, picam):
    base, http, controller = glasses
    http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "providers": CLOUD, "wait_s": 0})
    picam.hang = frozenset(["capture_request"])
    http.post(f"{base}/ocr/request", json={})
    assert wait_for(lambda: controller.ocr_jobs.active_job() is None)
    picam.hang = frozenset()
    assert http.get(f"{base}/ocr/jobs").json()["recent"][0]["error_code"] == "camera_failed"
    live_again(camera)
    ocr = http.get(f"{base}/diagnostics").json()["ocr"]
    assert ocr["live_video_recovery_ms"]["count"] == 1 and ocr["still_capture_pauses_ms"]["count"] == 1


def test_an_idle_cloud_worker_changes_nothing_about_the_camera(glasses, picam):
    """Cloud reading switched on, nobody reads: the phone's long poll never touches the camera."""
    base, http, controller = glasses
    device = picam.instances[-1]
    before = processed(controller)
    assert poll(base, http) == []
    assert processed(controller) > before + 20
    assert not hasattr(device, "mode_switches") and len(picam.instances) == 1


def test_a_released_claim_pauses_the_preview_until_the_photographs_are_fetched_again():
    from basira.perception.ocr_jobs import OcrJobManager
    now = [0.0]
    jobs = OcrJobManager(claim_seconds=5, max_attempts=2, clock=lambda: now[0])
    job_id = jobs.create("app", "mobile_cloud", cloud_allowed=True)["id"]
    assert jobs.capturing(job_id)
    jobs.attach_images(job_id, [{"jpeg": b"\xff\xd8a"}, {"jpeg": b"\xff\xd8b"}])
    assert not jobs.capturing(job_id) and not jobs.active_job()["photos_fetched"]
    token = jobs.claim(job_id, "phone-1")["claim_token"]
    jobs.image(job_id, token, 0)
    jobs.image(job_id, token, 0)                        # a retry of the same photograph
    assert not jobs.active_job()["photos_fetched"]
    jobs.image(job_id, token, 1)
    assert jobs.active_job()["photos_fetched"]
    now[0] = 6.0
    jobs.reap()
    assert jobs.active_job()["state"] == "pending" and not jobs.active_job()["photos_fetched"]


def test_photographs_of_a_reading_and_live_frames_are_never_written_to_disk(glasses, tmp_path, monkeypatch):
    import cv2
    written = []
    monkeypatch.setattr(cv2, "imwrite", lambda path, *a: written.append(path) or True)
    base, http, controller = glasses
    job, token = start_reading(base, http)
    download(base, http, job, token)
    http.get(f"{base}/preview")
    http.post(f"{base}/ocr/jobs/{job['id']}/result", json=dict(cloud_result(), claim_token=token))
    assert written == [] and controller.ocr_jobs.finished(job["id"])["images"] == []


# ── scripts/benchmarks/benchmark_ocr_recovery.py ──────

def load_benchmark():
    path = Path(__file__).resolve().parents[1] / "scripts" / "benchmarks" / "benchmark_ocr_recovery.py"
    spec = importlib.util.spec_from_file_location("benchmark_ocr_recovery", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_recovery_benchmark_measures_every_phase(glasses):
    base, _, _ = glasses
    report = load_benchmark().run(base, "t" * 24, ["completed", "offline", "cancel"], 3, 0.5, 0.4, 20, "test", 0.2)
    assert [r["state"] for r in report["readings"]] == ["completed", "failed", "cancelled"]
    assert [r["error_code"] for r in report["readings"]] == [None, "no_internet", "cancelled"]
    assert all(r["photographs"] == 3 and r["recovery_ms"] >= r["pause_ms"] > 0 for r in report["readings"])
    for phase in ("before", "cloud", "after"):
        assert report["phases"][phase]["detection_fps"] > 5 and report["phases"][phase]["frame_age_s"]["max"] < 1
    assert report["sample_errors"] == []


def test_the_recovery_benchmark_refuses_while_a_real_phone_is_connected(glasses):
    """A real phone could take the job and send the photographs to the paid service."""
    base, http, controller = glasses
    http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "providers": CLOUD, "wait_s": 0})
    benchmark = load_benchmark()
    with pytest.raises(benchmark.BenchmarkError, match="close the app"):
        benchmark.run(base, "t" * 24, ["completed"], 1, 0.1, 0.1, 10, "test")
    assert controller.ocr_jobs.counters["created"] == 0
