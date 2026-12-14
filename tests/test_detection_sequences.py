"""Frame sequences through the real detector decisions, with a controlled clock.

Each test scripts what the model reports frame by frame (as a recording would) at the Pi's live
detector rate, then checks what the user would hear. No camera footage from the glasses exists
in the repository yet; these sequences pin down the behaviour such footage must later confirm.
"""

import pytest

from basira.config import Config
from basira.perception import detector as detector_module
from basira.perception import tracking
from basira.perception.detector import DetectorThread
from basira.perception.tracking import ObjectTracker, third
from basira.speech import phrases
from test_detector_logic import FakeCamera, FakeModels, FakeVoice, H, W, det

FRAME = 0.132          # seconds between detector frames on the Pi (INFERENCE_INTERVAL default)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def perf_counter(self):
        return self.now


@pytest.fixture
def run(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(detector_module, "time", clock)
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    d = DetectorThread(FakeCamera(), FakeVoice())
    d._models, d._calibration, d._running = FakeModels(), None, True
    d._active_objects, d._spoken_objects = d._select_active_objects()

    def play(frames):
        """frames: list of lists of Detection, one list per detector frame."""
        for i, dets in enumerate(frames):
            d._models.detections = list(dets)
            d._process_frame(d.streamer.frame, i + 1, clock.now)
            clock.now += FRAME
        return d.voice.texts()
    play.detector, play.clock = d, clock
    return play


def box_at(cx, cy, w, h):
    return int(cx - w / 2), int(cy - h / 2), int(cx + w / 2), int(cy + h / 2)


def growing(label, frames, start_area, end_area, cx=W / 2, conf=0.8):
    """A box at a fixed centre whose area grows geometrically from start to end share."""
    out = []
    for i in range(frames):
        area = start_area * (end_area / start_area) ** (i / max(frames - 1, 1))
        side_w = (area * W * H * W / H) ** 0.5
        side_h = side_w * H / W
        out.append([det(label, *box_at(cx, H / 2, side_w, side_h), conf=conf)])
    return out


# ── Stability ─────────────────────────────────────────

def test_class_flicker_is_one_object_announced_once(run):
    box = (270, 150, 370, 260)
    said = run([[det(l, *box, conf=0.6)] for l in ("car", "truck", "car", "truck", "car", "truck", "car")])
    assert said == ["Warning, car, ahead"]


def test_object_on_a_third_boundary_is_announced_once(run):
    # Centre wanders around x = W/3 (213 px), as a box jitters on a slow head turn.
    xs = [205, 222, 208, 225, 204, 220, 210]
    said = run([[det("chair", x - 40, 200, x + 40, 300)] for x in xs])
    assert len(said) == 1


def test_object_moving_into_the_path_is_announced_again(run):
    xs = [60, 60, 60, 100, 140, 180, 220, 260, 300, 320, 320]       # walks across, one track
    said = run([[det("car", x - 40, 150, x + 40, 230)] for x in xs])
    assert said == ["Warning, car, on your left", "Warning, car, ahead"]
    assert len({b["track_id"] for b in run.detector.get_boxes()}) == 1


def test_object_moving_out_of_the_path_is_not_news(run):
    # Event alerts: a side change is news only once it has held DIRECTION_DWELL_SECONDS (here
    # about 0.4 s on the right). A settled move IS announced: tests/test_alert_policy.py A05/A06.
    xs = [320, 320, 320, 360, 400, 440, 480, 520, 560, 560]
    said = run([[det("car", x - 40, 150, x + 40, 230)] for x in xs])
    assert said == ["Warning, car, ahead"]


def test_more_dangerous_label_is_not_outvoted(run):
    """A box first read as a chair that the model then sees confidently as a person is a
    person at once, whatever the earlier chair votes say."""
    box = (260, 100, 380, 400)
    said = run([[det("chair", *box, conf=0.6)]] * 3 + [[det("person", *box, conf=0.85)]])
    assert "Someone is ahead of you" in said


def test_new_hazard_is_not_hidden_by_a_recent_announcement(run):
    said = run([[det("chair", 270, 250, 370, 400)]] * 2
               + [[det("chair", 270, 250, 370, 400), det("car", 280, 100, 360, 200)]])
    assert said == ["Chair, ahead", "Warning, car, ahead"]


def test_one_object_reported_as_two_classes_is_announced_once(run):
    box = (270, 150, 370, 260)
    said = run([[det("car", *box, conf=0.8), det("truck", 272, 152, 372, 262, conf=0.6)]] * 3)
    assert said == ["Warning, car, ahead"]
    assert [b["label"] for b in run.detector.get_boxes()] == ["car"]


def test_duplicate_merge_keeps_the_more_dangerous_label(run):
    box = (260, 100, 380, 400)
    said = run([[det("chair", *box, conf=0.9), det("person", 262, 102, 382, 402, conf=0.75)]])
    assert said == ["Someone is ahead of you"]


def test_overlapping_different_objects_are_both_kept(run):
    """A person on a bicycle: boxes overlap, but not like one object (IoU < 0.7)."""
    run([[det("person", 280, 60, 360, 300, conf=0.9), det("bicycle", 250, 180, 390, 330, conf=0.9)]])
    assert sorted(b["label"] for b in run.detector.get_boxes()) == ["bicycle", "person"]


def test_two_objects_of_one_class_stay_two_tracks(run):
    run([[det("person", 20, 100, 120, 400, conf=0.8), det("person", 520, 100, 620, 400, conf=0.8)]] * 3)
    ids = {b["track_id"] for b in run.detector.get_boxes()}
    assert len(ids) == 2


# ── Misses are never hidden ──────────────────────────

def test_a_missed_frame_is_not_filled_in(run):
    run([[det("car", 280, 100, 360, 200)]] * 2 + [[]])
    assert run.detector.get_boxes() == [], "the display and summary show only what was detected now"


def test_summary_never_reports_an_object_that_is_gone(run):
    run([[det("car", 280, 100, 360, 200)]] * 3)
    run.detector.request_scene_summary(english_only=True)
    run([[]])
    assert run.detector.last_summary["text"] == phrases.NOTHING_AHEAD[0]


# A summary request must get an honest answer, at once, when the glasses cannot see. A dead
# camera or detector is never "nothing ahead", and an unanswered request is never answered late
# (after a recovery) with a scene the user did not ask about.

UNAVAILABLE = phrases.SCENE_UNAVAILABLE[0]


def summaries(d):
    return [t for t in d.voice.texts() if t == UNAVAILABLE or t.startswith(("I don't detect", "I see"))]


def test_summary_while_the_camera_is_lost_answers_at_once(run):
    d = run.detector
    d._camera_down = True                       # as _check_camera sets it after a stall
    before = d.summary_count
    d.request_scene_summary()
    assert d.voice.said[-1] == (UNAVAILABLE, phrases.SCENE_UNAVAILABLE[1], "high")
    assert d.summary_count == before + 1
    assert d.last_summary["ok"] is False and d.last_summary["reason"] == "camera lost"
    assert not d._scene_requested               # nothing left pending


def test_summary_while_detection_is_down_answers_at_once(run):
    d = run.detector
    d._models.healthy = False
    d.request_scene_summary(english_only=True)
    assert d.voice.said[-1] == (UNAVAILABLE, None, "high")     # voice assistant: English only
    assert d.last_summary["reason"] == "obstacle detection not working"


def test_unavailable_summary_is_not_answered_late_after_recovery(run):
    d = run.detector
    d._camera_down = True
    d.request_scene_summary()
    d._camera_down = False                      # frames are back, with a car in view
    run([[det("car", 280, 100, 360, 200)]] * 3)
    assert summaries(d) == [UNAVAILABLE]        # no second, late summary of the new scene
    assert d.summary_count == 1


def test_pending_summary_without_a_fresh_frame_times_out(run, monkeypatch):
    """Frames keep arriving but are too old to trust (slow inference): the request is answered
    'cannot see' after SCENE_SUMMARY_TIMEOUT, never 'nothing ahead' and never late."""
    d, clock = run.detector, run.clock
    frame_id = [100]

    def stale_frame(copy=True):
        frame_id[0] += 1
        return d.streamer.frame, frame_id[0], clock.now - 1.5     # > MAX_FRAME_AGE, < stall
    monkeypatch.setattr(d.streamer, "get_latest", stale_frame)
    d.request_scene_summary()
    assert d._scene_requested
    for _ in range(secs_to_frames(Config.SCENE_SUMMARY_TIMEOUT + 0.5)):
        d._tick()
        clock.now += FRAME
    assert summaries(d) == [UNAVAILABLE]
    assert d.last_summary["reason"].startswith("no fresh frame")
    assert not d._scene_requested


def test_summary_on_a_fresh_frame_is_still_answered_normally(run):
    run([[det("car", 280, 100, 360, 200)]] * 3)
    run.detector.request_scene_summary()
    run([[det("car", 280, 100, 360, 200)]])
    assert run.detector.last_summary["ok"] is True
    assert UNAVAILABLE not in run.detector.voice.texts()


def secs_to_frames(seconds):
    return int(round(seconds / FRAME))


def test_weak_object_needs_two_sightings_as_before(run):
    assert run([[det("car", 280, 100, 360, 200, conf=0.5)]]) == []
    assert run([[det("car", 280, 100, 360, 200, conf=0.5)]]) == ["Warning, car, ahead"]


# ── Approach (time to contact from box growth) ───────

def test_fast_approaching_car_is_warned_before_it_fills_the_view(run):
    # 3% -> 25% of the frame in 8 frames (about 1 s): a car closing in fast, still below the
    # 30% "very close" share.
    said = run(growing("car", 8, 0.03, 0.25))
    assert "Caution! Car approaching ahead" in said
    first = said.index("Caution! Car approaching ahead")
    assert not any(t.startswith("Danger!") for t in said[:first])
    assert run.detector.recent_alerts[-1]["priority"] == "danger"


def test_approach_warning_is_soon_enough(run):
    frames = growing("car", 12, 0.03, 0.29)
    heard_at = None
    for i in range(len(frames)):
        if "Caution! Car approaching ahead" in run(frames[i:i + 1]):
            heard_at = i
            break
    assert heard_at is not None and heard_at * FRAME <= 0.8, heard_at


def test_approach_is_said_once_per_object(run):
    said = run(growing("car", 10, 0.03, 0.28))
    assert said.count("Caution! Car approaching ahead") == 1


def test_still_object_with_jittery_box_is_not_approaching(run):
    jitter = [1.0, 1.08, 0.95, 1.1, 0.93, 1.06, 0.97, 1.09, 0.94, 1.05]
    frames = []
    for j in jitter:
        w, h = 120 * j ** 0.5, 160 * j ** 0.5
        frames.append([det("person", *box_at(W / 2, H / 2, w, h), conf=0.8)])
    said = run(frames)
    assert not any("approaching" in t for t in said)


def test_slow_growth_is_not_an_alarm(run):
    said = run(growing("person", 10, 0.05, 0.07))        # 40% over 1.3 s: time to contact >> 2.5 s
    assert not any("approaching" in t for t in said)


def test_approaching_object_beside_the_path_gets_no_approach_warning(run):
    said = run(growing("car", 8, 0.02, 0.06, cx=40))
    assert not any("approaching" in t for t in said)
    assert "Warning, car, on your left" in said


def test_furniture_gets_no_approach_warning(run):
    said = run(growing("chair", 8, 0.03, 0.25))
    assert not any("approaching" in t for t in said)


def test_box_cut_off_by_the_frame_edge_does_not_fake_approach(run):
    frames = [[det("person", 260, 0, 380, int(300 + 20 * i), conf=0.8)] for i in range(8)]
    said = run(frames)
    assert not any("approaching" in t for t in said)


def test_very_close_still_gives_the_danger_alert(run):
    said = run([[det("car", 40, 0, 600, 470)]] * 2)
    assert said[0] == "Danger! Car is very close, stop immediately"


def test_approach_can_be_turned_off(run, monkeypatch):
    monkeypatch.setattr(Config, "APPROACH_WARNINGS", False)
    said = run(growing("car", 8, 0.03, 0.25))
    assert not any("approaching" in t for t in said)


def test_approach_phrases_are_prewarmed():
    pairs = phrases.all_fixed_phrases({"car", "person", "chair"})
    english = {en for en, _ in pairs}
    assert "Caution! Car approaching ahead" in english
    assert "Caution! Person approaching on your left" in english
    assert not any(t.startswith("Caution! Chair") for t in english)


# ── Tracker units ────────────────────────────────────

def test_third_has_hysteresis():
    assert third(0.30) == 0 and third(0.50) == 1 and third(0.70) == 2
    assert third(0.35, previous=0) == 0          # just past the boundary: stay
    assert third(0.40, previous=0) == 1          # clearly past: switch
    assert third(0.64, previous=2) == 2
    assert third(0.60, previous=2) == 1


def test_time_to_contact_matches_the_geometry():
    """Area ~ 1/Z^2. An object at 6 m closing at 2 m/s has 3 s to contact."""
    t = ObjectTracker(lambda label: "danger")
    for i in range(8):
        z = 6.0 - 2.0 * 0.1 * i
        area = 0.01 * (6.0 / z) ** 2
        side = (area * W * H) ** 0.5
        track = t.update([("car", 0.9, box_at(W / 2, H / 2, side, side))], W, H, 10 + 0.1 * i)[0]
    # At t = 10.7 the object is at 4.6 m, closing at 2 m/s: 2.3 s to contact. The fit spans
    # the last 0.7 s, so it lands a little above the instantaneous value.
    assert track.time_to_contact(10.7) == pytest.approx(4.6 / 2.0, rel=0.15)


def test_track_is_forgotten_after_it_is_gone():
    t = ObjectTracker(lambda label: "danger")
    first = t.update([("car", 0.9, (100, 100, 200, 200))], W, H, 0.0)[0]
    t.update([], W, H, tracking.MAX_MISSED_SECONDS + 0.5)
    again = t.update([("car", 0.9, (100, 100, 200, 200))], W, H, tracking.MAX_MISSED_SECONDS + 0.6)[0]
    assert again.id != first.id


# ── Field-evaluation tool (scripts/evaluation/evaluate_sequences.py) ──

def _sequence_tool():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts" / "evaluation" / "evaluate_sequences.py"
    spec = importlib.util.spec_from_file_location("evaluate_sequences", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sequence_scoring():
    tool = _sequence_tool()
    events = [{"label": "person", "start": 1.0, "end": 3.0, "critical": True},
              {"label": "car", "start": 4.0, "end": 5.0, "critical": True},
              {"label": "chair", "start": 6.0, "end": 7.0},
              {"negative": True, "start": 8.0, "end": 10.0}]
    alerts = [{"t": 1.4, "label": "person", "priority": "high", "text": "Someone is ahead of you"},
              {"t": 6.2, "label": "chair", "priority": "medium", "text": "Chair, ahead"},
              {"t": 9.0, "label": "bench", "priority": "low", "text": "Bench, ahead"}]
    r = tool.score(events, alerts, 10.0)
    assert r["hazards"] == 3 and r["hazards_warned"] == 2
    assert r["critical"] == 2 and r["critical_missed"] == 1          # the car was never warned
    assert r["events"][0]["delay_s"] == pytest.approx(0.4)
    assert r["false_alerts"] == 1 and r["false_alerts_per_minute_negative"] == 30.0


def _legacy_pipeline():
    """scripts/evaluation/legacy_pipeline.py, importable from the tests."""
    import sys
    from pathlib import Path
    path = str(Path(__file__).resolve().parents[1] / "scripts" / "evaluation")
    if path not in sys.path:
        sys.path.insert(0, path)
    import legacy_pipeline
    return legacy_pipeline


def legacy_detector_or_skip():
    """The pre-upgrade detector, or an explicit skip when no authentic copy exists here (no git
    history and no fixture). A corrupt copy or a load error is NOT a skip: it propagates."""
    lp = _legacy_pipeline()
    try:
        return lp.load_legacy_detector_module()
    except lp.LegacyDetectorUnavailable as e:
        pytest.skip(f"historical comparison needs the {lp.LEGACY_REV} detector: {e}")


def make_bright_car_video(path):
    """A 'car' (bright frames) for 2 s at 30 fps, then 2 s of nothing (dark frames)."""
    import cv2
    import numpy as np
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 30, (W, H))
    for i in range(120):
        writer.write(np.full((H, W, 3), 230 if i < 60 else 10, np.uint8))
    writer.release()
    return path


class BrightMeansCar(FakeModels):
    """Stub model: a car on bright frames, nothing on dark ones."""
    def predict(self, image, conf=0.25, classes=None, max_det=100, **_):
        dets = [det("car", 280, 100, 360, 200, conf=0.9)] if image.mean() > 128 else []
        self.detections = dets
        return super().predict(image, conf, classes, max_det)


REPLAY_EVENTS = [{"label": "car", "start": 0.0, "end": 2.0, "critical": True},
                 {"negative": True, "start": 2.2, "end": 4.0}]


def check_replay(tool, video, model, pipeline):
    """The assertions of the end-to-end replay, shared so a genuine failure is tested to fail."""
    alerts, duration, observations = tool.replay(video, model, 0.132, pipeline)
    r = tool.score(REPLAY_EVENTS, alerts, duration)
    assert r["critical_missed"] == 0 and r["events"][0]["delay_s"] <= 0.15, pipeline
    assert r["false_alerts"] == 0, pipeline
    stability = tool.track_stability(REPLAY_EVENTS, observations)
    if pipeline == "new":
        assert stability == {"events": 1, "ids_per_object_mean": 1.0, "objects_with_one_id": 1, "extra_ids": 0}
    else:
        assert stability is None               # the old pipeline had no track ids


@pytest.mark.parametrize("pipeline", ["new", "legacy"])
def test_sequence_replay_end_to_end(tmp_path, pipeline):
    """Identical generated footage through each pipeline; the stub model reports a car only on
    bright frames, so the expected alert timing is known exactly. 'new' (the shipped detector)
    always runs; 'legacy' is the historical comparison and skips only when the authentic
    pre-upgrade detector cannot be found."""
    if pipeline == "legacy":
        legacy_detector_or_skip()
    tool = _sequence_tool()
    video = make_bright_car_video(tmp_path / "walk.avi")
    check_replay(tool, video, BrightMeansCar(), pipeline)


def test_repeated_alert_count():
    tool = _sequence_tool()
    events = [{"label": "car", "start": 0.0, "end": 10.0}]
    alerts = [{"t": t, "label": "car"} for t in (0.2, 4.5, 9.0)] + [{"t": 1.0, "label": "person"}]
    assert tool.repeated_alerts(events, alerts) == 2


def test_legacy_pipeline_is_the_pre_upgrade_detector():
    lp = _legacy_pipeline()
    legacy = legacy_detector_or_skip()
    assert legacy.__file__.startswith(lp.LEGACY_REV)
    assert hasattr(legacy, "TemporalConfirmer") and not hasattr(legacy, "ObjectTracker")
