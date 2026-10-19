"""
tools/calibrate.py — Measure FOCAL_LENGTH (object distances) and DEPTH_SCALE (obstacle
warnings) with the camera Basira actually uses (Config.FRAME_SOURCE, or --source).

Focal length — stand someone of known height (default 170 cm) at a known distance
(default 2 m), fully in view:
    python -m basira.tools.calibrate                      click head and feet (needs a screen)
    python -m basira.tools.calibrate --auto               YOLO measures the person (headless Pi)
    python -m basira.tools.calibrate --box-px 340         a pixel height you measured yourself
Depth scale — wear the glasses, look straight at a wall or closed door that far away
(default 1.5 m) and keep still while it averages a few frames:
    python -m basira.tools.calibrate depth 1.5
Add --save to store the result in Config.CALIBRATION_PATH (loaded at start-up); without
it the value is only printed. --source picamera|mjpeg and --url pick another camera.

Inputs and results are checked against sane ranges; nothing invalid is ever saved.
Even calibrated, distances from one camera are estimates (about +-20 %), and Basira says
"about" when it gives them on request.
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime

import numpy as np

from ..config import Config, valid_calibration

DEFAULT_FOCAL_DIST_M = 2.0
DEFAULT_DEPTH_DIST_M = 1.5
DIST_RANGE_M   = (0.3, 15.0)
HEIGHT_RANGE   = (30, 250)     # cm
MIN_BOX_PX     = 20
MAX_DEPTH_SPREAD = 1.5         # max/min of the per-frame scales: more = the camera moved


class CalibrationError(ValueError):
    """An input or measurement that must not become a calibration value."""


# ── Validation (pure; tested without a camera) ────────

def check_distance(dist_m):
    lo, hi = DIST_RANGE_M
    if not (np.isfinite(dist_m) and lo <= dist_m <= hi):
        raise CalibrationError(f"distance must be {lo}-{hi} m, got {dist_m}")
    return float(dist_m)


def focal_from_box(box_px, dist_m, height_cm, frame_h=None):
    """FOCAL_LENGTH (px) from the pixel height of a person/object of known size at a known distance."""
    check_distance(dist_m)
    lo, hi = HEIGHT_RANGE
    if not (np.isfinite(height_cm) and lo <= height_cm <= hi):
        raise CalibrationError(f"height must be {lo}-{hi} cm, got {height_cm}")
    if not (np.isfinite(box_px) and box_px >= MIN_BOX_PX):
        raise CalibrationError(f"measured height {box_px} px is too small (min {MIN_BOX_PX} px): come closer")
    if frame_h and box_px >= frame_h:
        raise CalibrationError(f"measured height {box_px} px fills the frame ({frame_h} px): "
                               "the whole person must be in view")
    focal = round(box_px * dist_m * 100 / height_cm)
    if not valid_calibration("FOCAL_LENGTH", focal):
        raise CalibrationError(f"FOCAL_LENGTH {focal} is outside {Config.CALIBRATION_LIMITS['FOCAL_LENGTH']}")
    return focal


def depth_scale_from_samples(scales):
    """DEPTH_SCALE from per-frame scales; rejects too few, invalid or inconsistent samples."""
    scales = [float(s) for s in scales]
    if len(scales) < 3:
        raise CalibrationError(f"need at least 3 frames, got {len(scales)}")
    if not all(np.isfinite(s) and s > 0 for s in scales):
        raise CalibrationError("depth gave no usable value (is the wall in the middle of the view?)")
    if max(scales) / min(scales) > MAX_DEPTH_SPREAD:
        raise CalibrationError("frames disagree too much: keep the camera still and try again")
    scale = round(float(np.median(scales)))
    if not valid_calibration("DEPTH_SCALE", scale):
        raise CalibrationError(f"DEPTH_SCALE {scale} is outside {Config.CALIBRATION_LIMITS['DEPTH_SCALE']}")
    return scale


def save_calibration(values, path=None):
    """Merge validated values into the calibration file atomically (temp file + rename)."""
    path = path or Config.CALIBRATION_PATH
    for key, value in values.items():
        if key not in Config.CALIBRATION_LIMITS or not valid_calibration(key, value):
            raise CalibrationError(f"refusing to save {key}={value!r}")
    data = {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        pass                              # missing or unreadable: start a new file
    data = {k: v for k, v in data.items() if k not in Config.CALIBRATION_LIMITS or valid_calibration(k, v)}
    data.update(values)
    data["updated"] = datetime.now().isoformat(timespec="seconds")
    data["frame_source"] = Config.FRAME_SOURCE
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return path


# ── Camera (the same frame sources Basira runs with) ──

def open_camera(source=None, url=None):
    """A frame source from basira.camera, as the app builds it, for --source / --url."""
    from ..camera import make_frame_source
    if source:
        Config.FRAME_SOURCE = source
    if url:
        Config.STREAM_URL = url
    return make_frame_source()


def grab_frames(camera, count=1, timeout=15.0, interval=0.2, clock=time.monotonic, sleep=time.sleep):
    """Start the camera, collect `count` distinct frames (interval s apart), stop it."""
    camera.start()
    frames, last_id, next_at = [], -1, 0.0
    deadline = clock() + timeout
    try:
        while len(frames) < count:
            now = clock()
            if now >= deadline:
                break
            # Do not consume and discard a distinct frame while waiting for the
            # sampling interval.  Real sources retain their latest frame, but a
            # finite/mock source advances on every read.
            if now < next_at:
                sleep(min(0.05, next_at - now))
                continue
            frame, frame_id = camera.get_frame_with_id()
            if frame is not None and frame_id != last_id:
                frames.append(frame)
                last_id, next_at = frame_id, clock() + interval
            else:
                sleep(0.05)
    finally:
        camera.stop()
    return frames


def _camera_name():
    return "Pi camera" if Config.FRAME_SOURCE == "picamera" else Config.STREAM_URL


# ── Measuring ─────────────────────────────────────────

def yolo_person_height(frame):
    """Pixel height of the tallest person YOLO finds in a full-resolution frame, or None."""
    from ultralytics import YOLO
    model = getattr(yolo_person_height, "_model", None) or YOLO(Config.MODEL_PATH)
    yolo_person_height._model = model
    result = model(frame, verbose=False)[0]
    heights = [float(b[3] - b[1]) for b, c in zip(result.boxes.xyxy, result.boxes.cls)
               if result.names[int(c)] == "person"]
    return max(heights) if heights else None


def click_person_height(frame):
    """Let the user click head and feet in a window; pixel height, or None."""
    import cv2
    points = []

    def click(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN and len(points) < 2:
            points.append(y)
            cv2.circle(frame, (x, y), 5, (0, 255, 0), -1)
            cv2.imshow("Calibrate", frame)

    try:
        cv2.imshow("Calibrate", frame)
    except cv2.error:
        raise CalibrationError("no screen for clicking: use --auto or --box-px") from None
    cv2.setMouseCallback("Calibrate", click)
    print("Click the TOP of the head, then the BOTTOM of the feet. Press any key when done.")
    cv2.waitKey(0)
    cv2.destroyAllWindows()
    return abs(points[1] - points[0]) if len(points) == 2 else None


def calibrate_focal(args, camera_factory=open_camera, measure=None):
    dist = check_distance(args.distance or DEFAULT_FOCAL_DIST_M)
    if args.box_px is not None:
        return focal_from_box(args.box_px, dist, args.height_cm)
    samples = args.samples if args.auto else 1
    print(f"Stand {dist:g} m from the camera ({_camera_name()}), fully in view.")
    frames = grab_frames(camera_factory(args.source, args.url), samples, timeout=args.timeout)
    if not frames:
        raise CalibrationError(f"no frame from {_camera_name()}")
    measure = measure or (yolo_person_height if args.auto else click_person_height)
    heights = [h for h in (measure(f) for f in frames) if h]
    if not heights:
        raise CalibrationError("no person measured: stand fully in view and try again")
    box_px = float(np.median(heights))
    print(f"Measured height: {box_px:.0f} px" + (f" (median of {len(heights)} frames)" if len(heights) > 1 else ""))
    return focal_from_box(box_px, dist, args.height_cm, frames[0].shape[0])


def calibrate_depth(args, camera_factory=open_camera, estimator=None):
    from ..vision.geometry import zone_distances
    dist = check_distance(args.distance or DEFAULT_DEPTH_DIST_M)
    if estimator is None:
        from ..vision.obstacles import DepthEstimator
        if not DepthEstimator.available():
            raise CalibrationError("depth model missing: python scripts/download_models.py")
        estimator = DepthEstimator()
    print(f"Look straight at a wall {dist:g} m away and keep still ({_camera_name()})...")
    frames = grab_frames(camera_factory(args.source, args.url), args.samples, timeout=args.timeout)
    if len(frames) < args.samples:
        raise CalibrationError(f"got {len(frames)} of {args.samples} frames from {_camera_name()}")
    # zone_distances with scale 1 gives 1 / MiDaS value for the middle third
    scales = [dist / zone_distances(estimator.infer(f), 1.0)[1] for f in frames]
    print(f"Per-frame scales: {[round(s) for s in scales]}")
    return depth_scale_from_samples(scales)


# ── CLI ───────────────────────────────────────────────

def build_parser():
    p = argparse.ArgumentParser(
        prog="python -m basira.tools.calibrate",
        description="Calibrate distance estimates for the camera Basira uses. "
                    "Without --save the result is only printed.")
    p.add_argument("mode", nargs="?", choices=("focal", "depth"), default="focal",
                   help="focal: FOCAL_LENGTH from a person of known height (default); "
                        "depth: DEPTH_SCALE from a wall at a known distance")
    p.add_argument("distance", nargs="?", type=float,
                   help=f"metres to the person / wall (default {DEFAULT_FOCAL_DIST_M} focal, "
                        f"{DEFAULT_DEPTH_DIST_M} depth)")
    p.add_argument("--height-cm", type=float, default=170, help="real height of the person (focal)")
    p.add_argument("--box-px", type=float, help="measured pixel height: skips the camera (focal)")
    p.add_argument("--auto", action="store_true", help="measure the person with YOLO, no clicking (focal)")
    p.add_argument("--samples", type=int, default=5, help="frames to average (depth, --auto)")
    p.add_argument("--source", choices=("mjpeg", "picamera"),
                   help=f"camera to use (default: Config.FRAME_SOURCE = {Config.FRAME_SOURCE!r})")
    p.add_argument("--url", help="MJPEG stream URL (default: Config.STREAM_URL)")
    p.add_argument("--timeout", type=float, default=15.0, help="seconds to wait for camera frames")
    p.add_argument("--save", action="store_true", help=f"store the result in {Config.CALIBRATION_PATH}")
    return p


def main(argv=None, camera_factory=open_camera, **measurers):
    args = build_parser().parse_args(argv)     # --help exits here, before any camera is opened
    if args.source:                            # also names the camera in messages and the saved file
        Config.FRAME_SOURCE = args.source
    if args.url:
        Config.STREAM_URL = args.url
    key = "DEPTH_SCALE" if args.mode == "depth" else "FOCAL_LENGTH"
    try:
        if args.samples < 1:
            raise CalibrationError("--samples must be at least 1")
        if args.mode == "depth":
            value = calibrate_depth(args, camera_factory, measurers.get("estimator"))
        else:
            value = calibrate_focal(args, camera_factory, measurers.get("measure"))
    except CalibrationError as e:
        print(f"Calibration failed: {e}. Nothing was saved.")
        return 1
    print(f"\n{key} = {value}   (currently {getattr(Config, key)})")
    if args.save:
        print(f"Saved to {save_calibration({key: value})} — used from the next start.")
    else:
        print(f"Run again with --save to store it, or copy into config.py: {key} = {value}")
    if key == "FOCAL_LENGTH":
        print("Distances stay estimates (about +-20 %): Basira says \"about\" when it gives them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
