"""
tools/calibrate.py — Let Basira announce metres for this camera, from measured data only.

Stop the service first (the camera serves one program): sudo systemctl stop basira

spec (recommended for the Raspberry Pi Camera Module 3):
    The focal ratio is CALCULATED from the lens datasheet and the sensor area libcamera reports
    for the running mode. A person of known height at one or more tape-measured distances only
    CHECKS it; metres are enabled if the mean error is at most 15%.

    python -m basira.tools.calibrate --spec --person-height 1.75 --distances 3

fit (any camera):
    Three or more tape-measured distances; the focal ratio is fitted to them and each one is
    checked against a ratio fitted on the others (mean error at most 15%).

    python -m basira.tools.calibrate --person-height 1.75 --distances 2.5 3.5 4.5

Measure from the camera lens to the person's toes. Head and feet must both be in view.
"""

import argparse
import statistics
import time

from ..config import Config
from ..camera.sources import create_camera
from ..inference.model_manager import ModelManager
from ..perception.distance import (MAX_HOLDOUT_ERROR, check_spec_calibration, field_of_view,
                                   fit_calibration, save_calibration, spec_focal_ratio)

FRAMES_PER_DISTANCE = 15


def measure_box_ratio(camera, models, frames=FRAMES_PER_DISTANCE, timeout=30.0):
    """Median height of the largest whole-person box, as a fraction of frame height."""
    ratios, last_id, cut_off = [], -1, 0
    deadline = time.monotonic() + timeout
    while len(ratios) < frames and time.monotonic() < deadline:
        frame, frame_id, _ = camera.get_latest(copy=False)
        if frame is None or frame_id == last_id:
            time.sleep(0.02)
            continue
        last_id = frame_id
        people = [d for d in models.predict(frame, conf=0.4).detections if d.label == "person"]
        if not people:
            continue
        box = max(people, key=lambda d: d.height)
        height = frame.shape[0]
        if box.bbox_xyxy[1] > 0.01 * height and box.bbox_xyxy[3] < 0.99 * height:
            ratios.append(box.height / height)     # head and feet both in view
        else:
            cut_off += 1
    if len(ratios) < frames // 2:
        why = ("the person was cut off at the top or bottom of the picture" if cut_off
               else "no person was detected")
        raise SystemExit(f"Could not measure a whole person: {why}. Check the framing and try again.")
    return statistics.median(ratios)


def wait_for_camera(camera, timeout=20.0):
    deadline = time.monotonic() + timeout
    while camera.get_latest(copy=False)[0] is None:
        if time.monotonic() > deadline or getattr(camera, "fatal", False):
            raise SystemExit(f"No picture from the camera: {getattr(camera, 'last_error', '')}")
        time.sleep(0.05)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--person-height", type=float, required=True, help="metres")
    parser.add_argument("--distances", type=float, nargs="+", required=True, help="measured metres")
    parser.add_argument("--spec", action="store_true",
                        help="calculate the focal ratio from the lens data; the distances only check it")
    parser.add_argument("--camera-name", default=Config.CAMERA_BACKEND)
    args = parser.parse_args()
    if not args.spec and len(args.distances) < 3:
        parser.error("use at least three distances (or --spec), or the result cannot be validated")

    camera = create_camera()
    models = ModelManager(input_size=Config.INPUT_SIZE, device=Config.DEVICE, threads=Config.INFERENCE_THREADS)
    models.load(Config.MODEL_PATH, Config.MODEL_BACKEND)
    camera.start()
    samples, frame_size = [], (0, 0)
    try:
        wait_for_camera(camera)
        optics = getattr(camera, "optics", None)
        ratio = spec_focal_ratio(optics)
        print(f"\nCamera ready: {optics or 'no optical data from this camera'}")
        if ratio is not None:
            h, v = field_of_view(optics)
            print(f"Lens data: focal ratio {ratio:.3f}, view {h} x {v} degrees")
        if args.spec and ratio is None:
            raise SystemExit("No lens data or sensor area for this camera: use the fit method "
                             "(three or more distances, without --spec).")
        for distance in args.distances:
            input(f"\n>>> Person standing {distance:g} m from the lens, whole body in view, "
                  f"standing still. Press Enter... ")
            print("    Measuring (up to 30 s, keep still)...", flush=True)
            box = measure_box_ratio(camera, models)
            samples.append((distance, box, args.person_height))
            frame = camera.get_frame()
            frame_size = (frame.shape[1], frame.shape[0])
            line = f"    {distance:g} m -> box is {box:.3f} of the frame height"
            if ratio is not None:
                line += f"; lens data says {args.person_height * ratio / box:.2f} m"
            print(line)
    finally:
        camera.stop()

    crop = (optics or {}).get("scaler_crop") or ()
    if args.spec:
        calibration = check_spec_calibration(optics, samples, args.camera_name, frame_size)
        print(f"\nSpec focal ratio {calibration.focal_ratio:.3f}, mean error against the tape "
              f"{calibration.holdout_error:.1%} (limit {MAX_HOLDOUT_ERROR:.0%})")
    else:
        calibration = fit_calibration(samples, args.camera_name, frame_size, crop)
        print(f"\nFocal ratio {calibration.focal_ratio:.3f}, "
              f"leave-one-out error {calibration.holdout_error:.1%} (limit {MAX_HOLDOUT_ERROR:.0%})")
    path = save_calibration(calibration)
    if calibration.validated:
        print(f"Saved to {path}. Basira will announce metres after: sudo systemctl start basira")
    else:
        print(f"Saved to {path} but NOT validated. Basira will keep speaking direction only.")


if __name__ == "__main__":
    main()
