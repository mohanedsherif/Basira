"""
PyTorch inference speed on CPU and CUDA through ModelManager, for development use.

The Raspberry Pi has no CUDA, so this only tells you how fast evaluation runs on the PC.

    python scripts/benchmarks/benchmark_gpu.py --out benchmarks/results/speed_gpu_x86
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from basira.inference.metrics import latency_summary  # noqa: E402
from basira.inference.model_manager import ModelManager, prepare_ultralytics_environment  # noqa: E402

prepare_ultralytics_environment(ROOT / ".runtime")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="models/yolo11n.pt")
    ap.add_argument("--imgsz", nargs="+", type=int, default=[320, 416, 640])
    ap.add_argument("--list", default="datasets/coco/val_subset.txt")
    ap.add_argument("--runs", type=int, default=200)
    ap.add_argument("--out", default="benchmarks/results/speed_gpu")
    args = ap.parse_args()

    import torch
    from basira.utils.performance_monitor import collect_environment

    list_file = Path(args.list)
    paths = [list_file.parent / l.strip() for l in list_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    images = [cv2.imread(str(p)) for p in paths[:50]]
    report = {"host": collect_environment()["host_label"], "torch": torch.__version__,
              "cuda": torch.version.cuda, "cuda_available": torch.cuda.is_available(),
              "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None, "runs": []}

    for device in ("cpu", "cuda"):
        if device == "cuda" and not torch.cuda.is_available():
            continue
        for size in args.imgsz:
            manager = ModelManager(input_size=size, device=device, warmup_runs=10, logger=lambda *_: None)
            info = manager.load(args.model)
            samples = []
            for i in range(args.runs):
                small = cv2.resize(images[i % len(images)], (size, size))
                started = time.perf_counter()
                manager.predict(small, conf=0.25, max_det=100)
                samples.append((time.perf_counter() - started) * 1000)
            summary = latency_summary(samples)
            report["runs"].append({"device": info.device, "input_size": size, "latency": summary})
            print(f"{info.device} {size}px: median {summary['median_ms']:.1f} ms, "
                  f"p95 {summary['p95_ms']:.1f} ms", flush=True)
            manager.close()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "gpu_results.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
