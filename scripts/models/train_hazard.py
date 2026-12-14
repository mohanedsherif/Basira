"""
Fine-tune the EXPERIMENTAL hazard specialist on the leak-free ROD split
(scripts/models/prepare_hazard_dataset.py), starting from COCO-pretrained YOLO11n weights.

Only a new copy is trained; models/yolo11n.pt and the deployed NCNN exports are never touched,
so the COCO detector loses nothing ("catastrophic forgetting" cannot happen to a model that is not
retrained). The specialist gets its own 11-class head, so its output is hazards only.

The validation split picks the best epoch; the test split is used only by evaluate_hazard.py.

    python scripts/models/train_hazard.py --epochs 60          # RTX-class GPU: about 1 h
    # then, on the Raspberry Pi (pnnx is blocked on the Windows dev PC):
    yolo export model=models/hazard/hazard_yolo11n_416.pt format=ncnn imgsz=416
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from basira.inference.model_manager import prepare_ultralytics_environment  # noqa: E402

prepare_ultralytics_environment(ROOT / ".runtime")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=ROOT / "datasets" / "basira_hazard" / "data.yaml")
    ap.add_argument("--base", type=Path, default=ROOT / "models" / "yolo11n.pt")
    ap.add_argument("--imgsz", type=int, default=416)
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--device", default="0")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--patience", type=int, default=15)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--name", default="hazard_yolo11n_416")
    ap.add_argument("--out", type=Path, default=ROOT / "models" / "hazard")
    args = ap.parse_args(argv)

    from ultralytics import YOLO

    base_hash = sha256(args.base)
    # Train from a scratch copy so the original file is provably untouched.
    work = ROOT / "runs" / "hazard"
    work.mkdir(parents=True, exist_ok=True)
    start_weights = work / f"{args.name}_start.pt"
    shutil.copy2(args.base, start_weights)

    started = time.time()
    model = YOLO(str(start_weights))
    model.train(data=str(args.data), imgsz=args.imgsz, epochs=args.epochs, batch=args.batch,
                device=args.device, workers=args.workers, patience=args.patience, seed=args.seed,
                deterministic=True, project=str(work), name=args.name, exist_ok=True, plots=True,
                verbose=False)
    run_dir = work / args.name
    best = run_dir / "weights" / "best.pt"
    args.out.mkdir(parents=True, exist_ok=True)
    final = args.out / f"{args.name}.pt"
    shutil.copy2(best, final)

    if sha256(args.base) != base_hash:
        sys.exit(f"ERROR: {args.base} changed during training")
    meta = {
        "created": time.strftime("%Y-%m-%d %H:%M"), "train_minutes": round((time.time() - started) / 60, 1),
        "base_weights": args.base.name, "base_sha256_unchanged": base_hash,
        "data": str(args.data.relative_to(ROOT)) if args.data.is_relative_to(ROOT) else str(args.data),
        "imgsz": args.imgsz, "epochs_requested": args.epochs, "batch": args.batch, "seed": args.seed,
        "patience": args.patience, "run_dir": str(run_dir.relative_to(ROOT)), "weights": final.name,
        "weights_sha256": sha256(final),
    }
    (args.out / f"{args.name}.train.json").write_text(json.dumps(meta, indent=2))
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
