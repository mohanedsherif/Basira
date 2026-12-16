"""tools/calibrate.py phase-1 corrections: runtime preprocessing, edge margin, pinhole
consistency, evidence, and refusing metres from a calibration made with another model."""

import json
import time

import numpy as np
import pytest

from basira.config import Config
from basira.inference.detection import Detection, runtime_predict
from basira.perception.distance import fit_calibration, load_calibration, save_calibration
from basira.tools import calibrate as cal

from test_detector_logic import FakeModels, H, W, det, detector, process  # noqa: F401


class Camera:
    def __init__(self, frames=40):
        self.frame = np.zeros((H, W, 3), np.uint8)
        self.n = 0

    def get_latest(self, copy=True):
        self.n += 1
        return self.frame, self.n, time.monotonic()


def test_runtime_predict_squashes_and_scales_back_like_the_detector():
    models = FakeModels([det("person", 280, 40, 360, 420)])
    _, boxes = runtime_predict(models, np.zeros((H, W, 3), np.uint8), conf=0.4)
    assert boxes[0].bbox_xyxy == pytest.approx((280, 40, 360, 420), abs=2)


def test_box_near_the_edge_is_not_a_whole_body():
    assert cal.whole_body((0, 30, 10, 400), 480) == (True, "whole body")
    ok, reason = cal.whole_body((0, 30, 10, 465), 480)          # 15 px short of the bottom: 3 %
    assert not ok and "bottom" in reason, "1 % used to accept this cut-off body"
    assert not cal.whole_body((0, 10, 10, 400), 480)[0]


def test_measurement_records_every_frame_and_keeps_evidence(tmp_path):
    models = FakeModels([det("person", 280, 40, 360, 420)])
    evidence = cal.Evidence(tmp_path)
    ratio, summary, problem = cal.measure_box_ratio(Camera(), models, frames=5, evidence=evidence, label="5m")
    assert problem == "" and ratio == pytest.approx(380 / 480, abs=0.01)
    assert summary["accepted"] == 5 and len(summary["frames"]) == 5
    assert (evidence.dir / "5m_accepted.jpg").is_file()
    evidence.save(outcome="test")
    assert json.loads((evidence.dir / "calibration_run.json").read_text())["outcome"] == "test"


def test_cut_off_person_is_rejected_with_the_reason_and_a_frame(tmp_path):
    models = FakeModels([det("person", 280, 40, 360, 470)])
    evidence = cal.Evidence(tmp_path)
    ratio, summary, problem = cal.measure_box_ratio(Camera(), models, frames=4, timeout=0.5,
                                                    evidence=evidence, label="3m")
    assert ratio is None and "bottom" in problem
    assert (evidence.dir / "3m_rejected.jpg").is_file()


def test_the_2026_12_05_samples_are_flagged_inconsistent():
    """Recorded on the Pi: 3 m -> 0.428, 4 m -> 0.208. A pinhole camera needs 0.428/0.208 = 4/3."""
    spread = cal.pinhole_spread([(3.0, 0.428, 1.75), (4.0, 0.208, 1.75)])
    assert spread > cal.MAX_SPREAD
    assert cal.pinhole_spread([(3.0, 0.40, 1.75), (4.0, 0.30, 1.75), (5.0, 0.24, 1.75)]) < 0.01


def test_feet_come_into_view_beyond_about_four_metres():
    assert cal.closest_whole_body_distance(1.6, 41.9) == pytest.approx(4.2, abs=0.1)


def test_inconsistent_calibration_never_validates(tmp_path):
    from dataclasses import replace
    good = fit_calibration([(4.5, 0.50, 1.75), (5.5, 0.41, 1.75), (6.5, 0.35, 1.75)])
    assert good.validated
    assert not replace(good, consistent=False).validated


def test_calibration_from_another_model_gives_no_metres(detector, tmp_path, monkeypatch):  # noqa: F811
    from dataclasses import replace

    class Info:
        model_name, format, input_size = "yolo11n", "ncnn", 320
    detector._models.info = Info()
    samples = [(2.0, 0.60, 1.7), (3.0, 0.40, 1.7), (4.0, 0.30, 1.7)]
    detector._calibration = replace(fit_calibration(samples), model="yolo11s|pt|416")
    process(detector, det("person", 280, 96, 360, 384))
    assert detector.get_boxes()[0]["dist"] is None
    assert detector._calibration is None


def test_calibration_with_the_same_model_gives_metres(detector):  # noqa: F811
    from dataclasses import replace

    class Info:
        model_name, format, input_size = "yolo11n", "ncnn", 320
    detector._models.info = Info()
    samples = [(2.0, 0.60, 1.7), (3.0, 0.40, 1.7), (4.0, 0.30, 1.7)]
    detector._calibration = replace(fit_calibration(samples), model="yolo11n|ncnn|320")
    process(detector, det("person", 280, 96, 360, 384))
    assert detector.get_boxes()[0]["dist"] == 2


def test_new_fields_round_trip_and_old_files_still_load(tmp_path, monkeypatch):
    from dataclasses import replace
    monkeypatch.setattr(Config, "DISTANCE_MODE", "auto")
    path = str(tmp_path / "cal.json")
    c = replace(fit_calibration([(2.0, 0.60, 1.7), (3.0, 0.40, 1.7), (4.0, 0.30, 1.7)]),
                model="m|pt|320", evidence="x", consistent=True)
    save_calibration(c, path)
    assert load_calibration(path).model == "m|pt|320"
    data = json.loads(open(path).read())
    for key in ("model", "evidence", "consistent"):
        data.pop(key)
    (tmp_path / "old.json").write_text(json.dumps(data))
    old = load_calibration(str(tmp_path / "old.json"))
    assert old is not None and old.model == "" and old.consistent
