"""
tools/calibrate.py — Let Basira announce metres for this camera, from measured data only.

Stop the service first (the camera serves one program): sudo systemctl stop basira

spec (recommended for the Raspberry Pi Camera Module 3):
    The focal ratio is CALCULATED from the lens datasheet and the sensor area libcamera reports
    for the running mode. A person of known height at one or more tape-measured distances only
    CHECKS it; metres are enabled if the mean error is at most 15%.

    python -m basira.tools.calibrate --spec --person-height 1.75 --distances 5 6 --camera-height 1.6

fit (any camera):
    Three or more tape-measured distances; the focal ratio is fitted to them and each one is
    checked against a ratio fitted on the others (mean error at most 15%).

    python -m basira.tools.calibrate --person-height 1.75 --distances 4.5 5.5 6.5

Measure from the camera lens to the person's toes. Head and feet must both be in view: with a
level head-mounted camera at about 1.6 m that is only possible beyond about 4.2 m (the tool
warns when --camera-height says a distance is too close).

Phase-1 corrections (audit 2026-12-16, distance section):
  * boxes come from runtime_predict(): the SAME squash-to-input preprocessing and the SAME model
    as the running service, and the model's identity is stored; the service refuses metres
    from a calibration made with another model;
  * a box must end at least --edge-margin (default 4 %) inside the top and bottom edges; YOLO
    boxes of a body cut by the frame often stop a few pixels short of the edge;
  * the samples must agree with the pinhole model (distance x box ratio constant); inconsistent
    samples are reported and cannot validate;
  * every run keeps its evidence: an annotated frame per distance, every accepted and rejected
    box with the reason, the optics, the model and the settings (RUNTIME_DIR/calibration_evidence).
"""

import argparse
import json
import math
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

from ..config import Config
from ..inference.detection import model_identity, runtime_predict
from ..perception.distance import (MAX_HOLDOUT_ERROR, check_spec_calibration, field_of_view,
                                   fit_calibration, save_calibration, spec_focal_ratio)

FRAMES_PER_DISTANCE = 15
EDGE_MARGIN = 0.04            # share of the frame height a whole-body box must stay inside
MAX_SPREAD = 0.15             # samples disagreeing with the pinhole model by more than this
MAX_FRAME_SPREAD = 0.10       # box ratios within one distance must agree to this (median abs dev)


def whole_body(box, frame_h, margin=EDGE_MARGIN):
    """(ok, reason) for a person box (x1, y1, x2, y2) in pixels."""
    if box[1] <= margin * frame_h:
        return False, f"head within {margin:.0%} of the top edge (cut off?)"
    if box[3] >= (1 - margin) * frame_h:
        return False, f"feet within {margin:.0%} of the bottom edge (cut off?)"
    return True, "whole body"


def pinhole_spread(samples):
    """Relative spread of distance x box ratio / height across samples (0 = perfectly pinhole).
    For one standing person the box ratio must scale as 1/distance whatever the focal length."""
    products = [d * b / h for d, b, h in samples]
    if len(products) < 2:
        return 0.0
    return (max(products) - min(products)) / statistics.median(products)


def closest_whole_body_distance(camera_height, vertical_fov_deg):
    """Nearest distance (m) at which the feet of a person standing on level ground are in view of
    a level camera at `camera_height` m."""
    return camera_height / math.tan(math.radians(vertical_fov_deg / 2))


class Evidence:
    """Writes what a calibration run saw, so a failed check can be diagnosed afterwards."""

    def __init__(self, root=None):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.dir = Path(root or Path(Config.RUNTIME_DIR) / "calibration_evidence") / stamp
        self.dir.mkdir(parents=True, exist_ok=True)
        self.record = {"created": stamp, "distances": []}

    def frame(self, name, frame, box=None, colour=(0, 200, 0), text=""):
        import cv2
        image = frame.copy()
        if box is not None:
            x1, y1, x2, y2 = (int(v) for v in box)
            cv2.rectangle(image, (x1, y1), (x2, y2), colour, 2)
        if text:
            cv2.putText(image, text, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, colour, 2)
        path = self.dir / name
        cv2.imwrite(str(path), image)
        return path.name

    def save(self, **fields):
        self.record.update(fields)
        (self.dir / "calibration_run.json").write_text(json.dumps(self.record, indent=2), encoding="utf-8")
        return self.dir


def measure_box_ratio(camera, models, frames=FRAMES_PER_DISTANCE, timeout=30.0, margin=EDGE_MARGIN,
                      evidence=None, label=""):
    """Median height of the largest whole-person box, as a fraction of frame height. Boxes come
    from runtime_predict (the service's preprocessing). Every frame's outcome is recorded."""
    ratios, last_id, rejected, log = [], -1, {}, []
    deadline = time.monotonic() + timeout
    saved_accept = saved_reject = None
    while len(ratios) < frames and time.monotonic() < deadline:
        frame, frame_id, _ = camera.get_latest(copy=False)
        if frame is None or frame_id == last_id:
            time.sleep(0.02)
            continue
        last_id = frame_id
        _, boxes = runtime_predict(models, frame, conf=Config.CONFIDENCE)
        people = [d for d in boxes if d.label == "person"]
        if not people:
            rejected["no person detected"] = rejected.get("no person detected", 0) + 1
            log.append({"frame_id": frame_id, "accepted": False, "reason": "no person detected"})
            continue
        det = max(people, key=lambda d: d.height)
        height = frame.shape[0]
        ok, reason = whole_body(det.bbox_xyxy, height, margin)
        entry = {"frame_id": frame_id, "box": [round(float(v), 1) for v in det.bbox_xyxy],
                 "confidence": round(float(det.confidence), 3), "box_ratio": round(det.height / height, 4),
                 "accepted": ok, "reason": reason}
        log.append(entry)
        if ok:
            ratios.append(det.height / height)
            if evidence is not None and saved_accept is None:
                saved_accept = evidence.frame(f"{label}_accepted.jpg", frame, det.bbox_xyxy, (0, 200, 0),
                                              f"{label}: ratio {det.height / height:.3f}")
        else:
            rejected[reason] = rejected.get(reason, 0) + 1
            if evidence is not None and saved_reject is None:
                saved_reject = evidence.frame(f"{label}_rejected.jpg", frame, det.bbox_xyxy, (0, 0, 230), reason)
    summary = {"label": label, "accepted": len(ratios), "rejected": rejected, "frames": log,
               "evidence_frames": [p for p in (saved_accept, saved_reject) if p]}
    if len(ratios) < frames // 2:
        why = "; ".join(f"{n} x {r}" for r, n in rejected.items()) or "no frames"
        return None, summary, f"Could not measure a whole person ({why}). Check the framing."
    median = statistics.median(ratios)
    spread = statistics.median(abs(r - median) for r in ratios) / median
    summary.update(median_ratio=round(median, 4), frame_spread=round(spread, 4))
    if spread > MAX_FRAME_SPREAD:
        return None, summary, f"The box size jumped between frames ({spread:.0%}); keep still and retry."
    return median, summary, ""


def wait_for_camera(camera, timeout=20.0):
    deadline = time.monotonic() + timeout
    while camera.get_latest(copy=False)[0] is None:
        if time.monotonic() > deadline or getattr(camera, "fatal", False):
            raise SystemExit(f"No picture from the camera: {getattr(camera, 'last_error', '')}")
        time.sleep(0.05)


def main():
    from ..camera.sources import create_camera
    from ..inference.model_manager import ModelManager

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--person-height", type=float, required=True, help="metres")
    parser.add_argument("--distances", type=float, nargs="+", required=True, help="measured metres")
    parser.add_argument("--spec", action="store_true",
                        help="calculate the focal ratio from the lens data; the distances only check it")
    parser.add_argument("--camera-name", default=Config.CAMERA_BACKEND)
    parser.add_argument("--camera-height", type=float, default=None,
                        help="lens height above the floor, metres: warns when the feet cannot be in view")
    parser.add_argument("--edge-margin", type=float, default=EDGE_MARGIN,
                        help="share of the frame height a whole-body box must stay inside (default 0.04)")
    args = parser.parse_args()
    if not args.spec and len(args.distances) < 3:
        parser.error("use at least three distances (or --spec), or the result cannot be validated")

    camera = create_camera()
    models = ModelManager(input_size=Config.INPUT_SIZE, device=Config.DEVICE, threads=Config.INFERENCE_THREADS)
    models.load(Config.MODEL_PATH, Config.MODEL_BACKEND)
    evidence = Evidence()
    identity = model_identity(models)
    print(f"Model: {identity} (the service must run this same model; it refuses metres otherwise)")
    print(f"Evidence: {evidence.dir}")
    camera.start()
    samples, frame_size, optics = [], (0, 0), None
    try:
        wait_for_camera(camera)
        optics = getattr(camera, "optics", None)
        ratio = spec_focal_ratio(optics)
        print(f"\nCamera ready: {optics or 'no optical data from this camera'}")
        fov = field_of_view(optics) if ratio is not None else None
        if fov:
            print(f"Lens data: focal ratio {ratio:.3f}, view {fov[0]} x {fov[1]} degrees")
            if args.camera_height:
                nearest = closest_whole_body_distance(args.camera_height, fov[1])
                too_close = [d for d in args.distances if d < nearest]
                print(f"With the lens {args.camera_height:g} m up and level, feet are in view from "
                      f"{nearest:.1f} m.")
                if too_close:
                    print(f"WARNING: {', '.join(f'{d:g}' for d in too_close)} m is too close for a whole "
                          "body: those samples will be rejected or cut off.")
        if args.spec and ratio is None:
            raise SystemExit("No lens data or sensor area for this camera: use the fit method "
                             "(three or more distances, without --spec).")
        for distance in args.distances:
            input(f"\n>>> Person standing {distance:g} m from the lens, whole body in view, "
                  f"standing still. Press Enter... ")
            print("    Measuring (up to 30 s, keep still)...", flush=True)
            box, summary, problem = measure_box_ratio(camera, models, margin=args.edge_margin,
                                                      evidence=evidence, label=f"{distance:g}m")
            summary["distance_m"] = distance
            evidence.record["distances"].append(summary)
            if box is None:
                evidence.save(outcome="aborted", reason=problem, model=identity, optics=optics)
                raise SystemExit(f"{problem} Evidence: {evidence.dir}")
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
    spread = pinhole_spread(samples)
    if args.spec:
        calibration = check_spec_calibration(optics, samples, args.camera_name, frame_size)
        print(f"\nSpec focal ratio {calibration.focal_ratio:.3f}, mean error against the tape "
              f"{calibration.holdout_error:.1%} (limit {MAX_HOLDOUT_ERROR:.0%})")
    else:
        calibration = fit_calibration(samples, args.camera_name, frame_size, crop)
        print(f"\nFocal ratio {calibration.focal_ratio:.3f}, "
              f"leave-one-out error {calibration.holdout_error:.1%} (limit {MAX_HOLDOUT_ERROR:.0%})")
    from dataclasses import replace
    calibration = replace(calibration, model=identity, evidence=str(evidence.dir))
    if len(samples) >= 2 and spread > MAX_SPREAD:
        print(f"INCONSISTENT SAMPLES: distance x box ratio differs by {spread:.0%} between distances "
              f"(limit {MAX_SPREAD:.0%}). A box was probably not the whole person, or a distance is wrong. "
              "Not validated.")
        calibration = replace(calibration, consistent=False)
    evidence.save(outcome="validated" if calibration.validated else "not validated", model=identity,
                  optics=optics, pinhole_spread=round(spread, 4), samples=samples,
                  focal_ratio=calibration.focal_ratio, holdout_error=calibration.holdout_error,
                  method=calibration.method, edge_margin=args.edge_margin,
                  preprocessing=f"squash to {Config.INPUT_SIZE}x{Config.INPUT_SIZE} (runtime_predict)")
    path = save_calibration(calibration)
    if calibration.validated:
        print(f"Saved to {path}. Basira will announce metres after: sudo systemctl start basira")
    else:
        print(f"Saved to {path} but NOT validated. Basira will keep speaking direction only.")
    print(f"Evidence kept in {evidence.dir}")


if __name__ == "__main__":
    main()
