"""
Train the Egyptian banknote classifier (plan: audit_reports/BASIRA_CURRENCY_TRAINING_PLAN.md §7-9)
on the split made by prepare_currency_dataset.py. PREPARED, NOT RUN: no reviewed dataset exists yet.

    # RTX 5060 (Blackwell, sm_120): needs a CUDA 12.8+ PyTorch build. Check first:
    python -c "import torch; print(torch.__version__, torch.cuda.get_device_capability())"
    python scripts/models/train_currency.py --data datasets/egp_notes --epochs 80
    # then calibrate and report on the VALIDATION split only:
    python scripts/models/train_currency.py --data datasets/egp_notes --calibrate models/currency/egp_cls_224.pt
    # Pi 5 export (NCNN; pnnx is blocked on the Windows dev PC by App Control):
    yolo export model=models/currency/egp_cls_224.pt format=ncnn imgsz=224

The test split is never read here. It is scored once, on the Pi, after the thresholds are frozen.
Augmentations follow plan §8: geometry, blur, brightness, mild colour temperature; NO strong hue
shift (hue is one of the cues between denominations).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from basira.inference.model_manager import prepare_ultralytics_environment  # noqa: E402

prepare_ultralytics_environment(ROOT / ".runtime")

OUT = ROOT / "models" / "currency"
SPOKEN = {"egp_10_paper": "egp_10", "egp_10_polymer": "egp_10", "egp_20_paper": "egp_20",
          "egp_20_polymer": "egp_20"}            # paper/polymer confusion is not an error (plan §2)
REJECT = {"not_a_note", "other_currency"}


def train(args):
    from ultralytics import YOLO

    model = YOLO(args.weights)
    model.train(
        data=str(args.data), imgsz=224, epochs=args.epochs, batch=args.batch, patience=15,
        optimizer="AdamW", lr0=1e-3, cos_lr=True, seed=args.seed, deterministic=True,
        degrees=180.0, perspective=0.0005, fliplr=0.0, flipud=0.0,   # a mirrored note does not exist
        hsv_h=0.0, hsv_s=0.25, hsv_v=0.35, erasing=0.3, auto_augment=None,
        project=str(ROOT / ".runtime" / "currency_runs"), name=f"egp_cls_224_s{args.seed}", exist_ok=False,
    )
    best = Path(model.trainer.best)
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / "egp_cls_224.pt"
    if target.exists():
        raise SystemExit(f"{target} exists; move it away first (a trained model is never overwritten)")
    shutil.copy2(best, target)
    print("saved", target)


def calibrate(args):
    """Temperature scaling and the speaking rule, fitted on the validation split."""
    import numpy as np
    import torch
    from ultralytics import YOLO

    model = YOLO(args.calibrate)
    names = model.names
    logits, labels = [], []
    val = args.data / "val"
    for class_dir in sorted(p for p in val.iterdir() if p.is_dir()):
        idx = next(i for i, n in names.items() if n == class_dir.name)
        files = sorted(class_dir.glob("*"))
        for r in model.predict([str(f) for f in files], imgsz=224, verbose=False, stream=True):
            p = r.probs.data.float().clamp_min(1e-7)
            logits.append(torch.log(p).cpu().numpy())
            labels.append(idx)
    logits, labels = np.stack(logits), np.array(labels)

    def nll(t):
        z = logits / t
        z = z - z.max(1, keepdims=True)
        logp = z - np.log(np.exp(z).sum(1, keepdims=True))
        return -logp[np.arange(len(labels)), labels].mean()

    temps = np.linspace(0.5, 5.0, 91)
    t = float(temps[np.argmin([nll(x) for x in temps])])
    z = logits / t
    probs = np.exp(z - z.max(1, keepdims=True))
    probs /= probs.sum(1, keepdims=True)
    top2 = np.sort(probs, 1)[:, -2:]
    pred = probs.argmax(1)

    def spoken(i):
        n = names[int(i)]
        return SPOKEN.get(n, n)

    report = {"temperature": t, "val_images": int(len(labels)), "rules": []}
    for conf in (0.6, 0.7, 0.8, 0.9):
        for margin in (0.1, 0.2, 0.3):
            speak = (top2[:, 1] >= conf) & (top2[:, 1] - top2[:, 0] >= margin)
            speak &= np.array([names[int(p)] not in REJECT for p in pred])
            right = np.array([spoken(p) == spoken(y) for p, y in zip(pred, labels)])
            notes = np.array([names[int(y)] not in REJECT for y in labels])
            report["rules"].append({
                "conf": conf, "margin": margin,
                "precision": float(right[speak].mean()) if speak.any() else None,
                "recall_on_notes": float((speak & right & notes).sum() / max(1, notes.sum())),
                "false_accept_on_negatives": float(speak[~notes].mean()) if (~notes).any() else None,
                "claims": int(speak.sum()),
            })
    print(json.dumps(report, indent=1))
    (OUT / "egp_cls_224.calibration.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print("Pick the rule on this validation report; the 3-of-5 frame vote is applied at runtime on top.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--weights", default="yolo11n-cls.pt")
    ap.add_argument("--epochs", type=int, default=80)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--calibrate", type=Path, default=None, help="a trained .pt: fit temperature on val")
    args = ap.parse_args(argv)
    manifest = args.data / "manifest.json"
    if not manifest.exists():
        raise SystemExit(f"{manifest} missing: build the split with prepare_currency_dataset.py first")
    if json.loads(manifest.read_text(encoding="utf-8")).get("public_in_val_or_test"):
        raise SystemExit("public images found in val/test; rebuild the split")
    calibrate(args) if args.calibrate else train(args)


if __name__ == "__main__":
    main()
