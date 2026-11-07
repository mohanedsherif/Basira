"""
perception/distance.py — Metric distance, available only from a validated camera calibration.

A pinhole estimate needs the focal length of the actual camera at the actual resolution.
It is stored as a ratio (focal length in pixels / frame height), so it stays valid when the
capture resolution changes but not when the lens or the crop changes.

Without a validated calibration every function here returns None and Basira speaks
direction only. It never guesses a number.
"""

from __future__ import annotations

import json
import os
import statistics
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

from ..config import Config

# Classes whose real height varies little enough for a height-based estimate to mean
# anything. Dogs, chairs and tables vary too much between individual objects.
RELIABLE_HEIGHT_LABELS = {"person", "car", "bus", "truck", "bicycle", "motorcycle"}

MIN_CALIBRATION_DISTANCES = 3
MAX_HOLDOUT_ERROR = 0.15       # mean leave-one-out error above this fails validation
MIN_DISTANCE_M, MAX_DISTANCE_M = 0.5, 15.0

_cache = {"key": None, "value": None}


@dataclass(frozen=True)
class CameraCalibration:
    focal_ratio: float           # focal length in pixels / frame height
    holdout_error: float         # mean relative leave-one-out error
    samples: tuple               # ((true distance m, box height / frame height, object height m), ...)
    camera: str = "unknown"
    frame_size: tuple = (0, 0)
    created: str = ""

    @property
    def validated(self):
        return (len(self.samples) >= MIN_CALIBRATION_DISTANCES
                and 0 < self.holdout_error <= MAX_HOLDOUT_ERROR)


def _focal_ratio(sample):
    true_m, box_ratio, height_m = sample
    return true_m * box_ratio / height_m


def fit_calibration(samples, camera="unknown", frame_size=(0, 0)):
    """Fit from (true distance m, box height ratio, real object height m) measurements,
    scoring each one with a focal ratio fitted on the others."""
    samples = tuple(tuple(float(v) for v in s) for s in samples)
    if len(samples) < 2:
        raise ValueError("Need at least two measured distances.")
    errors = []
    for i, held_out in enumerate(samples):
        focal = statistics.median(_focal_ratio(s) for j, s in enumerate(samples) if j != i)
        predicted = held_out[2] * focal / held_out[1]
        errors.append(abs(predicted - held_out[0]) / held_out[0])
    return CameraCalibration(
        focal_ratio=statistics.median(_focal_ratio(s) for s in samples),
        holdout_error=sum(errors) / len(errors),
        samples=samples,
        camera=camera,
        frame_size=tuple(frame_size),
        created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def save_calibration(calibration, path=None):
    path = path or Config.CALIBRATION_FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({**asdict(calibration), "validated": calibration.validated}, fh, indent=2)
    _cache["key"] = None
    return path


def load_calibration(path=None):
    """The validated calibration, or None. Malformed or unvalidated files count as no file."""
    if Config.DISTANCE_MODE.strip().lower() == "off":
        return None
    path = path or Config.CALIBRATION_FILE
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return None
    if key == _cache["key"]:
        return _cache["value"]
    value = None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        calibration = CameraCalibration(
            focal_ratio=float(data["focal_ratio"]),
            holdout_error=float(data["holdout_error"]),
            samples=tuple(tuple(s) for s in data["samples"]),
            camera=str(data.get("camera", "unknown")),
            frame_size=tuple(data.get("frame_size", (0, 0))),
            created=str(data.get("created", "")),
        )
        if calibration.validated:
            value = calibration
        else:
            print(f"[Distance] {path} failed validation "
                  f"(error {calibration.holdout_error:.0%}); not announcing metres")
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[Distance] Ignoring unreadable calibration {path}: {e}")
    _cache["key"], _cache["value"] = key, value
    return value


def estimate_distance(label, box_h_ratio, truncated, calibration):
    """Metres rounded to 0.5, or None when the estimate would not be trustworthy."""
    if calibration is None or truncated or label not in RELIABLE_HEIGHT_LABELS or box_h_ratio <= 0:
        return None
    real_h_cm = Config.REAL_HEIGHTS.get(label)
    if not real_h_cm:
        return None
    metres = (real_h_cm / 100.0) * calibration.focal_ratio / box_h_ratio
    metres = min(max(metres, MIN_DISTANCE_M), MAX_DISTANCE_M)
    # Rounded so the TTS cache reuses files across frames
    return round(round(metres * 2) / 2, 1)
