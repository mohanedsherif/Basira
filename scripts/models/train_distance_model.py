"""
Train Basira's distance model on real, laser-measured data (KITTI 3D object benchmark).

KITTI: 7,481 street photos (Karlsruhe, 2011) in which every car, truck and pedestrian has a 2D
box drawn by people and a 3D position measured with a Velodyne laser scanner. The model learns,
per class, the effective height H of an object's 2D box (pinhole camera model):

    depth_m = H / (box_height_px / focal_px)

One learned number per class keeps the model physically exact at short range, where KITTI has
almost no people (its pedestrians start at about 5 m: closer ones are usually cut off).

Box height is divided by the camera's focal length in pixels, so the model does not depend on
KITTI's camera: on the glasses the focal length comes from the lens data (perception/distance.py).

Evaluation is honest about leakage: KITTI photos come from a few drives on 5 recording days,
and neighbouring frames are near copies. Whole recording days (told apart by their camera
calibration) are held out, never random photos.

    python scripts/models/train_distance_model.py --labels data_object_label_2.zip \
        --calib data_object_calib.zip --out models/distance/distance_model.json

Licence of the data: CC BY-NC-SA 3.0 (non-commercial). Get the two zips (labels 5.6 MB, calib
27 MB) from https://s3.eu-central-1.amazonaws.com/avg-kitti/<name>.zip
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# KITTI class -> Basira (YOLO/COCO) label. Van, Cyclist, Person_sitting, Tram, Misc are left out:
# their boxes do not mean what YOLO's box for the same label means (a cyclist box includes the
# rider, YOLO's bicycle box does not; a sitting person is shorter than a standing one).
CLASS_MAP = {"Pedestrian": "person", "Car": "car", "Truck": "truck"}
MAX_TRUNCATION = 0.15        # Basira drops boxes cut off by the frame edge as well
MAX_OCCLUSION = 1            # 0 fully visible, 1 partly occluded
MIN_BOX_PX = 25              # KITTI's own "moderate" difficulty limit
PASS_MEDIAN_ERROR = 0.15     # held-out median relative error must be at most this ...
PASS_WITHIN_25 = 0.80        # ... and this share of held-out objects within 25 %
BINS = ((0, 5), (5, 10), (10, 20), (20, 40), (40, 1e9))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_focal(calib_text):
    """fy of the left colour camera (P2) and a key telling the recording days apart."""
    for line in calib_text.splitlines():
        if line.startswith("P2:"):
            p = [float(v) for v in line.split()[1:]]
            return p[5], f"{p[0]:.4f}/{p[2]:.4f}/{p[6]:.4f}"
    raise ValueError("no P2 line")


def load_samples(labels_zip, calib_zip):
    samples, skipped = [], defaultdict(int)
    with zipfile.ZipFile(labels_zip) as lz, zipfile.ZipFile(calib_zip) as cz:
        names = sorted(n for n in lz.namelist() if n.endswith(".txt"))
        for name in names:
            image_id = Path(name).stem
            fy, day = read_focal(cz.read(f"training/calib/{image_id}.txt").decode())
            for line in lz.read(name).decode().splitlines():
                f = line.split()
                if not f or f[0] not in CLASS_MAP:
                    skipped[f[0] if f else "empty"] += 1
                    continue
                trunc, occl = float(f[1]), int(f[2])
                y1, y2 = float(f[5]), float(f[7])
                x, z = float(f[11]), float(f[13])
                box_h = y2 - y1
                if trunc > MAX_TRUNCATION or occl > MAX_OCCLUSION or box_h < MIN_BOX_PX:
                    skipped["filtered (truncated/occluded/small)"] += 1
                    continue
                # Depth along the optical axis: what a box height measures (pinhole).
                samples.append({"label": CLASS_MAP[f[0]], "hn": box_h / fy,
                                "dist": z, "day": day, "image": image_id})
    return samples, dict(skipped)


def fit_power_law(rows):
    """Effective box height H: the median of depth * normalised box height (robust to the
    few badly drawn boxes). Fixed exponent 1 = the pinhole model."""
    return {"a": statistics.median(r["dist"] * r["hn"] for r in rows), "b": 1.0}


def predict(params, hn):
    return params["a"] * hn ** (-params["b"])


def score(params, rows):
    errors = [abs(predict(params, r["hn"]) - r["dist"]) / r["dist"] for r in rows]
    if not errors:
        return None
    errors.sort()
    out = {"objects": len(errors),
           "median_error": round(statistics.median(errors), 4),
           "mean_error": round(statistics.fmean(errors), 4),
           "p90_error": round(errors[int(0.9 * (len(errors) - 1))], 4),
           "within_15pct": round(sum(e <= 0.15 for e in errors) / len(errors), 4),
           "within_25pct": round(sum(e <= 0.25 for e in errors) / len(errors), 4)}
    by_bin = {}
    for lo, hi in BINS:
        e = [abs(predict(params, r["hn"]) - r["dist"]) / r["dist"] for r in rows if lo <= r["dist"] < hi]
        if e:
            by_bin[f"{lo}-{hi if hi < 1e9 else 'inf'} m"] = {
                "objects": len(e), "median_error": round(statistics.median(e), 4)}
    out["by_distance"] = by_bin
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--labels", required=True, help="data_object_label_2.zip")
    ap.add_argument("--calib", required=True, help="data_object_calib.zip")
    ap.add_argument("--out", default="models/distance/distance_model.json")
    args = ap.parse_args()

    samples, skipped = load_samples(args.labels, args.calib)
    days = sorted({s["day"] for s in samples})
    print(f"{len(samples)} usable objects from {len({s['image'] for s in samples})} photos, "
          f"{len(days)} recording days (by camera calibration)")

    classes, report_ok = {}, True
    for label in sorted(set(CLASS_MAP.values())):
        rows = [s for s in samples if s["label"] == label]
        # Leave-one-day-out: every object is predicted by a model that never saw its day.
        held_out = []
        for day in days:
            train = [r for r in rows if r["day"] != day]
            test = [r for r in rows if r["day"] == day]
            if len(train) < 50 or not test:
                continue
            p = fit_power_law(train)
            held_out += [{**r, "pred": predict(p, r["hn"])} for r in test]
        errors = sorted(abs(r["pred"] - r["dist"]) / r["dist"] for r in held_out)
        final = fit_power_law(rows)
        cv = {"objects": len(errors),
              "median_error": round(statistics.median(errors), 4),
              "p90_error": round(errors[int(0.9 * (len(errors) - 1))], 4),
              "within_15pct": round(sum(e <= 0.15 for e in errors) / len(errors), 4),
              "within_25pct": round(sum(e <= 0.25 for e in errors) / len(errors), 4)}
        passed = cv["median_error"] <= PASS_MEDIAN_ERROR and cv["within_25pct"] >= PASS_WITHIN_25
        report_ok &= passed
        classes[label] = {**{k: round(v, 6) for k, v in final.items()},
                          "train_objects": len(rows), "held_out_days": cv,
                          "fit_on_all": score(final, rows), "passed": passed,
                          "distance_range_m": [round(min(r["dist"] for r in rows), 1),
                                               round(max(r["dist"] for r in rows), 1)]}
        print(f"  {label:7s} n={len(rows):6d}  held-out-day median error {cv['median_error']:.1%}, "
              f"within 15% {cv['within_15pct']:.0%}, within 25% {cv['within_25pct']:.0%}, "
              f"p90 {cv['p90_error']:.1%}  -> {'PASS' if passed else 'FAIL'}")

    model = {
        "kind": "basira-distance-pinhole",
        "formula": "depth_m = a * (box_height_px / focal_px) ** (-b), b = 1; a = effective height (m)",
        "classes": classes,
        "pass_rule": {"median_error_max": PASS_MEDIAN_ERROR, "within_25pct_min": PASS_WITHIN_25,
                      "evaluation": "leave-one-recording-day-out on KITTI training labels"},
        "filters": {"max_truncation": MAX_TRUNCATION, "max_occlusion": MAX_OCCLUSION,
                    "min_box_px": MIN_BOX_PX, "class_map": CLASS_MAP},
        "data": {"name": "KITTI 3D object detection benchmark (training labels + calibration)",
                 "licence": "CC BY-NC-SA 3.0", "distance": "z (depth) of the laser-measured 3D centre",
                 "labels_sha256": sha256(args.labels), "calib_sha256": sha256(args.calib),
                 "skipped": skipped},
        "limits": ["Trained on street scenes from a car-mounted camera (1.65 m high), not indoors "
                   "or from a head-mounted camera.",
                   "Human-drawn KITTI boxes, not YOLO boxes: YOLO's box tightness on the Pi is "
                   "not measured by this evaluation.",
                   "Standing pedestrians only: a sitting or crouching person is reported FARTHER "
                   "than they are."],
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(model, indent=2), encoding="utf-8")
    print(f"Saved {out}. {'All classes passed.' if report_ok else 'Some classes FAILED and will not be used.'}")


if __name__ == "__main__":
    main()
