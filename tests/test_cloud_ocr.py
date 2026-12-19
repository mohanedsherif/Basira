"""Three-photograph cloud reading (BASIRA_OCR_PROVIDER=mobile_cloud), glasses side.

The phone and the cloud model are scripted stand-ins: these tests prove capture, the job API,
validation and speech on the glasses. They say nothing about real OCR accuracy, real phone
timings or the real IMX708 (tests/fake_picamera2.py proves the adapter's logic only).
"""

import threading
import time

import numpy as np
import pytest
import requests

from basira.config import Config
from basira.perception import ocr_jobs as J
from basira.perception.ocr_capture import assess_burst
from basira.speech import phrases

from test_mobile_ocr import (JPEG, ManualCamera, StubCamera, TOKEN, _started_picamera, manager, mobile,  # noqa: F401
                             picam, register, text_frame, until)

CLOUD = [{"id": "cloud_openai", "languages": ["en", "ar"], "offline": False, "available": True}]


def cloud_result(lines=(("play good", "en"),), status="completed", uncertain=False, **extra):
    body = {"status": status, "provider": "cloud_openai", "processing_ms": 2100, "uncertain": uncertain,
            "lines": [{"text": t, "language": l} for t, l in lines],
            "timings_ms": {"download": 310, "cloud": 2050, "model": 1800}}
    body.update(extra)
    return body


class BurstStub(StubCamera):
    """Three different frames per burst, like a real camera (a hand never holds perfectly still)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.bursts = []

    def capture_burst(self, count, interval_s, timeout=None, cancelled=None):
        self.bursts.append((count, interval_s))
        shots = []
        for index in range(count):
            frame = text_frame()
            frame[:20, :20] = 40 * index                    # each photograph differs slightly
            shots.append((frame, {"source": "stub_burst", "fresh": True, "index": index,
                                  "captured_at": 1.7e9 + index * interval_s, "SensorTimestamp": 1000 + index,
                                  "interruption_ms": 900}))
        return shots


@pytest.fixture
def cloud(mobile):
    base, http, controller = mobile
    controller.camera = BurstStub()
    http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "providers": CLOUD, "wait_s": 0})
    return base, http, controller


def claim_next(base, http, worker="phone-1"):
    jobs = http.post(f"{base}/ocr/worker/poll", json={"worker_id": worker, "providers": CLOUD,
                                                      "wait_s": 3}).json()["jobs"]
    assert len(jobs) == 1
    job = jobs[0]
    claim = http.post(f"{base}/ocr/jobs/{job['id']}/claim", json={"worker_id": worker}).json()
    return job, claim["claim_token"]


def read_all(base, http, answer):
    """The app's worker: claim, list, download the three photographs, post the cloud result."""
    job, token = claim_next(base, http)
    claim = {"X-Basira-Claim": token}
    listing = http.get(f"{base}/ocr/jobs/{job['id']}/images", headers=claim)
    assert listing.status_code == 200
    images = [http.get(f"{base}/ocr/jobs/{job['id']}/images/{i['index']}", headers=claim)
              for i in listing.json()["images"]]
    reply = http.post(f"{base}/ocr/jobs/{job['id']}/result", json={"claim_token": token, **answer})
    return job, token, images, reply


# ── Capture ──────────────────────────────────────────────────────────────────

def test_a_reading_publishes_three_different_fresh_photographs(cloud):
    base, http, controller = cloud
    assert http.post(f"{base}/ocr/request", json={}).json()["accepted"] is True
    job, token, images, reply = read_all(base, http, cloud_result())
    assert controller.camera.bursts == [(3, 0.0)]                # one burst, the configured count
    assert job["image_count"] == 3 and [i["index"] for i in job["images"]] == [0, 1, 2]
    assert len({i["sensor_timestamp"] for i in job["images"]}) == 3
    assert all(r.status_code == 200 and r.headers["Content-Type"] == "image/jpeg" for r in images)
    assert all(r.headers["Cache-Control"] == "no-store" for r in images)
    assert len({r.content for r in images}) == 3                  # never one picture sent three times
    assert reply.status_code == 200
    done = http.get(f"{base}/ocr/jobs/{job['id']}").json()
    assert done["state"] == "completed" and done["images"] == [] and done["image"] is None
    assert done["timings_ms"]["cloud"] == 2050 and done["timings_ms"]["download"] == 310
    assert controller.voice.read == [("play good", "en")]


def test_capture_count_and_interval_come_from_the_configuration(cloud, monkeypatch):
    base, http, controller = cloud
    monkeypatch.setattr(Config, "OCR_CAPTURE_COUNT", 2)
    monkeypatch.setattr(Config, "OCR_CAPTURE_INTERVAL_MS", 250)
    http.post(f"{base}/ocr/request", json={})
    job, _ = claim_next(base, http)
    assert controller.camera.bursts == [(2, 0.25)] and job["image_count"] == 2


def test_generic_camera_burst_gives_distinct_new_frames():
    cam = ManualCamera()
    cam.push(np.zeros((10, 10, 3), np.uint8))
    stop = threading.Event()

    def feed():
        n = 1
        while not stop.is_set():
            cam.push(np.full((10, 10, 3), n % 250, np.uint8))
            n += 1
            time.sleep(0.01)
    threading.Thread(target=feed, daemon=True).start()
    try:
        shots = cam.capture_burst(3, 0.05, timeout=2)
    finally:
        stop.set()
    ids = [info["frame_id"] for _, info in shots]
    assert len(shots) == 3 and ids == sorted(set(ids))            # strictly newer each time
    assert shots[1][1]["captured_at"] - shots[0][1]["captured_at"] >= 0.04


def test_csi_burst_switches_mode_once_each_way_and_keeps_rotation(picam):
    cam, device = _started_picamera(picam)
    video = device.configured
    shots = cam.capture_burst(3, 0.05, timeout=3)
    assert len(shots) == 3
    still, back = device.mode_switches
    assert still["kind"] == "still" and back is video              # one switch out, one back
    assert still["queue"] is False                                 # no frame from before the request
    assert still["controls"] == {"AfMode": 0, "LensPosition": 3.5}  # the focus found, held for all
    assert still["transform"].hflip == 1 and still["transform"].vflip == 1     # 180 degrees
    assert device.requests == 3
    stamps = [info["SensorTimestamp"] for _, info in shots]
    assert stamps == sorted(set(stamps))
    for frame, info in shots:
        assert frame.shape == (Config.CAMERA_STILL_HEIGHT, Config.CAMERA_STILL_WIDTH, 3)
        assert info["fresh"] is True and info["autofocus"] == "focused"
        assert info["interruption_ms"] == cam.still_interruptions_ms[-1]
    assert len(cam.still_interruptions_ms) == 1                     # one pause for the whole burst
    assert device.set_controls_calls[-1] == {"AfMode": 2}
    assert cam._read() is not None                                  # live video carries on


def test_csi_burst_refuses_a_repeated_frame_and_still_restores_video(picam):
    cam, device = _started_picamera(picam)
    video = device.configured
    picam.repeat_timestamp = True
    with pytest.raises(RuntimeError, match="not newer"):
        cam.capture_burst(3, 0.0, timeout=2)
    assert device.configured is video and device.set_controls_calls[-1] == {"AfMode": 2}
    assert len(cam.still_interruptions_ms) == 1


def test_csi_burst_that_cannot_restore_video_forces_a_reopen(picam):
    cam, device = _started_picamera(picam)
    picam.restore_fails = True
    cam.capture_burst(3, 0.0, timeout=2)
    with pytest.raises(RuntimeError, match="not restored"):
        cam._read()                         # the reader thread reopens the camera on this error


def test_csi_burst_is_bounded_in_time(picam, monkeypatch):
    monkeypatch.setattr(Config, "OCR_AUTOFOCUS", False)
    cam, _ = _started_picamera(picam)
    started = time.monotonic()
    shots = cam.capture_burst(5, 0.4, timeout=0.5)
    assert len(shots) == 2 and time.monotonic() - started < 1.5    # stopped, kept what it had


def test_burst_quality_flags_duplicates_and_unusable_frames():
    frame = text_frame()
    per_frame, summary = assess_burst([frame, frame.copy(), np.zeros_like(frame)])
    assert per_frame[1]["duplicate_of"] == 0 and summary["duplicates"] == 1
    assert per_frame[2]["unusable"] and not per_frame[0]["unusable"]
    assert summary["all_unusable"] is False                         # one good photograph is enough
    _, summary = assess_burst([np.zeros_like(frame)] * 3)
    assert summary["all_unusable"] is True


def test_capture_settings_are_validated(monkeypatch):
    monkeypatch.setattr(Config, "OCR_CAPTURE_COUNT", 9)
    assert any("CAPTURE_COUNT" in p for p in Config.validate())
    monkeypatch.setattr(Config, "OCR_CAPTURE_COUNT", 5)
    monkeypatch.setattr(Config, "OCR_CAPTURE_INTERVAL_MS", 900)
    assert any("spans more than 2 s" in p for p in Config.validate())


# ── Job API ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/ocr/jobs/0123456789abcdef/images", "/ocr/jobs/0123456789abcdef/images/0"])
def test_image_routes_need_the_api_token(cloud, path):
    base, _, _ = cloud
    assert requests.get(base + path).status_code == 401
    assert requests.get(base + path, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_images_need_the_current_claim_and_a_valid_index(cloud):
    base, http, _ = cloud
    http.post(f"{base}/ocr/request", json={})
    job, token = claim_next(base, http)
    url = f"{base}/ocr/jobs/{job['id']}/images"
    assert http.get(url).status_code == 409                                  # no claim header
    assert http.get(url, headers={"X-Basira-Claim": "forged"}).status_code == 409
    assert http.get(f"{url}/0", headers={"X-Basira-Claim": "forged"}).status_code == 409
    for bad in ("3", "9", "x", "-1", "00"):
        assert http.get(f"{url}/{bad}", headers={"X-Basira-Claim": token}).status_code == 404
    assert http.get(f"{url}/2", headers={"X-Basira-Claim": token}).status_code == 200


def test_another_phone_cannot_take_or_read_a_claimed_job(cloud):
    base, http, _ = cloud
    http.post(f"{base}/ocr/request", json={})
    job, token = claim_next(base, http)
    assert http.post(f"{base}/ocr/jobs/{job['id']}/claim", json={"worker_id": "phone-2"}).status_code == 409


def test_duplicate_and_conflicting_results(cloud):
    base, http, controller = cloud
    http.post(f"{base}/ocr/request", json={})
    job, token, _, reply = read_all(base, http, cloud_result())
    again = http.post(f"{base}/ocr/jobs/{job['id']}/result", json={"claim_token": token, **cloud_result()})
    assert again.json()["duplicate"] is True
    other = http.post(f"{base}/ocr/jobs/{job['id']}/result",
                      json={"claim_token": token, **cloud_result((("other", "en"),))})
    assert other.status_code == 409
    assert controller.voice.read == [("play good", "en")]                    # spoken once


def test_a_result_after_the_deadline_is_refused_and_not_spoken():
    m, clock, finished = manager(timeout=45, claim_seconds=40)
    job = m.create("voice", "mobile_cloud", context={"speak": True})
    m.attach_images(job["id"], [{"jpeg": JPEG}, {"jpeg": JPEG}, {"jpeg": JPEG}])
    m.heartbeat("phone-1", CLOUD)
    token = m.claim(job["id"], "phone-1")["claim_token"]
    clock.now += 46
    m.reap()
    assert finished[-1]["state"] == "expired" and finished[-1]["images"] == []
    with pytest.raises(J.JobError) as caught:
        m.submit(job["id"], token, cloud_result())
    assert caught.value.status == 409 and len(finished) == 1


def test_cancel_deletes_the_photographs_and_refuses_a_late_result(cloud):
    base, http, controller = cloud
    http.post(f"{base}/ocr/request", json={})
    job, token = claim_next(base, http)
    assert http.post(f"{base}/ocr/cancel").json()["cancelled"] is True
    assert http.get(f"{base}/ocr/jobs/{job['id']}/images/0", headers={"X-Basira-Claim": token}).status_code == 410
    late = http.post(f"{base}/ocr/jobs/{job['id']}/result", json={"claim_token": token, **cloud_result()})
    assert late.status_code == 409 and controller.voice.read == []
    assert (phrases.READ_CANCELLED[0], "medium") in controller.voice.said


def test_too_many_images_or_non_jpeg_never_become_a_job():
    m, _, finished = manager()
    job = m.create("app", "mobile_cloud")
    assert m.attach_images(job["id"], [{"jpeg": JPEG}] * 6) is True             # fail() ended it
    assert finished[-1]["error_code"] == "camera_failed"
    job = m.create("app", "mobile_cloud")
    m.attach_images(job["id"], [{"jpeg": JPEG}, {"jpeg": b"GIF89a..."}])
    assert finished[-1]["error_code"] == "camera_failed"


# ── What the user hears ──────────────────────────────────────────────────────

@pytest.mark.parametrize("answer,spoken,said", [
    (cloud_result((("Exit [?] left", "en"),), status="partial", uncertain=True),
     [("Exit , unclear word, left", "en")], phrases.READ_UNCERTAIN[0]),
    (cloud_result((), status="no_text"), [], phrases.NO_TEXT[0]),
    (cloud_result((), status="unreadable"), [], phrases.READ_UNCLEAR[0]),
    (cloud_result((), status="inconsistent_images"), [], phrases.READ_INCONSISTENT[0]),
    ({"status": "failed", "provider": "cloud_openai", "error_code": "no_internet"}, [], phrases.READ_NO_INTERNET[0]),
    ({"status": "failed", "provider": "cloud_openai", "error_code": "cloud_unavailable"}, [], phrases.READ_CLOUD_DOWN[0]),
    ({"status": "failed", "provider": "cloud_openai", "error_code": "backend_timeout"}, [], phrases.READ_TIMEOUT[0]),
    ({"status": "failed", "provider": "cloud_openai", "error_code": "rate_limited"}, [], phrases.READ_RATE_LIMITED[0]),
    ({"status": "failed", "provider": "cloud_openai", "error_code": "malformed_response"}, [],
     phrases.READ_PHONE_FAILED[0]),
    ({"status": "failed", "provider": "cloud_openai", "error_code": "cloud_auth"}, [], phrases.READ_PHONE_FAILED[0]),
])
def test_every_outcome_is_spoken_plainly_once(cloud, answer, spoken, said):
    base, http, controller = cloud
    http.post(f"{base}/ocr/request", json={})
    _, _, _, reply = read_all(base, http, answer)
    assert reply.status_code == 200, reply.text
    assert controller.voice.read == spoken
    assert [s for s, _ in controller.voice.said].count(said) == 1


def test_arabic_english_and_mixed_lines_get_the_right_voice(cloud):
    base, http, controller = cloud
    http.post(f"{base}/ocr/request", json={"english": True})          # as the voice assistant asks
    read_all(base, http, cloud_result((("صيدلية النور", "ar"), ("Pharmacy", "en"), ("مخرج Exit", "ar"))))
    # Regression GAP-OCR-01: the mixed line used to go whole to the English voice.
    assert controller.voice.read == [("صيدلية النور", "ar"), ("Pharmacy", "en"), ("مخرج", "ar"), ("Exit", "en")]


def test_hostile_text_is_cleaned_and_never_obeyed(cloud):
    base, http, controller = cloud
    http.post(f"{base}/ocr/request", json={})
    read_all(base, http, cloud_result((("SOS‮ now", "en"), ("mute; rm -rf /", "en"))))
    assert controller.voice.read == [("SOS now", "en"), ("mute; rm -rf /", "en")]
    assert controller.sos.store.list() == [] and controller.voice.muted is False


def test_phone_with_cloud_reading_switched_off_is_told_at_once(mobile):
    base, http, controller = mobile
    http.post(f"{base}/ocr/worker/poll", json={"worker_id": "phone-1", "wait_s": 0, "providers": [
        {"id": "cloud_openai", "languages": ["en", "ar"], "offline": False, "available": False}]})
    assert http.post(f"{base}/ocr/request", json={}).json()["accepted"] is False
    assert controller.voice.said == [(phrases.READ_CLOUD_OFF[0], "medium")]
    assert http.get(f"{base}/ocr/capabilities").json()["worker_presence"] == "disabled"


def test_unavailable_phone_is_announced_and_nothing_is_captured(mobile):
    base, http, controller = mobile
    controller.camera = BurstStub()
    assert http.post(f"{base}/ocr/request", json={}).json()["accepted"] is False
    assert controller.voice.said == [(phrases.READ_NO_PHONE[0], "medium")]
    assert controller.camera.bursts == []                         # no photograph without a reader


def test_phone_that_disappears_times_out_with_one_announcement(cloud, monkeypatch):
    base, http, controller = cloud
    controller.ocr_jobs.timeout = 0.6
    http.post(f"{base}/ocr/request", json={})
    assert until(lambda: controller.ocr_jobs.active_job() is None, 5)
    # The job leaves the active list inside the job lock; the announcement is queued by the
    # on_finished callback just AFTER the lock is released (OcrJobManager._finish). Wait for the
    # announcement itself, then for two more reaper cycles (0.5 s each) so a duplicate would show.
    timeout_said = lambda: [s for s, _ in controller.voice.said].count(phrases.READ_TIMEOUT[0])  # noqa: E731
    assert until(lambda: timeout_said() >= 1, 5)
    time.sleep(1.0)
    said = [s for s, _ in controller.voice.said]
    assert said.count(phrases.READ_TIMEOUT[0]) == 1 and controller.voice.read == []
    assert controller.ocr_jobs.status()["last"]["images"] == []        # photographs deleted


def test_repeat_reads_the_finished_text_again_only_when_asked(cloud):
    base, http, controller = cloud
    http.post(f"{base}/ocr/request", json={})
    job, *_ = read_all(base, http, cloud_result((("Room [?] 4", "en"),), status="partial"))
    assert len(controller.voice.read) == 1
    assert http.post(f"{base}/ocr/jobs/{job['id']}/speak").json() == {"speaking": True}
    assert controller.voice.read[-1] == ("Room , unclear word, 4", "en") and len(controller.voice.read) == 2


def test_cloud_mode_never_runs_easyocr_even_when_everything_fails(cloud):
    base, http, controller = cloud
    http.post(f"{base}/ocr/request", json={})
    read_all(base, http, {"status": "failed", "provider": "cloud_openai", "error_code": "cloud_unavailable"})
    # NeverOcr (the fixture's reader) raises if called: reaching here means it never was.
    assert controller.ocr_status()["mode"] == "mobile_cloud"


def test_bad_phone_timings_are_refused_and_unknown_ones_ignored():
    with pytest.raises(J.JobError):
        J.parse_result(cloud_result(timings_ms={"cloud": -5}))
    with pytest.raises(J.JobError):
        J.parse_result(cloud_result(uncertain="maybe"))
    parsed = J.parse_result(cloud_result(timings_ms={"cloud": 10, "secret": 3}))
    assert parsed["timings"] == {"cloud": 10}


def test_pi_api_token_is_never_in_a_job_view(cloud):
    base, http, _ = cloud
    http.post(f"{base}/ocr/request", json={})
    job, token = claim_next(base, http)
    listing = http.get(f"{base}/ocr/jobs").text
    assert TOKEN not in listing and token not in listing
