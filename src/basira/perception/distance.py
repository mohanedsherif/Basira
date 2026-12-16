"""
perception/distance.py — Metric distance, available only from a validated camera calibration.

A pinhole estimate needs the focal length of the actual camera at the actual resolution.
It is stored as a ratio (focal length in pixels / frame height), so it stays valid when the
capture resolution changes but not when the lens or the crop changes.

Two ways to a validated calibration:
  fit   three or more tape-measured distances; the focal ratio is fitted to them and each one
        is scored with a ratio fitted on the others (leave-one-out).
  spec  the focal ratio is CALCULATED from the lens datasheet and the sensor area libcamera
        reports for the running mode (ScalerCrop); one or more tape-measured distances only
        CHECK it. A crop or mode that differs from the checked one turns metres off again.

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

MIN_CALIBRATION_DISTANCES = 3     # fit method
MIN_SPEC_CHECKS = 1               # spec method: the ratio is not fitted, only checked

# Raspberry Pi Camera Module 3 datasheet: focal length (mm) per lens, pixel pitch 1.4 um.
# Keyed by the libcamera model name. Other sensors have no entry: no spec-based distance.
LENS_SPECS = {
    "imx708":           {"focal_mm": 4.74, "pixel_um": 1.4},
    "imx708_noir":      {"focal_mm": 4.74, "pixel_um": 1.4},
    "imx708_wide":      {"focal_mm": 2.75, "pixel_um": 1.4},
    "imx708_wide_noir": {"focal_mm": 2.75, "pixel_um": 1.4},
}
MAX_HOLDOUT_ERROR = 0.15       # mean leave-one-out error above this fails validation

# BASIRA_DISTANCE_MODE:
#   auto   metres ONLY from a validated on-device check (python -m basira.tools.calibrate, tape
#          fit or --spec). Without one, direction and close-range warnings only. (default)
#   model  also the KITTI-trained model + lens data, which has never passed a check on the
#          glasses: an explicit, experimental opt-in. Still refused once an on-device check FAILED.
#   off    never metres.
DISTANCE_MODES = ("auto", "model", "off")
MIN_DISTANCE_M, MAX_DISTANCE_M = 0.5, 15.0

_cache = {"key": None, "value": None, "state": "missing"}


def distance_mode():
    return str(Config.DISTANCE_MODE).strip().lower()


@dataclass(frozen=True)
class CameraCalibration:
    focal_ratio: float           # focal length in pixels / frame height
    holdout_error: float         # mean relative leave-one-out error
    samples: tuple               # ((true distance m, box height / frame height, object height m), ...)
    camera: str = "unknown"
    frame_size: tuple = (0, 0)
    created: str = ""
    method: str = "fit"          # "fit" or "spec"
    scaler_crop: tuple = ()      # sensor area (x, y, w, h) the samples were taken with; () = unknown
    model: str = ""              # "name|format|input" the boxes came from; "" = unknown (old files)
    evidence: str = ""           # folder with the frames and boxes behind the samples
    consistent: bool = True      # samples agree with the pinhole model (tools/calibrate.py)

    @property
    def validated(self):
        if not self.consistent:
            return False
        if self.method == "spec":
            return len(self.samples) >= MIN_SPEC_CHECKS and 0 <= self.holdout_error <= MAX_HOLDOUT_ERROR
        return (len(self.samples) >= MIN_CALIBRATION_DISTANCES
                and 0 < self.holdout_error <= MAX_HOLDOUT_ERROR)

    def matches(self, optics):
        """False if the camera now runs with another sensor area than the one checked: the
        image is then magnified differently and the focal ratio is wrong."""
        if not self.scaler_crop or not optics or not optics.get("scaler_crop"):
            return True          # unknown on either side: nothing to compare
        return tuple(self.scaler_crop) == tuple(optics["scaler_crop"])


def spec_focal_ratio(optics):
    """Focal length in output pixels / frame height, from the lens datasheet and the sensor
    rows (ScalerCrop height) scaled into each frame. None if any input is unknown."""
    if not optics:
        return None
    lens = LENS_SPECS.get(str(optics.get("model", "")).lower())
    crop = optics.get("scaler_crop")
    if lens is None or not crop or crop[3] <= 0:
        return None
    return lens["focal_mm"] / (lens["pixel_um"] / 1000.0 * crop[3])


def field_of_view(optics):
    """(horizontal, vertical) degrees of the frames, or None. For reporting only."""
    import math
    ratio = spec_focal_ratio(optics)
    if ratio is None:
        return None
    w, h = optics.get("frame_size") or (4, 3)
    vertical = 2 * math.degrees(math.atan(0.5 / ratio))
    horizontal = 2 * math.degrees(math.atan(0.5 * (w / h) / ratio))
    return round(horizontal, 1), round(vertical, 1)


def check_spec_calibration(optics, samples, camera="unknown", frame_size=(0, 0)):
    """Spec focal ratio checked against tape-measured (distance m, box ratio, height m)
    samples. holdout_error is the mean relative error of the spec prediction (no fitting)."""
    ratio = spec_focal_ratio(optics)
    if ratio is None:
        raise ValueError("No lens data or sensor area for this camera; use the fit method.")
    samples = tuple(tuple(float(v) for v in s) for s in samples)
    if len(samples) < MIN_SPEC_CHECKS:
        raise ValueError("Need at least one measured distance to check the spec.")
    errors = [abs(h * ratio / b - d) / d for d, b, h in samples]
    return CameraCalibration(
        focal_ratio=ratio,
        holdout_error=sum(errors) / len(errors),
        samples=samples,
        camera=camera,
        frame_size=tuple(frame_size),
        created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        method="spec",
        scaler_crop=tuple(optics.get("scaler_crop") or ()),
    )


def _focal_ratio(sample):
    true_m, box_ratio, height_m = sample
    return true_m * box_ratio / height_m


def fit_calibration(samples, camera="unknown", frame_size=(0, 0), scaler_crop=()):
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
        scaler_crop=tuple(scaler_crop or ()),
    )


def save_calibration(calibration, path=None):
    path = path or Config.CALIBRATION_FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({**asdict(calibration), "validated": calibration.validated}, fh, indent=2)
    _cache["key"] = None
    return path


def load_calibration(path=None):
    """The validated calibration, or None. Malformed or unvalidated files count as no file.
    calibration_state() then says which: "validated", "failed", "unreadable", "missing", "off"."""
    if distance_mode() == "off":
        _cache["state"] = "off"
        return None
    path = path or Config.CALIBRATION_FILE
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        _cache["key"], _cache["value"], _cache["state"] = None, None, "missing"
        return None
    if key == _cache["key"]:
        return _cache["value"]
    value, state = None, "unreadable"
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
            method=str(data.get("method", "fit")),
            scaler_crop=tuple(data.get("scaler_crop") or ()),
            model=str(data.get("model", "")),
            evidence=str(data.get("evidence", "")),
            consistent=bool(data.get("consistent", True)),
        )
        if calibration.validated:
            value, state = calibration, "validated"
        else:
            state = "failed"
            print(f"[Distance] {path} failed validation "
                  f"(error {calibration.holdout_error:.0%}); not announcing metres")
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[Distance] Ignoring unreadable calibration {path}: {e}")
    _cache["key"], _cache["value"], _cache["state"] = key, value, state
    return value


def calibration_state(path=None):
    load_calibration(path)
    return _cache["state"]


def spoken_distance_model(path=None):
    """The trained model's classes that may be SPOKEN, or {}. Only with BASIRA_DISTANCE_MODE=model,
    and never after an on-device check failed or could not be read: on 2026-12-05 the Pi's tape
    check gave 127 % error and the glasses kept speaking these metres. load_distance_model()
    itself stays a plain loader (evaluation, diagnostics)."""
    if distance_mode() != "model":
        return {}
    state = calibration_state()
    if state in ("failed", "unreadable"):
        print(f"[Distance] On-device distance check {state}: trained-model metres stay off")
        return {}
    return load_distance_model(path)


def metres_status(calibration, model):
    """One line for diagnostics: where spoken metres come from, or why there are none."""
    if calibration is not None:
        return f"validated on-device check ({calibration.method}, error {calibration.holdout_error:.0%})"
    if model:
        return "UNVERIFIED trained model + lens data (BASIRA_DISTANCE_MODE=model)"
    mode, state = distance_mode(), _cache["state"]
    if mode == "off":
        return "off (BASIRA_DISTANCE_MODE=off)"
    if state in ("failed", "unreadable"):
        return f"none: the on-device distance check {state}; re-run python -m basira.tools.calibrate"
    return "none: no validated on-device distance check (python -m basira.tools.calibrate)"


_model_cache = {"key": None, "value": None}


def load_distance_model(path=None):
    """{label: effective box height in metres} for the classes that PASSED the held-out
    evaluation of scripts/models/train_distance_model.py (KITTI, laser-measured), or {}."""
    if distance_mode() == "off":
        return {}
    path = path or Config.DISTANCE_MODEL_FILE
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return {}
    if key == _model_cache["key"]:
        return _model_cache["value"]
    value = {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("kind") != "basira-distance-pinhole":
            raise ValueError(f"unknown model kind {data.get('kind')!r}")
        for label, entry in (data.get("classes") or {}).items():
            if entry.get("passed") is True and float(entry.get("b", 0)) == 1.0 and float(entry["a"]) > 0:
                value[label] = float(entry["a"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[Distance] Ignoring unreadable distance model {path}: {e}")
        value = {}
    _model_cache["key"], _model_cache["value"] = key, value
    return value


def model_distance(label, box_h_ratio, truncated, focal_ratio, model):
    """Metres from the trained effective height and the lens focal ratio, rounded to 0.5;
    None for classes without a passed model, cut-off boxes, or an unknown focal ratio."""
    height = model.get(label) if model else None
    if height is None or truncated or not focal_ratio or box_h_ratio <= 0:
        return None
    metres = height * focal_ratio / box_h_ratio
    metres = min(max(metres, MIN_DISTANCE_M), MAX_DISTANCE_M)
    return round(round(metres * 2) / 2, 1)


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
