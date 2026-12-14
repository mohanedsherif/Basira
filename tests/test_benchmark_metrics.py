"""Latency statistics and baseline-consistency metrics."""

import math

import numpy as np
import pytest

from basira.inference import Detection
from basira.inference.metrics import compare_detections, latency_summary, percentile


@pytest.mark.parametrize("pct", [0, 50, 95, 99, 100])
def test_percentile_matches_numpy(pct):
    data = list(np.random.default_rng(0).gamma(2.0, 10.0, size=257))
    assert percentile(data, pct) == pytest.approx(float(np.percentile(data, pct)))


def test_latency_summary():
    s = latency_summary([10, 10, 10, 30])
    assert s["count"] == 4 and s["mean_ms"] == 15 and s["median_ms"] == 10
    assert s["fps"] == pytest.approx(1000 / 15)
    assert s["max_ms"] == 30 and s["min_ms"] == 10


def test_latency_summary_empty():
    s = latency_summary([])
    assert s["count"] == 0 and math.isnan(s["median_ms"]) and s["fps"] == 0.0


def D(cls, label, conf, box):
    return Detection(cls, label, conf, box)


def test_identical_detections_fully_consistent():
    dets = [D(0, "person", 0.9, (0, 0, 10, 20)), D(2, "car", 0.8, (50, 50, 90, 80))]
    s = compare_detections(dets, list(dets), priority_labels=["person", "car"]).summary()
    assert s["matched"] == 2 and s["missed"] == 0 and s["extra"] == 0
    assert s["mean_iou"] == 1.0 and s["mean_abs_conf_delta"] == 0
    assert s["priority_recall_vs_baseline"] == 1.0


def test_missed_extra_and_class_mismatch():
    base = [D(0, "person", 0.9, (0, 0, 10, 20)), D(2, "car", 0.8, (50, 50, 90, 80))]
    cand = [D(0, "person", 0.7, (1, 0, 10, 20)),           # matched, lower confidence
            D(7, "truck", 0.8, (50, 50, 90, 80)),          # same place, wrong class
            D(9, "traffic light", 0.6, (200, 0, 210, 30))]  # extra
    s = compare_detections(base, cand, priority_labels=["person", "car"]).summary()
    assert s["matched"] == 1
    assert s["missed"] == 1 and s["class_mismatches"] == 1
    assert s["extra"] == 2
    assert s["mean_conf_delta"] == pytest.approx(-0.2)
    assert s["priority_recall_vs_baseline"] == 0.5
    assert s["recall_vs_baseline"] == 0.5


def test_benchmark_script_end_to_end(tmp_path, pt_model, root):
    """benchmark_models.py: subprocess worker, outputs, environment labelling."""
    import json
    import subprocess
    import sys
    from ultralytics.utils import ASSETS
    out = tmp_path / "bench"
    proc = subprocess.run(
        [sys.executable, str(root / "scripts" / "benchmarks" / "benchmark_models.py"), "--models", str(pt_model),
         "--images", str(ASSETS), "--threads", "1", "--warmup", "2", "--runs", "5", "--repeats", "2", "--out", str(out)],
        capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr[-2000:]
    for name in ("benchmark_results.csv", "benchmark_results.json", "benchmark_summary.md", "environment.json"):
        assert (out / name).is_file(), name
    row = json.loads((out / "benchmark_results.json").read_text())[0]
    assert row["status"] == "ok" and row["failures"] == 0
    assert row["frame_latency"]["count"] == 10 and row["init_ms"] > 0
    assert row["consistency@0.25"]["recall_vs_baseline"] == 1.0      # baseline vs itself
    env = json.loads((out / "environment.json").read_text())
    summary = (out / "benchmark_summary.md").read_text(encoding="utf-8")
    if not env["is_raspberry_pi"]:
        assert "NOT RASPBERRY PI HARDWARE" in summary


def test_low_iou_is_not_a_match():
    base = [D(0, "person", 0.9, (0, 0, 10, 10))]
    cand = [D(0, "person", 0.9, (8, 8, 18, 18))]
    s = compare_detections(base, cand).summary()
    assert s["matched"] == 0 and s["missed"] == 1 and s["extra"] == 1
