"""
Check the configured camera for real: frames arrive, the rate is sane, nothing is frozen.

Saves one frame as camera_check.jpg. Hold a red object in front of the lens and open it:
if red looks blue, the channel order is wrong and detection accuracy will suffer.

    python scripts/deploy/camera_check.py --seconds 5 --out .
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--out", default=".")
    args = ap.parse_args()

    import cv2
    import numpy as np

    from basira.camera.sources import create_camera

    camera = create_camera()
    camera.start()
    try:
        deadline = time.monotonic() + 20
        while camera.get_latest(copy=False)[0] is None:
            if time.monotonic() > deadline or getattr(camera, "fatal", False):
                raise SystemExit(f"No frame from the camera: {camera.last_error}")
            time.sleep(0.05)
        _, first_id, _ = camera.get_latest(copy=False)
        time.sleep(args.seconds)
        frame, last_id, _ = camera.get_latest()
    finally:
        camera.stop()

    fps = (last_id - first_id) / args.seconds
    means = frame.reshape(-1, 3).mean(axis=0)
    print(f"frames: {last_id - first_id} in {args.seconds:g}s = {fps:.1f} FPS, shape {frame.shape}")
    print(f"channel means B {means[0]:.0f}  G {means[1]:.0f}  R {means[2]:.0f}, brightness std {frame.std():.1f}")
    out = Path(args.out) / "camera_check.jpg"
    cv2.imwrite(str(out), frame)
    print(f"saved {out}")
    if fps < 5:
        raise SystemExit("Frame rate is far too low.")
    if float(np.std(frame)) < 2:
        raise SystemExit("The frame is blank: check the lens cover and the ribbon cable.")


if __name__ == "__main__":
    main()
