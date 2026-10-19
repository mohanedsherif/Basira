"""
vision/obstacles.py — Obstacle warning from monocular depth (MiDaS v2.1 small).

Warns about anything close in front of the wearer, including things YOLO has no
label for: walls, poles, open doors, low branches. MiDaS gives relative inverse
depth; geometry.zone_distances turns it into rough metres for the left, middle
and right thirds of the frame. The scale is measured once per camera
(python -m basira.tools.calibrate depth) and refined live from YOLO objects
whose distance is known (geometry.estimate_distance).

Covers obstacles at body and head height, the ones a white cane misses. It does
NOT see drop-offs, kerbs or steps down: those are below Config.OBSTACLE_BAND.

Model: MiDaS v2.1 small (https://github.com/isl-org/MiDaS, MIT), ONNX, run with
OpenCV DNN so the Pi needs no PyTorch. Get it with: python scripts/download_models.py
"""

import os
import threading
import time

import cv2
import numpy as np

from ..config import Config
from .geometry import ZONES, depth_scale, half_metre, zone_distances

LEFT, AHEAD, RIGHT = 0, 1, 2

_MEAN = np.array([0.485, 0.456, 0.406], np.float32)   # ImageNet, as MiDaS was trained
_STD  = np.array([0.229, 0.224, 0.225], np.float32)


class DepthEstimator:
    SIZE = 256   # MiDaS small input

    def __init__(self, model_path=None):
        self._lock = threading.Lock()
        self._net  = cv2.dnn.readNet(model_path or Config.DEPTH_MODEL)

    @staticmethod
    def available():
        return os.path.exists(Config.DEPTH_MODEL)

    def infer(self, frame):
        """SIZE x SIZE float32 relative inverse depth (bigger = closer) for a BGR frame."""
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        x = cv2.resize(rgb, (self.SIZE, self.SIZE), interpolation=cv2.INTER_CUBIC)
        x = (x.astype(np.float32) / 255 - _MEAN) / _STD
        blob = np.ascontiguousarray(x.transpose(2, 0, 1)[None])
        with self._lock:
            self._net.setInput(blob)
            out = self._net.forward()
        return out.reshape(self.SIZE, self.SIZE)


# ── Phrases (fixed set, so every one can be pre-warmed in the TTS cache) ──

def _metres(dist):
    return max(0.5, half_metre(dist))


def alert_text(zone, dist=None, clear=None):
    """(en, ar). dist None = "stop" alert. clear = the side where depth sees more room.
    Never "clear" / "the way is open": depth misses kerbs, steps down and thin things."""
    dir_en, dir_ar = ZONES[zone]
    if dist is None:
        en, ar = "Stop! Obstacle ahead", "قف! عائق أمامك"
    else:
        m = _metres(dist)
        en, ar = f"Obstacle {dir_en}, {m} meters", f"عائق {dir_ar}، {m} متر"
    if clear is not None:
        en += f", more room {ZONES[clear][0]}"
        ar += f"، في مساحة أكتر {ZONES[clear][1]}"
    return en, ar


def obstacle_phrases():
    """Every (en, ar) the monitor can say with the current Config."""
    def steps(limit):
        return [m / 2 for m in range(1, int(_metres(limit) * 2) + 1)]

    phrases = []
    for clear in (None, LEFT, RIGHT):
        phrases.append(alert_text(AHEAD, None, clear))
        phrases += [alert_text(AHEAD, d, clear) for d in steps(Config.OBSTACLE_WARN_M)]
    for side in (LEFT, RIGHT):
        phrases += [alert_text(side, d) for d in steps(Config.OBSTACLE_SIDE_M)]
    return phrases


class ObstacleMonitor:
    """
    One check per depth frame: speaks at most one alert, most urgent first.
      stop  something ahead within OBSTACLE_STOP_M — said on the first sighting
      warn  ahead within OBSTACLE_WARN_M, or a side within OBSTACLE_SIDE_M —
            needs OBSTACLE_CONFIRM checks in a row, to ignore depth flicker
    An alert repeats after its cooldown only while the obstacle gets closer;
    otherwise (standing still facing a wall) only every OBSTACLE_REPEAT seconds.
    """

    def __init__(self, estimator, voice):
        self.estimator = estimator
        self.voice     = voice
        self.scale     = Config.DEPTH_SCALE
        self.latest    = None            # (left, ahead, right) metres, for the display
        self._streak   = [0, 0, 0]
        self._last     = {}              # alert key -> (ts, dist)

    def check(self, frame, boxes=(), recent_danger=False, now=None):
        """Run depth on frame and speak if needed. boxes = DetectorThread boxes of
        the same frame; recent_danger = the detector just said "stop immediately".
        Returns (left, ahead, right) distances in metres."""
        inv = self.estimator.infer(frame)
        h, w = frame.shape[:2]
        self._calibrate(inv, boxes, w, h)
        dists = zone_distances(inv, self.scale)
        self.latest = dists
        alert = self._decide(dists, boxes, recent_danger, time.time() if now is None else now)
        if alert:
            en, ar, priority = alert
            self.voice.say(en, ar, priority)
        return dists

    # ── Internals ──

    def _calibrate(self, inv, boxes, w, h):
        """Nudge the scale toward what YOLO objects of known size imply (bounded,
        so a bad box can't silence warnings by inflating every distance)."""
        if not Config.DEPTH_AUTO_SCALE:
            return
        samples = [depth_scale(inv, b["coords"], w, h, b["dist"]) for b in boxes if b.get("dist")]
        samples = [s for s in samples if s]
        if not samples:
            return
        lo, hi = Config.DEPTH_SCALE / 2, Config.DEPTH_SCALE * 2
        target = min(max(float(np.median(samples)), lo), hi)
        self.scale += 0.2 * (target - self.scale)

    @staticmethod
    def _limit(zone):
        return Config.OBSTACLE_WARN_M if zone == AHEAD else Config.OBSTACLE_SIDE_M

    def _due(self, key, dist, now, cooldown):
        last = self._last.get(key)
        if last:
            ts, last_dist = last
            closer = dist < last_dist - 0.4
            if now - ts < (cooldown if closer else max(cooldown, Config.OBSTACLE_REPEAT)):
                return False
        self._last[key] = (now, dist)
        return True

    def _named_by_yolo(self, zone, boxes):
        """YOLO is already announcing an object here by name, with its distance."""
        dir_en = ZONES[zone][0]
        limit  = self._limit(zone) + 0.5
        return any(b.get("direction") == dir_en and b.get("dist") and b["dist"] <= limit
                   for b in boxes)

    def _clear_side(self, dists):
        open_sides = [s for s in (LEFT, RIGHT) if dists[s] > Config.OBSTACLE_WARN_M]
        return max(open_sides, key=lambda s: dists[s]) if open_sides else None

    def _decide(self, dists, boxes, recent_danger, now):
        """(en, ar, priority) to say, or None."""
        for z, d in enumerate(dists):
            self._streak[z] = self._streak[z] + 1 if d <= self._limit(z) else 0

        ahead = dists[AHEAD]
        if ahead <= Config.OBSTACLE_STOP_M:
            # No confirmation: a missed stop is worse than a false one.
            # Skipped only if the detector just said "<object> is very close, stop".
            if not recent_danger and self._due("stop", ahead, now, Config.OBSTACLE_STOP_COOLDOWN):
                return (*alert_text(AHEAD, None, self._clear_side(dists)), "danger")
            return None

        for z in sorted((AHEAD, LEFT, RIGHT), key=lambda z: (z != AHEAD, dists[z])):
            if self._streak[z] < Config.OBSTACLE_CONFIRM or self._named_by_yolo(z, boxes):
                continue
            if self._due(f"warn{z}", dists[z], now, Config.OBSTACLE_COOLDOWN):
                clear = self._clear_side(dists) if z == AHEAD else None
                return (*alert_text(z, dists[z], clear), "high")
        return None
