"""Integration: every exported artifact vs PyTorch, and the detector -> voice pipeline."""

import importlib.util
import time

import cv2
import pytest

from conftest import exported_artifacts
from basira.inference import ModelManager, detect_format
from basira.inference.metrics import compare_detections
from basira.inference.model_manager import RUNTIME_MODULES

ARTIFACTS = exported_artifacts()


def _runtime_installed(path):
    return all(importlib.util.find_spec(m) for m in RUNTIME_MODULES[detect_format(path)])


@pytest.mark.parametrize("artifact", ARTIFACTS, ids=[a.name for a in ARTIFACTS])
def test_exported_model_matches_pytorch(artifact, pt_model, bus_image):
    if not _runtime_installed(artifact):
        pytest.skip(f"{detect_format(artifact)} runtime not installed")
    mgr = ModelManager(warmup_runs=1, threads=2, logger=lambda *_: None)
    info = mgr.load(artifact)
    assert info.format == detect_format(artifact)
    sz = info.input_size
    small = cv2.resize(bus_image, (sz, sz))
    cand = mgr.predict(small, conf=0.25).detections

    ref = ModelManager(input_size=sz, warmup_runs=1, logger=lambda *_: None)
    ref.load(pt_model)
    base = ref.predict(small, conf=0.25).detections
    s = compare_detections(base, cand, priority_labels=["person", "bus"]).summary()

    assert info.names == ref.names, "class mapping must survive export"
    if "int8" in artifact.name:
        # INT8 is accepted or rejected by scripts/benchmarks/validate_models.py; here it just has to run.
        assert s["candidate_detections"] >= 0
    else:
        assert s["recall_vs_baseline"] >= 0.9
        assert s["priority_recall_vs_baseline"] == 1.0
        assert s["mean_iou"] >= 0.9


# ── detector integration ──────────────────────────────────────────────────

class FakeStreamer:
    def __init__(self, frame, age_s=0.0):
        self.frame, self.age_s, self.frame_id, self.connected = frame, age_s, 0, True

    def get_latest(self, copy=True):
        self.frame_id += 1
        return (self.frame.copy() if copy else self.frame), self.frame_id, time.monotonic() - self.age_s

    def get_frame_with_id(self):
        frame, fid, _ = self.get_latest()
        return frame, fid


class RecordingVoice:
    def __init__(self):
        self.calls, self._running, self._muted = [], True, False

    def say(self, en, ar=None, priority="medium", on_done=None, valid=None, on_start=None, preempt=False):
        self.calls.append((priority, en, ar))


@pytest.fixture
def detector_config(monkeypatch, pt_model):
    from basira.config import Config
    monkeypatch.setattr(Config, "MODEL_PATH", str(pt_model))
    monkeypatch.setattr(Config, "ENABLE_MODEL_FALLBACK", False)
    monkeypatch.setattr(Config, "CONFIDENCE", 0.5)
    monkeypatch.setattr(Config, "INFERENCE_INTERVAL", 0.0)
    monkeypatch.setattr(Config, "MODEL_WARMUP_RUNS", 1)
    monkeypatch.setattr(Config, "MAX_INFERENCE_FAILURES", 2)
    for flag in ("DEPTH_ESTIMATION", "FACE_RECOGNITION", "EMOTION_DETECTION",
                 "CURRENCY_DETECTION", "COLOR_DETECTION"):
        monkeypatch.setattr(Config, flag, False)
    return Config


def _run_detector(streamer, voice, until, timeout=20.0, before_start=None):
    from basira.perception.detector import DetectorThread
    det = DetectorThread(streamer, voice)
    det.start()
    if before_start:
        before_start(det)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline and not until(det):
            time.sleep(0.05)
        det.running_status = det.status()
    finally:
        det.stop()
        time.sleep(0.2)
    return det


def test_detector_announces_and_reports_boxes(detector_config, bus_image):
    voice = RecordingVoice()
    frame = cv2.resize(bus_image, (320, 240))
    det = _run_detector(FakeStreamer(frame), voice, lambda d: d.get_boxes() and voice.calls)
    boxes = det.get_boxes()
    assert boxes, "detector produced no boxes"
    for b in boxes:
        x1, y1, x2, y2 = b["coords"]
        assert 0 <= x1 < x2 <= 320 and 0 <= y1 < y2 <= 240     # mapped back to camera frame
        assert b["direction"] in ("on your left", "ahead", "on your right")
    assert voice.calls, "no spoken alerts"
    assert all(ar for _, _, ar in voice.calls), "every alert must carry Arabic text"
    status = det.running_status
    assert status["backend"] == "pytorch" and status["detection_state"] == "ACTIVE"
    assert det.status()["detection_state"] == "UNAVAILABLE", "stopped detector must not report ACTIVE"


def test_stale_frames_never_trigger_alerts(detector_config, bus_image):
    voice = RecordingVoice()
    streamer = FakeStreamer(cv2.resize(bus_image, (320, 240)), age_s=5.0)  # older than MAX_FRAME_AGE
    det = _run_detector(streamer, voice, lambda d: d._monitor.frames_processed >= 5)
    assert det._monitor.stale_results >= 5
    assert det.get_boxes(), "boxes are still shown on screen"
    # A frame this old also means the camera has stalled, which must be said; objects must not.
    assert [c for c in voice.calls if "camera lost" not in c[1]] == []


def test_inference_failures_are_announced_once_and_recovery_reported(detector_config, bus_image):
    voice = RecordingVoice()
    streamer = FakeStreamer(cv2.resize(bus_image, (320, 240)))
    state = {}

    def break_model(det):
        model = det._models._active.model
        state["orig"] = model.predict
        model.predict = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("NCNN crashed"))

    det = _run_detector(streamer, voice, lambda d: d._monitor.failures >= 6, before_start=break_model)
    warnings = [c for c in voice.calls if "not working" in c[1]]
    assert len(warnings) == 1 and warnings[0][0] == "danger"
    assert det.running_status["detection_state"] == "UNAVAILABLE"

    # recovery
    det._running = True
    det._models._active.model.predict = state["orig"]
    import threading
    t = threading.Thread(target=det._run, daemon=True)
    t.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not any("working again" in c[1] for c in voice.calls):
        time.sleep(0.05)
    det._running = False
    t.join(5)
    assert any("working again" in c[1] for c in voice.calls)
