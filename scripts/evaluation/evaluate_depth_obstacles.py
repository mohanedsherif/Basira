"""
Why does the MiDaS path-obstacle check fire so often, and does a different decision rule do better?

Ground truth (PROXY, read the limits): a YOLO-format dataset of pedestrian-viewpoint photos
(default: the de-leaked ROD hazard split in datasets/basira_hazard). An image is POSITIVE when a
labelled obstacle stands in the walking corridor in the near part of the view (box centre x in
CORRIDOR, box bottom below NEAR_BOTTOM), NEGATIVE when no labelled box does.

Limits, stated in every report this script writes:
  * ROD labels only its own hazard classes; people, cars, walls and furniture are unlabelled, so
    some "negatives" contain real obstacles. False-activation measured here is an UPPER bound and
    precision a LOWER bound.
  * Single still photos from phones/cameras, not head-mounted Pi footage: no temporal
    confirmation, a different camera height and pitch. This is NOT a walking validation.
  * Rules are tuned on --tune-split and reported once on --test-split (no tuning on the test).

    python scripts/evaluation/evaluate_depth_obstacles.py \\
        --data ../graduationProject/datasets/basira_hazard --per-split 600 \\
        --out benchmarks/results/depth_obstacles_rod
"""

from __future__ import annotations

import argparse
import itertools
import json
import random
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from basira.config import Config  # noqa: E402
from basira.perception import depth_estimator as depth  # noqa: E402

CORRIDOR = (0.25, 0.75)    # box centre x inside this: in the walking path
NEAR_BOTTOM = 0.60         # box bottom below this share of the height: near the walker


def label_positive(label_path):
    if not label_path.is_file():
        return False
    for line in label_path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        cx, cy, w, h = map(float, parts[1:5])
        if CORRIDOR[0] <= cx <= CORRIDOR[1] and cy + h / 2 >= NEAR_BOTTOM:
            return True
    return False


def load_split(data, split, n, seed):
    images = sorted((data / split / "images").glob("*.jpg"))
    random.Random(seed).shuffle(images)
    out = []
    for path in images[:n]:
        out.append((path, label_positive(data / split / "labels" / (path.stem + ".txt"))))
    return out


def depth_maps(samples, cache):
    maps = []
    timings = []
    for path, _ in samples:
        key = cache / f"{path.parent.parent.name}_{path.stem}.npy"
        if key.is_file():
            maps.append(np.load(key))
            continue
        image = cv2.imread(str(path))
        started = time.perf_counter()
        m = depth.estimate_depth(image)
        timings.append((time.perf_counter() - started) * 1000)
        np.save(key, m)
        maps.append(m)
    return maps, timings


# ── Decision rules. Each returns True (warn) or False for one map. ──

def rule_current(m):
    return depth.find_path_obstacle(m, Config.DEPTH_NEAR_THRESHOLD) is not None


def rule_wall_only(m):
    v, _, _ = depth._grid_cells(m)
    return any(v[2, c] > 1e-6 and v[0, c] / v[2, c] >= depth.WALL_RATIO for c in range(depth.GRID))


def rule_row_only(m):
    v, _, _ = depth._grid_cells(m)
    for r in range(1, depth.GRID):
        ref = float(np.median(v[r]))
        if ref > 1e-6 and any(v[r, c] / ref >= 1 + Config.DEPTH_NEAR_THRESHOLD for c in range(depth.GRID)):
            return True
    return False


def floor_profile_rule(m, margin, near_abs, rows=(0.55, 0.95)):
    """Candidate: compare each corridor cell with the expected value of ITS OWN ROW taken from the
    full image width (the ground dominates a full-width row; a single object does not), and
    require the cell to be among the nearest things in view (near_abs of the 95th percentile)."""
    h, w = m.shape[:2]
    ys = np.linspace(rows[0], rows[1], 4)
    xs = np.linspace(0.30, 0.70, 4)
    for r in range(3):
        y1, y2 = int(ys[r] * h), int(ys[r + 1] * h)
        band = m[y1:y2]
        expected = float(np.median(band))
        if expected <= 1e-6:
            continue
        for c in range(3):
            cell = band[:, int(xs[c] * w):int(xs[c + 1] * w)]
            value = float(np.percentile(cell, 75))
            if value >= near_abs and value / expected >= 1 + margin:
                return True
    return False


def score(decisions, truth):
    tp = sum(d and t for d, t in zip(decisions, truth))
    fp = sum(d and not t for d, t in zip(decisions, truth))
    fn = sum((not d) and t for d, t in zip(decisions, truth))
    neg = sum(not t for t in truth)
    pos = sum(truth)
    return {"fire_rate": round(sum(decisions) / len(decisions), 3),
            "recall": round(tp / pos, 3) if pos else None,
            "precision_lower_bound": round(tp / (tp + fp), 3) if tp + fp else None,
            "false_activation_upper_bound": round(fp / neg, 3) if neg else None,
            "tp": tp, "fp": fp, "fn": fn, "positives": pos, "negatives": neg}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(ROOT.parent / "graduationProject" / "datasets" / "basira_hazard"))
    ap.add_argument("--tune-split", default="val")
    ap.add_argument("--test-split", default="test")
    ap.add_argument("--per-split", type=int, default=600)
    ap.add_argument("--seed", type=int, default=20261216)
    ap.add_argument("--max-false-activation", type=float, default=0.10,
                    help="tuning target: false activation on tune negatives at most this")
    ap.add_argument("--out", default="benchmarks/results/depth_obstacles_rod")
    ap.add_argument("--cache", required=True, help="folder for cached depth maps (~0.26 MB each); "
                                                   "keep it outside the repository")
    args = ap.parse_args()

    data, out = Path(args.data), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)
    onnx = Config.MODELS_DIR / "midas_v21_small_256.onnx"
    Config.DEPTH_MODEL_PATH = str(onnx)          # ONNX = TFLite to r = 0.99999 (depth_x86 report)

    splits = {}
    for split in (args.tune_split, args.test_split):
        samples = load_split(data, split, args.per_split, args.seed)
        maps, ms = depth_maps(samples, cache)
        splits[split] = (samples, maps)
        print(f"{split}: {len(samples)} images, {sum(t for _, t in samples)} positive", flush=True)

    fixed = {"current (wall OR row outlier)": rule_current, "wall rule only": rule_wall_only,
             "row-outlier rule only": rule_row_only}
    report = {"dataset": str(data), "proxy_definition": {"corridor_x": CORRIDOR, "near_bottom": NEAR_BOTTOM},
              "limits": __doc__.split("Limits, stated in every report this script writes:")[1].split("python ")[0].strip(),
              "model": onnx.name, "seed": args.seed, "splits": {}, "tuning": {}}

    # Tune the candidate on the tune split only.
    tune_samples, tune_maps = splits[args.tune_split]
    tune_truth = [t for _, t in tune_samples]
    grid = []
    for margin, near_abs in itertools.product((0.15, 0.25, 0.35, 0.5, 0.75), (0.6, 0.8, 0.9, 1.0, 1.1)):
        s = score([floor_profile_rule(m, margin, near_abs) for m in tune_maps], tune_truth)
        grid.append(((margin, near_abs), s))
    feasible = [g for g in grid if (g[1]["false_activation_upper_bound"] or 0) <= args.max_false_activation]
    best = max(feasible or grid, key=lambda g: (g[1]["recall"] or 0, -(g[1]["false_activation_upper_bound"] or 0)))
    report["tuning"] = {"split": args.tune_split, "target_false_activation": args.max_false_activation,
                        "chosen": {"margin": best[0][0], "near_abs": best[0][1]},
                        "grid": [{"margin": k[0], "near_abs": k[1], **v} for k, v in grid]}
    margin, near_abs = best[0]
    rules = dict(fixed)
    rules[f"candidate floor-profile (margin {margin}, near {near_abs})"] = \
        lambda m: floor_profile_rule(m, margin, near_abs)

    for split, (samples, maps) in splits.items():
        truth = [t for _, t in samples]
        report["splits"][split] = {name: score([rule(m) for m in maps], truth) for name, rule in rules.items()}
        for name, s in report["splits"][split].items():
            print(f"{split:5s} {name:55s} {s}", flush=True)

    (out / "depth_obstacle_rules.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Results: {out / 'depth_obstacle_rules.json'}")


if __name__ == "__main__":
    main()
