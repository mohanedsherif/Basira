"""
Phase 2 depth investigation: two single-image rules that model the GROUND instead of comparing
cells with each other, scored on the same images, proxy labels and splits as
evaluate_depth_obstacles.py (read its limits; they all apply here).

  * ground-plane fit: on level ground, MiDaS inverse depth grows roughly linearly with the image
    row below the horizon. A robust line is fitted to the per-row medians of the lower image (full
    width), and a corridor cell warns when it is nearer than the fitted ground by `margin` and is
    among the nearest things in view (`near_abs` of the 95th percentile).
  * vertical surface (depth discontinuity): the ground's inverse depth rises from row to row; an
    upright obstacle's does not. A corridor column warns when, over at least `min_rows` of the
    lower image, inverse depth is flat (slope below `flat` of the ground's fitted slope) AND near.

Not covered by still photos (stated in the report): temporal confirmation, tracking, motion
compensation, YOLO fusion (the COCO model has no ROD hazard classes). Those need head-mounted
walking video with labelled events, which does not exist yet.

    python scripts/evaluation/evaluate_depth_ground_plane.py --cache <depth map cache> \
        --out benchmarks/results/depth_obstacles_rod
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import evaluate_depth_obstacles as base  # noqa: E402

LOWER = (0.50, 0.98)          # rows used for the ground fit
CORRIDOR_X = (0.30, 0.70)


def _row_profile(m, rows=LOWER, bins=24):
    h = m.shape[0]
    edges = np.linspace(rows[0] * h, rows[1] * h, bins + 1).astype(int)
    ys = (edges[:-1] + edges[1:]) / 2 / h
    med = np.array([np.median(m[a:b]) for a, b in zip(edges[:-1], edges[1:])])
    return ys, med, edges


def fit_ground(m):
    """Robust line v = a*y + b over the lower rows (iteratively reweighted, Tukey). Returns
    (a, b) or None when the slope is not positive (no visible ground)."""
    ys, med, _ = _row_profile(m)
    w = np.ones_like(med)
    a = b = 0.0
    for _ in range(5):
        A = np.stack([ys, np.ones_like(ys)], 1) * w[:, None]
        a, b = np.linalg.lstsq(A, med * w, rcond=None)[0]
        r = med - (a * ys + b)
        s = 1.4826 * np.median(np.abs(r)) + 1e-9
        u = r / (4.685 * s)
        w = np.where(np.abs(u) < 1, (1 - u ** 2) ** 2, 0.0)
        if w.sum() < 4:
            break
    return (float(a), float(b)) if a > 0 else None


def ground_plane_rule(m, margin, near_abs):
    fit = fit_ground(m)
    if fit is None:
        return False
    a, b = fit
    h, w = m.shape[:2]
    top = float(np.percentile(m, 95))
    x1, x2 = int(CORRIDOR_X[0] * w), int(CORRIDOR_X[1] * w)
    _, _, edges = _row_profile(m, bins=8)
    for r0, r1 in zip(edges[:-1], edges[1:]):
        y = (r0 + r1) / 2 / h
        expected = a * y + b
        if expected <= 1e-6:
            continue
        for c0, c1 in ((x1, (x1 + x2) // 2), ((x1 + x2) // 2, x2)):
            value = float(np.percentile(m[r0:r1, c0:c1], 75))
            if value >= near_abs * top and value / expected >= 1 + margin:
                return True
    return False


def vertical_surface_rule(m, flat, near_abs, min_rows):
    fit = fit_ground(m)
    if fit is None:
        return False
    slope = fit[0]
    h, w = m.shape[:2]
    top = float(np.percentile(m, 95))
    ys = np.linspace(LOWER[0] * h, LOWER[1] * h, 17).astype(int)
    for cx in np.linspace(CORRIDOR_X[0], CORRIDOR_X[1], 5):
        c = int(cx * w)
        col = np.array([np.median(m[a:b, max(0, c - 4):c + 4]) for a, b in zip(ys[:-1], ys[1:])])
        local = np.diff(col) / (np.diff(ys[:-1]).mean() / h)      # slope per unit image height
        run = 0
        for k, s in enumerate(local):
            near = col[k + 1] >= near_abs * top
            run = run + 1 if (s < flat * slope and near) else 0
            if run >= min_rows:
                return True
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=str(base.ROOT.parent / "graduationProject" / "datasets" / "basira_hazard"))
    ap.add_argument("--per-split", type=int, default=600)
    ap.add_argument("--seed", type=int, default=20261216)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--targets", type=float, nargs="+", default=[0.10, 0.20, 0.30],
                    help="false-activation targets on the tune split; one operating point per target")
    ap.add_argument("--out", default="benchmarks/results/depth_obstacles_rod")
    args = ap.parse_args()

    base.Config.DEPTH_MODEL_PATH = str(base.Config.MODELS_DIR / "midas_v21_small_256.onnx")
    data, cache, out = Path(args.data), Path(args.cache), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    splits = {}
    for split in ("val", "test"):
        samples = base.load_split(data, split, args.per_split, args.seed)
        maps, _ = base.depth_maps(samples, cache)
        splits[split] = (samples, maps, [t for _, t in samples])

    families = {
        "ground-plane": (ground_plane_rule, list(itertools.product((0.1, 0.2, 0.3, 0.5, 0.75), (0.5, 0.7, 0.85, 0.95)))),
        "vertical-surface": (vertical_surface_rule,
                             list(itertools.product((0.1, 0.25, 0.5), (0.5, 0.7, 0.85), (2, 3, 4, 6)))),
    }
    report = {"dataset": str(data), "seed": args.seed, "per_split": args.per_split,
              "limits": "Proxy labels and still photos; see evaluate_depth_obstacles.py. No temporal, "
                        "tracking, motion or YOLO-fusion evidence: those need labelled walking video.",
              "baseline_test": base.score([base.rule_current(m) for m in splits["test"][1]], splits["test"][2]),
              "families": {}}
    _, val_maps, val_truth = splits["val"]
    _, test_maps, test_truth = splits["test"]
    for name, (rule, grid) in families.items():
        scored = []
        for params in grid:
            scored.append((params, base.score([rule(m, *params) for m in val_maps], val_truth)))
        points = []
        for target in args.targets:
            feasible = [g for g in scored if (g[1]["false_activation_upper_bound"] or 0) <= target]
            if not feasible:
                points.append({"target": target, "chosen": None})
                continue
            params, val_s = max(feasible, key=lambda g: (g[1]["recall"] or 0, -(g[1]["false_activation_upper_bound"] or 0)))
            started = time.perf_counter()
            decisions = [rule(m, *params) for m in test_maps]
            ms = (time.perf_counter() - started) * 1000 / len(test_maps)
            points.append({"target": target, "params": list(params), "val": val_s,
                           "test": base.score(decisions, test_truth), "ms_per_map_dev_pc": round(ms, 3)})
        report["families"][name] = {"grid_size": len(grid), "operating_points": points}
        for p in points:
            if p.get("test"):
                t = p["test"]
                print(f"{name:17} target {p['target']:.2f} {p['params']}: test recall {t['recall']} "
                      f"precision>= {t['precision_lower_bound']} false act<= {t['false_activation_upper_bound']} "
                      f"FN {t['fn']}  {p['ms_per_map_dev_pc']} ms")
    print("baseline (current rule) test:", report["baseline_test"])
    (out / "depth_ground_plane_rules.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
