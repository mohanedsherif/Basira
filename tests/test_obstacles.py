import os

import cv2
import numpy as np
import pytest

from basira.config import Config
from basira.vision.geometry import depth_scale, zone_distances
from basira.vision.obstacles import (
    AHEAD,
    RIGHT,
    DepthEstimator,
    ObstacleMonitor,
    alert_text,
    obstacle_phrases,
)

SCALE = Config.DEPTH_SCALE
FAR   = SCALE / 10          # MiDaS value of a surface 10 m away


def depth_map(left=10.0, ahead=10.0, right=10.0, floor=None):
    """Fake MiDaS output: each third of the frame at the given distance in metres;
    `floor` puts a near surface in the bottom rows, outside OBSTACLE_BAND."""
    inv = np.full((256, 256), FAR, np.float32)
    for i, d in enumerate((left, ahead, right)):
        inv[:, i * 256 // 3:(i + 1) * 256 // 3] = SCALE / d
    if floor:
        inv[int(256 * Config.OBSTACLE_BAND[1]) + 2:] = SCALE / floor
    return inv


class FakeEstimator:
    def __init__(self):
        self.inv = depth_map()

    def infer(self, frame):
        return self.inv


class FakeVoice:
    def __init__(self):
        self.said = []

    def say(self, en, ar=None, priority="medium"):
        self.said.append((en, ar, priority))


FRAME = np.zeros((480, 640, 3), np.uint8)


@pytest.fixture
def mon(monkeypatch):
    monkeypatch.setattr(Config, "DEPTH_AUTO_SCALE", False)
    return ObstacleMonitor(FakeEstimator(), FakeVoice())


def run(mon, now, boxes=(), recent_danger=False, **zones):
    mon.estimator.inv = depth_map(**zones)
    before = len(mon.voice.said)
    mon.check(FRAME, list(boxes), recent_danger, now=now)
    return mon.voice.said[before:]


# ── geometry ──

def test_zone_distances_reads_each_third():
    left, ahead, right = zone_distances(depth_map(left=3.0, ahead=0.8, right=1.5), SCALE)
    assert (round(left, 2), round(ahead, 2), round(right, 2)) == (3.0, 0.8, 1.5)


def test_floor_below_the_band_is_not_an_obstacle():
    assert zone_distances(depth_map(floor=0.4), SCALE)[AHEAD] > 5


def test_depth_scale_recovers_the_scale_from_a_known_distance():
    inv = depth_map(ahead=2.0)
    assert depth_scale(inv, (240, 100, 400, 400), 640, 480, 2.0) == pytest.approx(SCALE)


# ── alerts ──

def test_stop_is_immediate_and_points_to_the_side_with_more_room(mon):
    said = run(mon, 0, left=0.9, ahead=0.6, right=4.0)
    assert said == [(*alert_text(AHEAD, None, RIGHT), "danger")]
    assert said[0][:2] == ("Stop! Obstacle ahead, more room on your right", "قف! عائق أمامك، في مساحة أكتر على يمينك")


def test_no_alert_ever_claims_the_way_is_clear():
    """Regression: "clear on your right" / "الطريق مفتوح" told the wearer a side was safe."""
    for en, ar in obstacle_phrases():
        assert "clear" not in en.lower() and "مفتوح" not in ar and "لا يوجد" not in ar


def test_warning_needs_confirmation(mon):
    assert run(mon, 0.0, left=1.5, ahead=1.6, right=1.5) == []
    assert run(mon, 0.4, left=1.5, ahead=1.6, right=1.5) == [
        ("Obstacle ahead, 1.5 meters", "عائق أمامك، 1.5 متر", "high")]          # no side is clear


def test_flicker_resets_confirmation(mon):
    run(mon, 0.0, ahead=1.6)
    run(mon, 0.4)                                   # gone for one frame
    assert run(mon, 0.8, ahead=1.6) == []


def test_still_obstacle_repeats_slowly_approaching_one_quickly(mon):
    assert run(mon, 0, ahead=0.9)
    assert run(mon, Config.OBSTACLE_STOP_COOLDOWN + 0.1, ahead=0.9) == []      # not closer
    assert run(mon, Config.OBSTACLE_REPEAT + 0.1, ahead=0.9)                   # reminder
    t = Config.OBSTACLE_REPEAT + 0.1
    assert run(mon, t + Config.OBSTACLE_STOP_COOLDOWN + 0.1, ahead=0.4)        # closer


def test_stop_defers_to_the_detectors_named_danger_alert(mon):
    assert run(mon, 0, ahead=0.6, recent_danger=True) == []
    assert run(mon, 0.4, ahead=0.6)


def test_warning_skipped_when_yolo_names_the_object(mon):
    person = {"label": "person", "direction": "ahead", "dist": 1.5, "coords": (250, 0, 390, 480)}
    run(mon, 0.0, [person], ahead=1.6)
    assert run(mon, 0.4, [person], ahead=1.6) == []


def test_side_warning_when_ahead_is_clear(mon):
    run(mon, 0.0, left=0.6)
    assert run(mon, 0.4, left=0.6)[0][0] == "Obstacle on your left, 0.5 meters"


def test_corridor_walls_beyond_side_limit_are_quiet(mon):
    for t in range(5):
        assert run(mon, t, left=1.0, right=1.0) == []


def test_side_warning_still_heard_while_ahead_is_on_cooldown(mon):
    run(mon, 0.0, ahead=1.6)
    run(mon, 0.4, ahead=1.6)                         # ahead warned
    run(mon, 0.8, ahead=1.6, right=0.6)
    assert run(mon, 1.2, ahead=1.6, right=0.6)[0][0] == "Obstacle on your right, 0.5 meters"


def test_every_alert_is_prewarmed(mon):
    cached = set(obstacle_phrases())
    said = []
    for ahead in (0.3, 0.6, 1.0, 1.2, 1.6, 2.0):
        for side in (0.2, 0.5, 0.7, 3.0, 10.0):
            m = ObstacleMonitor(FakeEstimator(), FakeVoice())
            for t in (0, 1):
                said += run(m, t, left=side, ahead=ahead, right=10.0)
                said += run(m, t + 30, left=10.0, ahead=10.0, right=side)
    assert said and {(en, ar) for en, ar, _ in said} <= cached


# ── auto-scale ──

def test_auto_scale_moves_toward_yolo_but_stays_bounded(monkeypatch):
    monkeypatch.setattr(Config, "DEPTH_AUTO_SCALE", True)
    mon = ObstacleMonitor(FakeEstimator(), FakeVoice())
    person = {"label": "person", "direction": "ahead", "dist": 4.0, "coords": (250, 0, 390, 480)}
    mon.estimator.inv = depth_map(ahead=2.0)          # YOLO says 4 m where depth says 2 m
    for t in range(60):
        mon.check(FRAME, [person], now=t)
    assert mon.scale == pytest.approx(2 * SCALE, rel=0.01)   # implied 2x, the upper bound
    mon.estimator.inv = depth_map(ahead=20.0)         # implies 0.2x: clamped to 0.5x
    for t in range(60, 120):
        mon.check(FRAME, [person], now=t)
    assert mon.scale == pytest.approx(SCALE / 2, rel=0.01)


# ── real model (only when downloaded) ──

@pytest.mark.skipif(not DepthEstimator.available(), reason="python scripts/download_models.py")
def test_real_midas_model_runs():
    rng = np.random.default_rng(0)
    frame = rng.integers(0, 255, (480, 640, 3), np.uint8)
    inv = DepthEstimator().infer(frame)
    assert inv.shape == (256, 256) and np.isfinite(inv).all()
    assert all(d > 0 for d in zone_distances(inv, SCALE))


@pytest.mark.skipif(not DepthEstimator.available(), reason="python scripts/download_models.py")
def test_real_midas_sees_a_near_box_as_nearer():
    """A frame filled by a nearby textured surface vs. a far scene with a horizon."""
    path = os.path.join(os.path.dirname(__file__), "..", "prototypes", "seesay", "images",
                        "2024-12-31_115306.805.jpg")
    far = cv2.imread(path)
    near = cv2.resize(far[60:140, 140:220], (far.shape[1], far.shape[0]))   # zoom = closer
    est = DepthEstimator()
    assert zone_distances(est.infer(near), SCALE)[AHEAD] < zone_distances(est.infer(far), SCALE)[AHEAD]
