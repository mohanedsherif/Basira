"""
tools/calibrate.py — Measure this camera's focal length so Basira may announce metres.

Stand a person of known height at three or more distances you have measured with a tape.
Each distance is measured from YOLO's own person box, the same number the detector uses.
Every measurement is checked against a focal length fitted on the others; if the mean error
is above 15% the calibration is rejected and Basira keeps speaking direction only.

    python -m basira.tools.calibrate --person-height 1.70 --distances 1.5 2.5 4.0
"""

import argparse
import statistics
import time

from ..config import Config
from ..camera.sources import create_camera
from ..inference.model_manager import ModelManager
from ..perception.distance import MAX_HOLDOUT_ERROR, fit_calibration, save_calibration

FRAMES_PER_DISTANCE = 15


def measure_box_ratio(camera, models, frames=FRAMES_PER_DISTANCE, timeout=30.0):
    """Median height of the largest person box, as a fraction of frame height."""
    ratios, last_id = [], -1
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
    if len(ratios) < frames // 2:
        raise SystemExit("Could not see a whole person; check the framing and try again.")
    return statistics.median(ratios)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--person-height", type=float, required=True, help="metres")
    parser.add_argument("--distances", type=float, nargs="+", required=True, help="measured metres")
    parser.add_argument("--camera-name", default=Config.CAMERA_BACKEND)
    args = parser.parse_args()
    if len(args.distances) < 3:
        parser.error("use at least three distances, or the result cannot be validated")

    camera = create_camera()
    models = ModelManager(input_size=Config.INPUT_SIZE, device=Config.DEVICE, threads=Config.INFERENCE_THREADS)
    models.load(Config.MODEL_PATH, Config.MODEL_BACKEND)
    camera.start()
    samples, frame_size = [], (0, 0)
    try:
        for distance in args.distances:
            input(f"Person standing {distance} m away, whole body in view? Press Enter...")
            ratio = measure_box_ratio(camera, models)
            samples.append((distance, ratio, args.person_height))
            frame = camera.get_frame()
            frame_size = (frame.shape[1], frame.shape[0])
            print(f"  {distance} m -> box is {ratio:.3f} of the frame height")
    finally:
        camera.stop()

    calibration = fit_calibration(samples, args.camera_name, frame_size)
    print(f"Focal ratio {calibration.focal_ratio:.3f}, "
          f"leave-one-out error {calibration.holdout_error:.1%} (limit {MAX_HOLDOUT_ERROR:.0%})")
    path = save_calibration(calibration)
    if calibration.validated:
        print(f"Saved to {path}. Basira will announce metres.")
    else:
        print(f"Saved to {path} but NOT validated. Basira will keep speaking direction only.")


if __name__ == "__main__":
    main()
