"""Depth maps are used only with their own source frame, and never when that frame is old
(audit P0: maps up to 2.5 s old were compared with the current frame's YOLO boxes)."""

import time

import numpy as np
import pytest

from basira.config import Config
from basira.perception import detector as detector_module
from basira.perception.detector import DepthResult, DetectorThread

from test_detector_logic import FakeCamera, FakeModels, FakeVoice, det


def wall_map():
    """A map the obstacle rule flags in the centre column (top cell as close as the floor)."""
    return np.ones((256, 256), np.float32)


def result(frame_ts, boxes=(), frame_id=7):
    return DepthResult(wall_map(), frame_id, frame_ts, tuple(boxes), frame_ts, frame_ts + 0.05, 50.0)


@pytest.fixture
def d(monkeypatch):
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    monkeypatch.setattr(Config, "DEPTH_ESTIMATION", True)
    monkeypatch.setattr(Config, "DEPTH_CONFIRM_RUNS", 1)
    monkeypatch.setattr(Config, "DEPTH_INTERVAL", 1e9)          # no real MiDaS job in these tests
    d = DetectorThread(FakeCamera(), FakeVoice())
    d._models = FakeModels()
    d._calibration = None
    d._running = True
    d._active_objects, d._spoken_objects = d._select_active_objects()

    class NoRealDepth:
        def submit(self, fn):
            raise AssertionError("a real MiDaS job was started")

        def shutdown(self, wait=False):
            pass
    d._depth_pool = NoRealDepth()
    d._last_depth_run = time.monotonic()
    return d


def run(d, *dets):
    d._models.detections = list(dets)
    d._process_frame(d.streamer.frame, 99, time.monotonic())


def obstacle_said(d):
    return [t for t in d.voice.texts() if "bstacle" in t]


def test_fresh_map_can_warn(d):
    d._depth_result = result(time.monotonic() - 0.1)
    run(d)
    assert obstacle_said(d)
    assert d._depth_stats["checked"] == 1


def test_map_from_an_old_frame_never_speaks(d):
    """Finished just now, but computed from a frame captured 1.5 s ago: rejected by capture age."""
    stale = DepthResult(wall_map(), 3, time.monotonic() - 1.5, (), time.monotonic() - 0.2,
                        time.monotonic(), 200.0)
    d._depth_result = stale
    run(d)
    assert obstacle_said(d) == []
    assert d._depth_stats["rejected_stale"] == 1 and d._depth_stats["checked"] == 0


def test_stale_map_is_counted_once(d):
    d._depth_result = result(time.monotonic() - 5.0)
    for _ in range(4):
        run(d)
    assert d._depth_stats["rejected_stale"] == 1


def test_each_map_is_checked_once(d, monkeypatch):
    monkeypatch.setattr(Config, "DEPTH_OBSTACLE_COOLDOWN", 0)
    d._depth_result = result(time.monotonic() - 0.1)
    for _ in range(3):
        run(d)
    assert d._depth_stats["checked"] == 1 and len(obstacle_said(d)) == 1


def test_suppression_uses_the_source_frames_boxes_not_the_current_ones(d):
    """A chair covered the cell when the map was made: no generic 'obstacle'. The current frame's
    empty box list must not change that (and vice versa below)."""
    chair_then = (0.3, 0.3, 0.7, 1.0)                    # covers the centre column cells
    d._depth_result = result(time.monotonic() - 0.1, boxes=[chair_then])
    run(d)                                               # current frame: nothing detected
    assert obstacle_said(d) == []


def test_current_box_does_not_hide_an_obstacle_of_the_source_frame(d):
    d._depth_result = result(time.monotonic() - 0.1, boxes=[])
    run(d, det("chair", 200, 150, 440, 480))             # a box now, but not in the map's frame
    assert obstacle_said(d)


def test_stale_current_frame_never_speaks_even_with_a_fresh_map(d, monkeypatch):
    monkeypatch.setattr(Config, "MAX_FRAME_AGE", 0.5)
    d._depth_result = result(time.monotonic() - 0.1)
    d._models.detections = []
    d._process_frame(d.streamer.frame, 99, time.monotonic() - 2.0)
    assert obstacle_said(d) == []


def test_ages_and_processing_time_are_reported(d):
    d._depth_result = result(time.monotonic() - 0.2)
    run(d)
    diag = d.depth_diagnostics()
    assert diag["checked"] == 1
    assert diag["age_at_use_ms"]["count"] == 1 and diag["age_at_use_ms"]["median_ms"] >= 200
    assert diag["max_age_s"] == Config.DEPTH_MAX_AGE


def test_job_carries_its_source_frame_and_boxes(d, monkeypatch):
    """A real submission (estimate_depth replaced) stores the submitting frame's id, capture
    time and COCO boxes with the map."""
    monkeypatch.setattr(Config, "DEPTH_INTERVAL", 0.0)
    monkeypatch.setattr(detector_module, "estimate_depth", lambda f: wall_map())

    class Sync:
        def submit(self, fn):
            fn()

        def shutdown(self, wait=False):
            pass
    d._depth_pool = Sync()
    captured = time.monotonic()
    d._models.detections = [det("chair", 64, 48, 128, 96)]
    d._process_frame(d.streamer.frame, 42, captured)
    r = d._depth_result
    assert r.frame_id == 42 and r.frame_ts == captured
    assert len(r.boxes) == 1 and r.boxes[0] == pytest.approx((0.1, 0.1, 0.2, 0.2), abs=0.01)
    assert r.processing_ms >= 0 and d._depth_stats["completed"] == 1


def test_only_one_depth_job_runs_at_a_time(d, monkeypatch):
    monkeypatch.setattr(Config, "DEPTH_INTERVAL", 0.0)
    submitted = []

    class Never:
        def submit(self, fn):
            submitted.append(fn)                         # never finishes

        def shutdown(self, wait=False):
            pass
    d._depth_pool = Never()
    for _ in range(5):
        run(d)
    assert len(submitted) == 1 and d._depth_stats["skipped_busy"] == 4


def test_metric_fusion_ignores_maps_that_are_not_nearly_current(d, monkeypatch):
    monkeypatch.setattr(Config, "DEPTH_METRIC_FUSION", True)
    used = []
    monkeypatch.setattr(d, "_fuse_with_depth", lambda h, m, b: used.append(m) or h)
    d._calibration = None
    d._depth_result = result(time.monotonic() - 0.5)     # usable for the path check, not for metres
    run(d, det("person", 280, 50, 360, 400))
    assert used == []


def test_depth_is_off_by_default():
    assert Config.DEPTH_ESTIMATION is False or Config.DEPTH_ESTIMATION == bool(
        __import__("os").getenv("BASIRA_DEPTH_ESTIMATION"))


def test_a_stale_map_breaks_the_run_of_confirming_maps(d, monkeypatch):
    """With 2 maps required, fresh - stale - fresh is not "2 in a row"."""
    monkeypatch.setattr(Config, "DEPTH_CONFIRM_RUNS", 2)
    d._depth_result = result(time.monotonic() - 0.1, frame_id=1)
    run(d)
    d._depth_result = result(time.monotonic() - 5.0, frame_id=2)
    run(d)
    d._depth_result = result(time.monotonic() - 0.1, frame_id=3)
    run(d)
    assert obstacle_said(d) == []
    d._depth_result = result(time.monotonic() - 0.1, frame_id=4)
    run(d)
    assert obstacle_said(d)
