"""The real-frame clothing evaluator (scripts/evaluation/evaluate_clothing_real.py): its scoring
rules, on hand-made records. These check the arithmetic, not clothing accuracy: no real
labelled frames exist yet."""

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "evaluation"))
import evaluate_clothing_real as E  # noqa: E402


def test_silence_on_hard_regions_cannot_hide_a_low_claim_rate():
    records = [("blue", "blue")] * 10 + [("red", None)] * 90 + [("patterned", None)] * 5
    s = E.score(records, min_class_claims=1)
    assert s["macro_precision"] == 1.0
    assert s["claim_rate_on_clear"] == pytest.approx(0.1)      # reported next to precision
    assert s["per_class"]["red"]["recall"] == 0.0
    assert s["unknown_rejection"] == 1.0


def test_a_claim_on_a_patterned_region_counts_against_precision():
    s = E.score([("blue", "blue"), ("patterned", "blue")], min_class_claims=1)
    assert s["per_class"]["blue"]["precision"] == 0.5
    assert s["unknown_rejection"] == 0.0


def test_rare_classes_are_listed_not_silently_averaged():
    records = [("blue", "blue")] * 12 + [("green", "red")]
    s = E.score(records, min_class_claims=10)
    assert s["classes_in_macro"] == 1 and s["classes_left_out"] == ["red"]
    assert s["micro_precision"] == pytest.approx(12 / 13)


def test_out_of_view_regions_are_not_scored():
    s = E.score([("not_visible", "blue"), ("", None)], min_class_claims=1)
    assert s["clear_regions"] == 0 and s["silent_regions"] == 0


def test_labels_are_checked(tmp_path):
    bad = tmp_path / "labels.csv"
    bad.write_text("image,session,x1,y1,x2,y2,upper,lower,others\na.jpg,S1,0,0,10,10,navy,black,\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="navy"):
        E.read_labels(bad)


def test_end_to_end_on_a_plain_image(tmp_path):
    # A flat blue rectangle: only proves the script runs and records timing.
    img = np.full((480, 640, 3), 128, np.uint8)
    img[60:460, 250:390] = (200, 60, 20)
    cv2.imwrite(str(tmp_path / "a.jpg"), img)
    (tmp_path / "labels.csv").write_text(
        "image,session,x1,y1,x2,y2,upper,lower,others\na.jpg,S1,250,60,390,460,blue,unknown,\n", encoding="utf-8")
    out = E.main(["--images", str(tmp_path), "--labels", str(tmp_path / "labels.csv"), "--min-class-claims", "1"])
    assert out["methods"]["lab"]["people"] == 1
    assert out["methods"]["hsv"]["ms_per_person_median"] is not None


# ── labelling workflow (prepare_clothing_labels.py) ──────────────────────

def test_prefill_adds_person_boxes_only_and_keeps_existing_labels(tmp_path):
    import prepare_clothing_labels as P
    images = tmp_path / "images"
    images.mkdir()
    for name in ("S1__clip__1.0.jpg", "S1__clip__2.0.jpg"):
        cv2.imwrite(str(images / name), np.zeros((48, 64, 3), np.uint8))
    out = tmp_path / "labels.csv"
    out.write_text("image,session,x1,y1,x2,y2,upper,lower,others\nS1__clip__1.0.jpg,S1,1,2,3,4,blue,black,\n",
                   encoding="utf-8")
    fake = lambda path: [("person", (10.4, 5, 40, 47)), ("chair", (0, 0, 8, 8))]  # noqa: E731
    rows = P.main(["--images", str(images), "--out", str(out)], detect=fake)
    assert len(rows) == 1 and rows[0]["session"] == "S1" and rows[0]["others"] == "0 0 8 8"
    assert rows[0]["upper"] == "" and rows[0]["x1"] == 10
    labels = E.read_labels(out)                         # still a valid labels file
    assert labels[0]["upper"] == "blue" and len(labels) == 2
