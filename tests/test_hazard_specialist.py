"""The experimental hazard specialist inside the real detector decisions, and the diagnostics
view's data. Models are fakes; the rules under test are what may be spoken and shown."""

import json

import numpy as np
import pytest

from basira.camera import sources
from basira.config import Config
from basira.inference.detection import Detection
from basira.perception import detector as detector_module
from basira.perception.hazard_specialist import HazardSpecialist
from basira.speech import phrases
from test_detection_sequences import FRAME, Clock
from test_detector_logic import FakeCamera, FakeModels, FakeVoice, H, W, det


class FakeHazardModels(FakeModels):
    names = {0: "stairs", 1: "pole", 2: "manhole"}
    input_size = 416

    def load(self, *a, **k):
        return None


def hz(label, x1=200, y1=250, x2=440, y2=470, conf=0.8):
    ids = {v: k for k, v in FakeHazardModels.names.items()}
    return Detection(ids[label], label, conf, (x1, y1, x2, y2))


REPORT = {
    "measured_on": "PC, held-out ROD test split", "confidence": 0.4,
    "classes": {
        "stairs": {"precision": 0.81, "recall": 0.70, "status": "experimental"},
        "pole": {"precision": 0.55, "recall": 0.31, "status": "unreliable"},
    },
}


@pytest.fixture
def run(monkeypatch, tmp_path):
    clock = Clock()
    monkeypatch.setattr(detector_module, "time", clock)
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    report = tmp_path / "hazard_classes.json"
    report.write_text(json.dumps(REPORT))
    d = detector_module.DetectorThread(FakeCamera(), FakeVoice())
    d._models, d._calibration, d._running = FakeModels(), None, True
    d._active_objects, d._spoken_objects = d._select_active_objects()
    hazard_models = FakeHazardModels()
    spec = HazardSpecialist("hazard.pt", every=2, report_path=report, models=hazard_models)
    spec.load()
    d._hazard = spec

    def play(frames):
        """frames: list of (coco detections, hazard detections) per detector frame."""
        for i, (coco, hazard) in enumerate(frames):
            d._models.detections = list(coco)
            hazard_models.detections = list(hazard)
            d._process_frame(d.streamer.frame, i + 1, clock.now)
            clock.now += FRAME
        return d.voice.texts()
    play.detector, play.clock, play.hazard_models = d, clock, hazard_models
    return play


def test_gated_experimental_class_is_spoken_as_possible(run):
    said = run([([], [hz("stairs", conf=0.6)])] * 6)
    assert said == ["Possible stairs, ahead"]
    alert = run.detector.recent_alerts[-1]
    assert alert["experimental"] and alert["source"] == "hazard"
    assert alert["reason"].startswith("EXPERIMENTAL hazard model, held-out precision 0.81 recall 0.70")
    assert str(alert["track_id"]).startswith("H")


def test_class_that_failed_the_gate_is_shown_but_never_spoken(run):
    said = run([([], [hz("pole", conf=0.9)])] * 5)       # odd: the specialist ran on the last frame
    assert said == []
    boxes = run.detector.get_boxes()
    assert boxes and boxes[0]["label"] == "pole" and boxes[0]["status"] == "unreliable"


def test_without_a_report_nothing_experimental_is_spoken(run):
    run.detector._hazard.report = None
    assert run([([], [hz("stairs", conf=0.9)])] * 5) == []
    assert run.detector.get_boxes()[0]["status"] == "unvalidated"


def test_experimental_box_never_triggers_danger_or_stop(run):
    huge = hz("stairs", 0, 0, W, H, conf=0.95)        # fills the whole view
    said = run([([], [huge])] * 6)
    assert said == ["Possible stairs, ahead"]
    assert not any("Danger" in t for t in said)


def test_coco_danger_is_spoken_even_when_the_specialist_fails(run):
    run.hazard_models.error = RuntimeError("ncnn crashed")
    car = det("car", 0, 0, W, int(H * 0.8), conf=0.9)
    said = run([([car], [])] * 2)
    assert said and said[0].startswith("Danger! Car")
    assert run.detector._hazard.last_error.startswith("RuntimeError")


def test_coco_alert_is_queued_before_the_specialist_runs(run):
    order = []
    real_say = run.detector.voice.say
    run.detector.voice.say = lambda en, ar=None, p="medium", **kw: (order.append(en), real_say(en, ar, p, **kw))
    run.hazard_models.predict = (lambda image, conf=0.25, classes=None, max_det=100:
                                 (order.append("HAZARD RAN"), FakeModels.predict(run.hazard_models, image, conf))[1])
    run([([det("car", 0, 0, W, int(H * 0.8))], [hz("stairs")])])
    assert order.index("HAZARD RAN") > 0 and order[0].startswith("Danger! Car")


def test_specialist_boxes_are_never_carried_over_between_runs(run):
    run([([], [hz("stairs")])])                          # frame 1: specialist ran
    assert any(b["source"] == "hazard" for b in run.detector.get_boxes())
    run([([], [hz("stairs")])])                          # frame 2: not its turn (every 2nd)
    assert not any(b["source"] == "hazard" for b in run.detector.get_boxes())
    assert run.detector.last_frame_info["hazard_ran"] is False


def test_specialist_box_on_top_of_a_supported_detection_is_dropped(run):
    person = det("person", 200, 250, 440, 470)
    run([([person], [hz("manhole", 200, 250, 440, 470)])])
    labels = [b["label"] for b in run.detector.get_boxes()]
    assert labels == ["person"]


def test_summary_keeps_experimental_hazards_apart(run):
    run.detector.request_scene_summary(english_only=True)
    run([([det("person", 10, 10, 120, 300), det("person", 500, 10, 630, 300), det("chair", 260, 200, 380, 400)],
          [hz("stairs", 150, 400, 500, 479)])] * 3)
    assert run.detector.last_summary["text"] == "I can detect two people and a chair. Possibly also stairs."


def test_summary_never_mentions_a_class_that_failed_the_gate(run):
    run([([], [hz("pole", 0, 300, 100, 470)])] * 2)
    run.detector.request_scene_summary(english_only=True)
    run([([det("chair", 260, 200, 380, 400)], [hz("pole", 0, 300, 100, 470)])] * 3)
    assert run.detector.last_summary["text"] == "I can detect a chair."


def test_nothing_detected_never_claims_the_path_is_clear():
    en, ar = phrases.NOTHING_AHEAD
    assert "does not mean the path is clear" in en
    assert "لا يعني" in ar           # "does not mean"


def test_diagnostics_report_real_state(run):
    run([([det("car", 0, 0, W, int(H * 0.8))], [hz("stairs", conf=0.9)])] * 2)
    diag = run.detector.diagnostics()
    assert diag["source"]["mode"] == "UNKNOWN"          # a fake camera is never called LIVE
    sources_ = {o["source"] for o in diag["objects"]}
    assert sources_ == {"coco"}                          # frame 2: specialist did not run
    car = diag["objects"][0]
    assert car["label"] == "car" and car["status"] == "supported" and len(car["bbox"]) == 4
    danger = [a for a in diag["alerts"] if a["text"].startswith("Danger!")]
    assert danger and "box covers" in danger[0]["reason"] and danger[0]["track_id"] == car["track_id"]
    assert diag["hazard_model"]["classes"]["pole"]["status"] == "unreliable"
    assert diag["frame"]["hazard_ran"] is False
    json.dumps(diag)


def test_source_mode_comes_from_the_adapter_in_use(tmp_path):
    video = tmp_path / "corridor.mp4"
    video.write_bytes(b"")
    assert sources.source_mode(sources.OpenCVCamera(str(video)))["mode"] == "RECORDED"
    assert sources.source_mode(sources.OpenCVCamera(0))["mode"] == "LIVE"
    assert sources.source_mode(sources.ImageFolderCamera(tmp_path))["mode"] == "RECORDED"
    assert sources.source_mode(sources.SyntheticCamera())["mode"] == "SIMULATED"
    from basira.camera.streamer import StreamerThread
    assert sources.source_mode(StreamerThread("http://127.0.0.1:1/x"))["mode"] == "UNVERIFIED"


def test_specialist_load_failure_leaves_coco_running(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "HAZARD_MODEL_PATH", str(tmp_path / "missing_model"))
    d = detector_module.DetectorThread(FakeCamera(), FakeVoice())
    d._models = FakeModels()
    d._load_hazard_specialist()
    assert d._hazard is None and d._hazard_load_error
    assert d.diagnostics()["hazard_model"] == {"enabled": True, "loaded": False, "error": d._hazard_load_error}
