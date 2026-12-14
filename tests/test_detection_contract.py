"""The normalised Detection contract and box-coordinate conventions."""

import cv2
import pytest

from basira.inference import Detection, ModelManager, box_iou, clip_box, scale_box


def test_detection_geometry():
    d = Detection(0, "person", 0.9, (10.0, 20.0, 50.0, 120.0))
    assert d.width == 40 and d.height == 100 and d.x_center == 30
    assert d.track_id is None


def test_clip_box_to_image():
    assert clip_box((-5, -1, 300, 250), 224, 224) == (0.0, 0.0, 224.0, 224.0)


def test_scale_box_inverts_squash():
    # detector.py squashes 320x240 -> 224x224, then maps boxes back
    small = (56.0, 56.0, 112.0, 168.0)
    assert scale_box(small, (224, 224), (320, 240)) == pytest.approx((80.0, 60.0, 160.0, 180.0))


def test_box_iou():
    assert box_iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    assert box_iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0
    assert box_iou((0, 0, 10, 10), (5, 0, 15, 10)) == pytest.approx(1 / 3)


def test_predict_returns_contract_in_input_pixels(pt_model, bus_image):
    mgr = ModelManager(input_size=224, warmup_runs=1, logger=lambda *_: None)
    mgr.load(pt_model)
    small = cv2.resize(bus_image, (224, 224))
    r = mgr.predict(small, conf=0.25)
    assert r.image_shape == (224, 224)
    assert r.detections, "bus.jpg should produce detections"
    labels = {d.label for d in r.detections}
    assert "person" in labels and "bus" in labels
    for d in r.detections:
        assert isinstance(d.class_id, int) and isinstance(d.label, str)
        assert 0.25 <= d.confidence <= 1.0
        x1, y1, x2, y2 = d.bbox_xyxy
        assert 0 <= x1 < x2 <= 224 and 0 <= y1 < y2 <= 224
    assert r.total_ms > 0 and r.inference_ms > 0


def test_class_filter_and_max_det(pt_model, bus_image):
    mgr = ModelManager(input_size=224, warmup_runs=1, logger=lambda *_: None)
    mgr.load(pt_model)
    person_id = next(k for k, v in mgr.names.items() if v == "person")
    r = mgr.predict(cv2.resize(bus_image, (224, 224)), conf=0.25, classes=[person_id], max_det=2)
    assert len(r.detections) <= 2
    assert {d.label for d in r.detections} == {"person"}
