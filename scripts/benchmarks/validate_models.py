"""
Detection-quality validation of optimised models against the PyTorch baseline.

A. Ground truth (only where human labels exist): precision, recall, mAP50, mAP50-95
   via Ultralytics val on a labelled dataset (default: the COCO128 half that was
   NOT used for INT8 calibration). COCO is not BASIRA imagery; treat as a
   regression check of the runtime, not of field performance.
B. Baseline consistency (no labels needed): the BASIRA pipeline (squash to the model
   input, same conf) on each image; class agreement, IoU, confidence change, missed
   and extra detections versus PyTorch at the same input size.
C. Hazard announcements: what detector.py would SAY per image — (label, direction)
   announcements at the app confidence and danger-zone alerts — compared with the
   PyTorch baseline. This is the safety-relevant regression check.

    python scripts/benchmarks/validate_models.py --models models/exported/yolo11n/yolo11n_224.onnx \
        models/exported/yolo11n/yolo11n_224_ncnn_model --out benchmarks/results/quality
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts" / "benchmarks"))

from basira.config import Config  # noqa: E402
from basira.inference.metrics import ConsistencyStats, compare_detections  # noqa: E402
from basira.inference.model_manager import ModelManager, prepare_ultralytics_environment  # noqa: E402

prepare_ultralytics_environment(ROOT / ".runtime")

PRIORITY_LABELS = [k for k, v in Config.OBJECTS.items() if v[0] in ("danger", "high")]
# detector.py announces these when BASIRA_LOW_LATENCY is on (the default)
ANNOUNCED_LABELS = {k for k, v in Config.OBJECTS.items() if v[0] in ("danger", "high", "medium")}


def direction(x_center, width):
    """Same thirds rule as DetectorThread._direction."""
    third = width / 3
    return "left" if x_center < third else "right" if x_center > 2 * third else "ahead"


def announcements(dets, size, conf):
    """(label, direction) phrases and danger-zone labels detector.py would produce for one frame."""
    said, danger = set(), set()
    for d in dets:
        if d.confidence < conf or d.label not in ANNOUNCED_LABELS:
            continue
        x1, y1, x2, y2 = d.bbox_xyxy
        said.add((d.label, direction(d.x_center, size)))
        if (x2 - x1) * (y2 - y1) / (size * size) >= Config.DANGER_ZONE_RATIO \
                and Config.OBJECTS[d.label][0] in ("danger", "high"):
            danger.add(d.label)
    return said, danger


def ground_truth(model_path, data, imgsz):
    from ultralytics import YOLO
    m = YOLO(str(model_path), task="detect")
    r = m.val(data=data, imgsz=imgsz, batch=1, conf=0.001, iou=0.7, plots=False,
              verbose=False, device="cpu", workers=0)
    box = r.box
    out = {"precision": float(box.mp), "recall": float(box.mr),
           "mAP50": float(box.map50), "mAP50_95": float(box.map)}
    names = r.names
    per_class = {}
    for i, c in enumerate(box.ap_class_index):
        label = names[int(c)]
        if label in PRIORITY_LABELS:
            per_class[label] = {"AP50": float(box.ap50[i]), "AP50_95": float(box.ap[i])}
    out["priority_classes"] = per_class
    return out


def run_pipeline(model_path, images, imgsz):
    import cv2
    mgr = ModelManager(input_size=imgsz, device="cpu", warmup_runs=1, logger=lambda *_: None)
    info = mgr.load(model_path)
    sz = info.input_size
    results = []
    for img in images:
        r = mgr.predict(cv2.resize(img, (sz, sz)), conf=0.25, max_det=100)
        results.append(r.detections)
    return info, results


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--baseline", default="models/yolo11n.pt")
    ap.add_argument("--data", default="datasets/coco128_split/coco128_eval.yaml",
                    help="labelled dataset yaml for ground-truth metrics ('' to skip)")
    ap.add_argument("--images", nargs="+", default=[
        "datasets/basira_provisional/eval/images",
        "datasets/coco128_split/eval.txt"])
    ap.add_argument("--app-conf", type=float, default=Config.CONFIDENCE)
    ap.add_argument("--out", default="benchmarks/results/quality")
    args = ap.parse_args()

    import cv2
    from benchmark_models import list_images
    from basira.utils.performance_monitor import collect_environment

    image_paths = list_images(args.images)
    images = [cv2.imread(str(p)) for p in image_paths]
    images = [im for im in images if im is not None]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    env = collect_environment()

    baselines = {}       # input size -> (info, detections)
    report = {"host": env["host_label"], "images": len(images), "image_sources": args.images,
              "app_conf": args.app_conf, "ground_truth_data": args.data or None, "models": []}

    for model in [args.baseline] + [m for m in args.models if m != args.baseline]:
        print(f"→ {model}", flush=True)
        entry = {"model": model}
        try:
            info, dets = run_pipeline(model, images, 224)
        except Exception as e:
            entry["error"] = str(e)
            report["models"].append(entry)
            print(f"   load failed: {e}")
            continue
        entry.update(format=info.format, input_size=info.input_size)
        sz = info.input_size
        if info.format == "pytorch" and sz not in baselines:
            baselines[sz] = dets
        base = baselines.get(sz)
        if base is None:      # PyTorch reference at this model's input size
            _, base = run_pipeline(args.baseline, images, sz)
            baselines[sz] = base

        for conf in (0.25, args.app_conf):
            total = ConsistencyStats()
            for b, c in zip(base, dets):
                total.add(compare_detections([d for d in b if d.confidence >= conf],
                                             [d for d in c if d.confidence >= conf],
                                             priority_labels=PRIORITY_LABELS))
            entry[f"consistency@{conf}"] = total.summary()

        missed = added = danger_missed = danger_added = base_said = base_danger = 0
        for b, c in zip(base, dets):
            bs, bd = announcements(b, sz, args.app_conf)
            cs, cd = announcements(c, sz, args.app_conf)
            base_said += len(bs); base_danger += len(bd)
            missed += len(bs - cs); added += len(cs - bs)
            danger_missed += len(bd - cd); danger_added += len(cd - bd)
        entry["hazard_announcements"] = {
            "baseline_announcements": base_said, "missed": missed, "added": added,
            "baseline_danger_alerts": base_danger, "danger_missed": danger_missed, "danger_added": danger_added,
        }

        if args.data:
            try:
                entry["ground_truth"] = ground_truth(model, args.data, sz)
            except Exception as e:
                entry["ground_truth"] = {"error": f"{type(e).__name__}: {e}"}
        report["models"].append(entry)
        gt = entry.get("ground_truth", {})
        c = entry[f"consistency@{args.app_conf}"]
        print(f"   mAP50 {gt.get('mAP50', float('nan')):.3f}  recall-vs-PT@{args.app_conf} "
              f"{c['recall_vs_baseline']:.3f}  hazard missed {missed}/{base_said} "
              f"danger missed {danger_missed}/{base_danger}")

    (out / "quality_results.json").write_text(json.dumps(report, indent=2, default=str))
    (out / "environment.json").write_text(json.dumps(env, indent=2, default=str))
    write_markdown(out, report)
    print(f"\nResults: {out / 'quality_summary.md'}")


def f(v, d=3):
    return "n/a" if v is None or v != v else f"{v:.{d}f}"


def write_markdown(out, report):
    conf = report["app_conf"]
    lines = [
        f"# BASIRA detection quality — {report['host']}",
        "",
        f"{report['images']} consistency images ({', '.join(report['image_sources'])}). "
        f"Ground truth: {report['ground_truth_data'] or 'none'}.",
        "",
        "* **mAP / P / R** — ground truth on labelled COCO images (not BASIRA imagery).",
        "* **Recall vs PT** — share of PyTorch detections the runtime reproduces (same class, IoU ≥ 0.5). "
        "Baseline consistency, not accuracy.",
        f"* **Hazard missed** — spoken (object, direction) announcements at conf {conf} that PyTorch would "
        "make but this runtime would not.",
        "",
        f"| Model | Runtime | Input | mAP50 | mAP50-95 | P | R | person AP50 | Recall vs PT @0.25 | "
        f"Recall vs PT @{conf} | Mean IoU | Mean |Δconf| | Hazard missed | Hazard added | Danger missed |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for e in report["models"]:
        if "error" in e:
            lines.append(f"| {Path(e['model']).name} | load failed: {e['error'][:80]} |" + " |" * 13)
            continue
        gt = e.get("ground_truth") or {}
        c25, ca = e["consistency@0.25"], e[f"consistency@{conf}"]
        h = e["hazard_announcements"]
        person = (gt.get("priority_classes") or {}).get("person", {}).get("AP50")
        lines.append(
            f"| {Path(e['model']).name} | {e['format']} | {e['input_size']} | {f(gt.get('mAP50'))} | "
            f"{f(gt.get('mAP50_95'))} | {f(gt.get('precision'))} | {f(gt.get('recall'))} | {f(person)} | "
            f"{f(c25['recall_vs_baseline'])} | {f(ca['recall_vs_baseline'])} | {f(c25['mean_iou'])} | "
            f"{f(c25['mean_abs_conf_delta'])} | {h['missed']}/{h['baseline_announcements']} | {h['added']} | "
            f"{h['danger_missed']}/{h['baseline_danger_alerts']} |")
    (out / "quality_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
