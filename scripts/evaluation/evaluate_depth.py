"""
Measure the MiDaS depth stage: speed, stability, and how often the obstacle check fires.

There are no distance labels here, so this cannot report depth accuracy. It answers narrower
questions: does the map hold steady when only the lighting changes, does the obstacle decision
hold steady too, and do the ONNX and TFLite models agree?

    python scripts/evaluation/evaluate_depth.py --list datasets/coco/val_subset.txt --limit 300 \
        --out benchmarks/results/depth_x86
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from basira.config import Config  # noqa: E402
from basira.inference.metrics import latency_summary  # noqa: E402
from basira.perception import depth_estimator as depth  # noqa: E402


def use_model(path):
    depth._backend = None
    depth._model_missing = False
    Config.DEPTH_MODEL_PATH = str(path)


def correlation(a, b):
    return float(np.corrcoef(a.ravel(), b.ravel())[0, 1])


VARIANTS = {
    "darker": lambda im: cv2.convertScaleAbs(im, alpha=0.5),
    "brighter": lambda im: cv2.convertScaleAbs(im, alpha=1.3, beta=30),
    "noise": lambda im: np.clip(im + np.random.default_rng(0).normal(0, 15, im.shape), 0, 255).astype(np.uint8),
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", default="datasets/coco/val_subset.txt")
    ap.add_argument("--limit", type=int, default=300)
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--out", default="benchmarks/results/depth")
    args = ap.parse_args()
    Config.DEPTH_THREADS = args.threads

    list_file = Path(args.list)
    paths = [list_file.parent / l.strip() for l in list_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    images = [im for im in (cv2.imread(str(p)) for p in paths[:args.limit]) if im is not None]

    onnx = Config.MODELS_DIR / "midas_v21_small_256.onnx"
    tflite = Config.MODELS_DIR / "midas_v21_small_256.tflite"
    report = {"images": len(images), "threads": args.threads, "backends": {}}

    maps = {}
    for name, path in (("onnx", onnx), ("tflite", tflite)):
        if not path.is_file():
            continue
        use_model(path)
        depth.estimate_depth(images[0])
        if depth._backend != ("opencv" if name == "onnx" else "tflite"):
            report["backends"][name] = {"status": f"not measured: loaded {depth._backend} instead"}
            continue
        samples, results = [], []
        for image in images:
            started = time.perf_counter()
            results.append(depth.estimate_depth(image))
            samples.append((time.perf_counter() - started) * 1000)
        maps[name] = results
        report["backends"][name] = {"status": "measured", "latency": latency_summary(samples)}
        print(name, f"median {report['backends'][name]['latency']['median_ms']:.1f} ms", flush=True)

    if {"onnx", "tflite"} <= set(maps):
        report["onnx_vs_tflite_correlation"] = float(np.mean(
            [correlation(a, b) for a, b in zip(maps["onnx"], maps["tflite"])]))

    backend = next(iter(maps))
    use_model(onnx if backend == "onnx" else tflite)
    base = maps[backend]
    decisions = [depth.find_path_obstacle(m, Config.DEPTH_NEAR_THRESHOLD) for m in base]
    report["obstacle_rate_on_general_photos"] = sum(d is not None for d in decisions) / len(decisions)

    report["stability"] = {}
    for name, variant in VARIANTS.items():
        changed = [depth.estimate_depth(variant(im)) for im in images]
        same_decision = sum(
            (a is None) == (depth.find_path_obstacle(b, Config.DEPTH_NEAR_THRESHOLD) is None)
            for a, b in zip(decisions, changed))
        report["stability"][name] = {
            "mean_map_correlation": float(np.mean([correlation(a, b) for a, b in zip(base, changed)])),
            "obstacle_decision_unchanged": same_decision / len(decisions),
        }
        print(name, report["stability"][name], flush=True)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "depth_results.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Results: {out / 'depth_results.json'}")


if __name__ == "__main__":
    main()
