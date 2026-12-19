"""Detector decisions with a scripted model: what gets said, when, and what never should be."""

import threading
import time
from dataclasses import replace

import numpy as np
import pytest

from basira.config import Config
from basira.speech import phrases
from basira.perception.alerts import TemporalConfirmer, rank_key
from basira.perception import detector as detector_module
from basira.perception.detector import DetectorThread
from basira.inference.detection import Detection, InferenceResult, scale_box
from basira.inference.model_manager import InferenceError
from basira.perception.distance import fit_calibration

W, H = 640, 480


class FakeCamera:
    connected = True
    last_error = None

    def __init__(self):
        self.frame = np.zeros((H, W, 3), np.uint8)
        self.frame_id = 0
        self.ts = time.monotonic()

    def get_latest(self, copy=True):
        self.frame_id += 1
        self.ts = time.monotonic()
        return self.frame, self.frame_id, self.ts


class FakeVoice:
    """Plays everything at once, unless a test sets `outcome`. With outcome=None the callback is
    kept in `waiting`, like a sentence that is still being synthesised or played."""

    def __init__(self):
        self.said = []
        self.outcome = "spoken"
        self.waiting = []
        self.starts = []            # on_start of the sentences in `waiting`

    def say(self, en, ar=None, priority="medium", on_done=None, valid=None, on_start=None, preempt=False):
        self.said.append((en, ar, priority))
        if on_done and self.outcome is None:
            self.waiting.append((en, on_done, valid))
            self.starts.append(on_start)
        elif on_done:
            on_done(self.outcome)

    def texts(self):
        return [s[0] for s in self.said]


class FakeModels:
    healthy = True
    consecutive_failures = 0
    info = None
    names = {0: "person", 2: "car", 39: "bottle", 56: "chair"}
    input_size = 320

    def __init__(self, detections=()):
        self.detections = list(detections)
        self.error = None

    def predict(self, image, conf=0.25, classes=None, max_det=100):
        if self.error:
            raise self.error
        # Tests give boxes in frame pixels; the real model answers in input pixels.
        kept = [replace(d, bbox_xyxy=scale_box(d.bbox_xyxy, (W, H), (self.input_size, self.input_size)))
                for d in self.detections if d.confidence >= conf]
        return InferenceResult(kept, image.shape[:2])


def det(label, x1=200, y1=100, x2=300, y2=300, conf=0.9):
    ids = {v: k for k, v in FakeModels.names.items()}
    return Detection(ids.get(label, 99), label, conf, (x1, y1, x2, y2))


@pytest.fixture
def detector(monkeypatch):
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    d = DetectorThread(FakeCamera(), FakeVoice())
    d._models = FakeModels()
    d._calibration = None
    d._running = True
    d._active_objects, d._spoken_objects = d._select_active_objects()
    return d


def process(d, *dets, frames=1):
    d._models.detections = list(dets)
    for _ in range(frames):
        d._process_frame(d.streamer.frame, 1, time.monotonic())


def test_confident_object_is_announced(detector):
    process(detector, det("car", 280, 100, 360, 200))
    assert detector.voice.texts() == ["Warning, car, ahead"]


def test_direction_uses_the_frame_thirds(detector):
    process(detector, det("car", 10, 100, 100, 200))
    process(detector, det("chair", 540, 100, 630, 200))
    assert detector.voice.texts() == ["Warning, car, on your left", "Chair, on your right"]


def test_repeat_announcement_waits_for_the_cooldown(detector):
    process(detector, det("car", 280, 100, 360, 200), frames=5)
    assert len(detector.voice.said) == 1


def test_weak_single_frame_detection_stays_silent(detector):
    process(detector, det("car", 280, 100, 360, 200, conf=0.5))
    assert detector.voice.said == [], "one weak frame may be a false positive"


def test_weak_detection_seen_twice_is_announced(detector):
    process(detector, det("car", 280, 100, 360, 200, conf=0.5), frames=2)
    assert detector.voice.texts() == ["Warning, car, ahead"]


def test_stale_frame_never_speaks(detector, monkeypatch):
    monkeypatch.setattr(Config, "MAX_FRAME_AGE", 0.5)
    detector._models.detections = [det("car")]
    detector._process_frame(detector.streamer.frame, 1, time.monotonic() - 5.0)
    assert detector.voice.said == []
    assert detector.get_boxes(), "still shown on the display"


def test_danger_zone_warns_once_and_replaces_the_normal_phrase(detector):
    process(detector, det("car", 40, 0, 600, 470), frames=3)
    assert detector.voice.texts() == ["Danger! Car is very close, stop immediately"]
    assert detector.voice.said[0][2] == "danger"


def dangers(d):
    return [s[0] for s in d.voice.said if s[2] == "danger"]


def test_second_hazard_gets_its_own_danger_warning(detector, monkeypatch):
    """BUG-004 regression: one global 8 s cooldown meant a second very close hazard right
    after the first never got "stop immediately"."""
    monkeypatch.setattr(Config, "DANGER_MIN_GAP", 0.0, raising=False)
    process(detector, det("car", 0, 0, 320, 470), det("person", 330, 0, 640, 470), frames=3)
    assert dangers(detector) == ["Danger! Car is very close, stop immediately",
                                 "Danger! Person is very close, stop immediately"]


def test_different_hazard_is_never_held_back(detector, monkeypatch):
    """A second, different hazard gets "stop immediately" in the same frame as the first. The
    voice queue plays danger alerts one after the other, so they never overlap; holding the
    second back only delayed its warning (it used to wait for a global 1 s gap)."""
    monkeypatch.setattr(Config, "DANGER_MIN_GAP", 1.0)
    process(detector, det("car", 0, 0, 320, 470), det("person", 330, 0, 640, 470))
    assert dangers(detector) == ["Danger! Car is very close, stop immediately",
                                 "Danger! Person is very close, stop immediately"]


def test_same_kind_of_hazard_waits_only_for_the_short_gap(detector, monkeypatch):
    """Two boxes of the same class in one moment are often one object seen twice: the gap
    keeps that from becoming two identical alarms, and the second still comes soon after."""
    monkeypatch.setattr(Config, "DANGER_MIN_GAP", 0.3)
    process(detector, det("car", 0, 0, 310, 470), det("car", 330, 0, 640, 470))
    assert len([t for t in dangers(detector) if t.startswith('Danger!')]) == 1
    time.sleep(0.35)
    process(detector, det("car", 0, 0, 310, 470), det("car", 330, 0, 640, 470))
    assert len([t for t in dangers(detector) if t.startswith('Danger!')]) == 2


def test_same_hazard_still_waits_for_its_cooldown(detector, monkeypatch):
    monkeypatch.setattr(Config, "DANGER_MIN_GAP", 0.0, raising=False)
    process(detector, det("car", 40, 0, 600, 470), frames=5)
    assert len(dangers(detector)) == 1


def test_close_furniture_is_a_danger(detector):
    """BUG-013 regression: only danger/high classes could trigger the danger zone, so a chair
    filling most of the view got "Chair, ahead" at best."""
    process(detector, det("chair", 40, 0, 600, 470), frames=3)
    assert dangers(detector) == ["Danger! Chair is very close, stop immediately"]


def test_furniture_needs_a_larger_share_of_the_view_than_vehicles(detector):
    # 35 % of the frame: a car at this size is a danger, a chair not yet (threshold 40 %).
    box = (100, 0, 100 + int(0.35 * W * H / 470), 470)
    process(detector, det("chair", *box), frames=3)
    assert dangers(detector) == []
    process(detector, det("car", *box), frames=3)
    assert dangers(detector) == ["Danger! Car is very close, stop immediately"]


def test_low_priority_objects_never_trigger_the_danger_zone(detector, monkeypatch):
    monkeypatch.setattr(detector, "_spoken_objects", detector._spoken_objects | {"bottle"})
    process(detector, det("bottle", 40, 0, 600, 470), frames=3)
    assert dangers(detector) == []


def test_danger_phrase_wording_matches_the_cache(detector):
    assert phrases.danger_phrase("car")[0] == "Danger! Car is very close, stop immediately"
    assert "Warning" not in phrases.danger_phrase("truck")[0]


def test_low_priority_objects_are_listed_but_not_auto_announced(detector):
    process(detector, det("bottle", 280, 200, 320, 300))
    assert detector.voice.said == []
    assert detector.get_boxes()[0]["label"] == "bottle"


def test_scene_summary_includes_everyday_objects(detector):
    process(detector, det("bottle", 280, 200, 320, 300), det("car", 10, 100, 100, 200, conf=0.5))
    detector.request_scene_summary()
    process(detector, det("bottle", 280, 200, 320, 300), det("car", 10, 100, 100, 200, conf=0.5))
    summary = [t for t in detector.voice.texts() if t.startswith("I can detect")][0]
    assert summary == "I can detect a car and a bottle."


def test_scene_summary_leaves_out_a_single_weak_frame(detector):
    """What the user is told is "in front of them" must have been seen more than once (or
    confidently): one stray weak box is not reported."""
    detector.request_scene_summary()
    process(detector, det("bottle", 280, 200, 320, 300), det("car", 10, 100, 100, 200, conf=0.5))
    summary = [t for t in detector.voice.texts() if t.startswith("I can detect")][0]
    assert summary == "I can detect a bottle."


def test_most_urgent_object_is_spoken_first(detector):
    process(detector, det("chair", 280, 100, 360, 300), det("car", 10, 100, 100, 200), det("person", 500, 50, 630, 400))
    assert detector.voice.texts()[0].startswith("Warning, car")


def test_central_object_outranks_side_object_of_same_class():
    assert rank_key("danger", 0.5, 0.1) < rank_key("danger", 0.05, 0.1)
    assert rank_key("danger", 0.05, 0.01) < rank_key("high", 0.5, 0.9)


def test_no_metres_without_calibration(detector):
    process(detector, det("person", 280, 50, 360, 400))
    assert detector.voice.texts() == ["Someone is ahead of you"]
    assert detector.get_boxes()[0]["dist"] is None


def test_metres_with_validated_calibration(detector):
    samples = [(2.0, 0.60, 1.7), (3.0, 0.40, 1.7), (4.0, 0.30, 1.7)]
    detector._calibration = fit_calibration(samples)
    assert detector._calibration.validated
    process(detector, det("person", 280, 96, 360, 384))       # 0.6 of the frame height
    assert detector.voice.texts() == ["Someone is 2 meters ahead of you"]


def test_truncated_box_gets_no_distance_even_when_calibrated(detector):
    detector._calibration = fit_calibration([(2.0, 0.60, 1.7), (3.0, 0.40, 1.7), (4.0, 0.30, 1.7)])
    process(detector, det("person", 280, 0, 360, 300))
    assert detector.get_boxes()[0]["dist"] is None


def test_depth_fusion_cannot_invent_metres(detector, monkeypatch):
    monkeypatch.setattr(Config, "DEPTH_ESTIMATION", True)
    from basira.perception.detector import DepthResult
    now = time.monotonic()
    detector._depth_result = DepthResult(np.ones((256, 256), np.float32), 1, now, (), now, now, 1.0)
    detector._last_depth_run = now
    process(detector, det("person", 280, 50, 360, 400))
    assert detector.get_boxes()[0]["dist"] is None


def test_identity_needs_a_confirmed_track_not_a_direction(detector, monkeypatch):
    """Regression: a name cached for "person_ahead" was given to whoever stood ahead next.
    Names now come only from a confirmed track (tests/test_face_identity.py)."""
    monkeypatch.setattr(Config, "FACE_RECOGNITION", True)
    monkeypatch.setattr(detector._faces, "wants_check", lambda *a: False)   # no recognition run
    process(detector, det("person", 280, 50, 360, 400))
    assert detector.voice.texts() == ["Someone is ahead of you"]


def test_unsupported_labels_are_reported(detector, capsys):
    detector._warn_unsupported_labels()
    out = capsys.readouterr().out
    assert "door" in out and "stairs" in out


def test_one_bad_frame_does_not_kill_the_loop(detector):
    """Regression: any exception here used to end the thread and every warning, silently."""
    calls = []

    def tick():
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("corrupt frame")
        detector._running = False

    detector._tick = tick
    detector._run()
    assert len(calls) == 2


def test_repeated_loop_failures_are_spoken(detector, monkeypatch):
    monkeypatch.setattr(Config, "MAX_INFERENCE_FAILURES", 3)
    count = []

    def tick():
        count.append(1)
        if len(count) >= 6:
            detector._running = False
        raise ValueError("broken")

    detector._tick = tick
    detector._run()
    assert detector.voice.texts().count(phrases.DETECTION_DOWN[0]) == 1


def test_inference_errors_reach_the_health_check(detector):
    calls = []
    detector._models.error = InferenceError("runtime crashed")
    detector._handle_unhealthy = lambda: calls.append(1)
    process(detector, det("car"))
    assert calls


class SilentCamera(FakeCamera):
    def get_latest(self, copy=True):
        return None, -1, 0.0


def test_lost_camera_is_announced_and_repeated(detector, monkeypatch):
    """Regression: a dead camera used to look exactly like an empty, safe path."""
    monkeypatch.setattr(Config, "CAMERA_STALL_SECONDS", 0.0)
    monkeypatch.setattr(Config, "CAMERA_WARNING_REPEAT", 0.05)
    detector.streamer = SilentCamera()
    detector._tick()
    detector._tick()
    assert detector.voice.texts().count(phrases.CAMERA_DOWN[0]) == 1
    time.sleep(0.06)
    detector._tick()
    assert detector.voice.texts().count(phrases.CAMERA_DOWN[0]) == 2
    assert detector.voice.said[0][2] == "danger"


def test_camera_recovery_is_announced(detector, monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_STALL_SECONDS", 0.0)
    detector._check_camera(0.0)
    monkeypatch.setattr(Config, "CAMERA_STALL_SECONDS", 3.0)
    detector._check_camera(time.monotonic())
    assert phrases.CAMERA_UP[0] in detector.voice.texts()


def test_finished_recording_is_not_a_camera_failure(detector, monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_STALL_SECONDS", 0.0)
    detector.streamer.finished = True
    detector._check_camera(0.0)
    assert detector.voice.said == []


def test_hung_detector_stops_feeding_the_watchdog(detector, monkeypatch):
    """A live thread stuck in a model call must look dead, or systemd would never restart it."""
    detector._thread = threading.current_thread()
    assert detector.alive
    monkeypatch.setattr(Config, "DETECTOR_HANG_SECONDS", 0.01)
    time.sleep(0.03)
    assert not detector.alive


def test_detector_thread_stops_cleanly(detector):
    detector._thread = threading.Thread(target=detector._run, daemon=True)
    detector._thread.start()
    time.sleep(0.05)
    detector.stop()
    assert not detector._thread.is_alive()
    assert not detector.still_running


def test_detector_reports_thread_stuck_after_stop(detector):
    # Stands in for a model load inside NCNN that outlasts stop()'s join; app.main() then
    # exits with os._exit instead of finalizing the interpreter under native code.
    release = threading.Event()
    detector._thread = threading.Thread(target=release.wait, daemon=True)
    detector._thread.start()
    detector.stop()
    assert detector.still_running
    release.set()
    detector._thread.join()
    assert not detector.still_running


def test_confirmer_needs_repeats():
    c = TemporalConfirmer(window=3, required=2, instant_confidence=0.7)
    assert c.update({"car": 0.5}) == set()
    assert c.update({"car": 0.5}) == {"car"}


def test_confirmer_forgets_old_frames():
    c = TemporalConfirmer(window=3, required=2, instant_confidence=0.7)
    c.update({"car": 0.5})
    c.update({})
    c.update({})
    assert c.update({"car": 0.5}) == set()


def test_confirmer_passes_confident_detections_at_once():
    assert TemporalConfirmer().update({"car": 0.9}) == {"car"}


def test_status_separates_skipped_frames_from_camera_problems(detector, monkeypatch):
    """Regression: 'dropped' mixed frames skipped on purpose with real capture loss."""
    from basira.camera.frames import FrameBuffer
    status = detector.status()
    assert status["capture_failures"] is None and status["camera_reconnects"] is None  # no counters
    assert status["camera_stalls"] == 0 and "frames_dropped" not in status

    monkeypatch.setattr(Config, "CAMERA_STALL_SECONDS", 0.0)
    detector._check_camera(0.0)
    detector._check_camera(0.0)                     # the same stall: still one episode
    monkeypatch.setattr(Config, "CAMERA_STALL_SECONDS", 3.0)
    detector._check_camera(time.monotonic())        # frames are back
    monkeypatch.setattr(Config, "CAMERA_STALL_SECONDS", 0.0)
    detector._check_camera(0.0)                     # a second stall

    camera = FrameBuffer()
    camera._record_capture_failure()
    camera._record_reconnect()
    detector.streamer = camera
    status = detector.status()
    assert status["camera_stalls"] == 2
    assert status["capture_failures"] == 1 and status["camera_reconnects"] == 1


# ── Gaps between processed frames (what the live preview shows as stale) ──

def test_a_slow_system_probe_never_holds_up_the_detector(detector, monkeypatch):
    """Regression: vcgencmd (up to 1 s on a busy Pi) ran on the detector thread every 2 s."""
    from basira.utils import performance_monitor as pm
    probes = []

    def slow():
        probes.append(threading.current_thread() is threading.main_thread())
        time.sleep(0.5)
        return 50.0
    monkeypatch.setattr(pm, "read_cpu_temperature", slow)
    started = time.monotonic()
    for _ in range(20):
        detector._monitor.thermal_state()
        detector.status(system_max_age=float("inf"))
    assert time.monotonic() - started < 0.3
    deadline = time.monotonic() + 3
    while detector._monitor.thermal_state() == "unknown" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert detector._monitor.thermal_state() == "ok" and probes == [False], "one probe, on another thread"


def test_setting_the_wall_clock_back_does_not_stop_detection(detector, monkeypatch):
    """Regression: the Pi has no battery clock; a correction backwards froze the detector."""
    detector._tick()
    real = time.time
    monkeypatch.setattr(detector_module.time, "time", lambda: real() - 3600)
    before = detector._monitor.frames_processed
    deadline = time.monotonic() + 3
    while detector._monitor.frames_processed < before + 3 and time.monotonic() < deadline:
        detector._tick()
        time.sleep(0.01)
    assert detector._monitor.frames_processed >= before + 3
    assert 0 <= detector.diagnostics()["frame"]["age_s"] < 1
    assert "processed_mono" not in detector.diagnostics()["frame"]


def test_long_gaps_are_recorded_with_their_cause(detector):
    from types import SimpleNamespace
    camera = SimpleNamespace(take_max_gap=lambda: camera.gap, still_captures=50, gap=0.03, connected=True)
    detector.streamer = camera

    def gap(camera_gap, inference_ms, stills=0):
        camera.gap = camera_gap
        camera.still_captures += stills
        detector._record_gap(30.0)
        now, *rest = detector._last_processed
        detector._last_processed = (now - 2.0, *rest)
        detector._record_gap(inference_ms)
        return detector.frame_gaps()["long_gaps"][-1]["cause"]
    assert gap(1.9, 30) == "camera"
    assert gap(0.03, 1900) == "inference"
    assert gap(0.03, 30) == "detector_thread"
    detector._record_gap(30.0)
    camera.still_captures += 1
    now, stills, failures = detector._last_processed
    detector._last_processed = (now - 2.0, stills, failures)
    detector._record_gap(30.0)
    assert detector.frame_gaps()["long_gaps"][-1]["cause"] == "text_capture"
    assert detector.frame_gaps()["max_gap_s_60s"] >= 2.0
