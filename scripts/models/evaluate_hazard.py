"""
Held-out evaluation of the EXPERIMENTAL hazard specialist, and of the COCO detectors on the same
pedestrian-view images. Writes the per-class gate the glasses use to decide what may be spoken.

Data: datasets/basira_hazard from prepare_hazard_dataset.py (ROD re-split by source photo, video,
session and near-identical pixels, so no test image has a copy in train).

  1. The operating confidence is chosen on the VALIDATION split (highest recall with micro
     precision >= --min-precision). The test split is never used to choose anything.
  2. Per class on the TEST split at that confidence: precision, recall, AP50, false negatives,
     and recall under synthetic image conditions (low light, motion blur, distance, occlusion).
  3. Gate: a class is "experimental" (may be spoken as "Possible ...") only if it reaches
     --gate-precision and --gate-recall on BOTH validation and test with >= --gate-min-objects
     test objects. Otherwise "unreliable": shown in the diagnostics view, never spoken.
  4. COCO models (unchanged, e.g. YOLO11n and YOLO11s) on the ROD test images for the classes
     both share (person, car, bicycle...). Recall only: ROD sources label only some classes per
     image, so unlabelled people or cars would count as false positives and precision would be
     meaningless.

Label caveat for the specialist too: an image from a "stairs" source may contain an unlabelled
manhole, so measured precision is a lower bound.

    python scripts/models/evaluate_hazard.py --model models/hazard/hazard_yolo11n_416.pt \
        --coco-models models/yolo11n.pt models/yolo11s.pt --device cuda \
        --out benchmarks/results/hazard_x86 --report-out models/hazard/hazard_classes.json
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts" / "evaluation"))

import evaluate_accuracy as ea  # noqa: E402
from basira.inference.model_manager import ModelManager  # noqa: E402

LOW_CONF = 0.05
CONDITIONS = ("clean", "low_light", "motion_blur", "distant", "occluded")
THRESHOLDS = [round(t, 2) for t in np.arange(0.10, 0.91, 0.05)]


def images_of(split_dir):
    return sorted(p for p in (split_dir / "images").iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))


def predict(manager, img):
    size = manager.info.input_size
    h, w = img.shape[:2]
    result = manager.predict(cv2.resize(img, (size, size)), conf=LOW_CONF, max_det=100)
    sx, sy = w / size, h / size
    return [(d.class_id, d.confidence, (d.bbox_xyxy[0] * sx, d.bbox_xyxy[1] * sy,
                                        d.bbox_xyxy[2] * sx, d.bbox_xyxy[3] * sy)) for d in result.detections]


def run_split(manager, images, condition, seed=0, gts_for=None, keep_classes=None, class_map=None):
    """records, counts over images. `gts_for(path, w, h)` gives the truth; `class_map` maps the
    model's class ids to truth ids (None = drop the detection)."""
    rng = np.random.default_rng(seed)
    records, counts = [], defaultdict(int)
    times = []
    for path in images:
        img = cv2.imread(str(path))
        if img is None:
            continue
        h, w = img.shape[:2]
        gts = gts_for(path, w, h) if gts_for else ea.read_labels(path, w, h)
        if keep_classes is not None:
            gts = [g for g in gts if g[0] in keep_classes]
        img, gts = ea.apply_condition(condition, img, gts, rng)
        t0 = time.perf_counter()
        dets = predict(manager, img)
        times.append((time.perf_counter() - t0) * 1000)
        if class_map is not None:
            dets = [(class_map[c], conf, box) for c, conf, box in dets if class_map.get(c) is not None]
        r, c, _ = ea._match_at(dets, gts, w * h, ea.IOU_MATCH)
        records += r
        for k, v in c.items():
            counts[k] += v
    return records, counts, len(images), times


def per_class(records, counts, names, threshold, images):
    out = {}
    for cid, name in enumerate(names):
        m = ea.metrics_at(records, counts, {cid}, threshold, images)
        m["ap50"] = ea.average_precision(records, counts, cid)
        out[name] = m
    return out


def clean(v, d=3):
    if v is None or (isinstance(v, float) and v != v):
        return None
    return v if isinstance(v, int) else round(float(v), d)


def choose_conf(records, counts, ids, images, min_precision):
    best = None
    for t in THRESHOLDS:
        m = ea.metrics_at(records, counts, ids, t, images)
        if m["precision"] == m["precision"] and m["precision"] >= min_precision:
            if best is None or m["recall"] > best["recall"]:
                best = m
    return best


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", type=Path, default=ROOT / "datasets" / "basira_hazard")
    ap.add_argument("--imgsz", type=int, default=416)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--coco-models", nargs="*", default=[])
    ap.add_argument("--coco-imgsz", type=int, default=416)
    ap.add_argument("--coco-conf", type=float, default=0.40, help="deployed COCO confidence")
    ap.add_argument("--min-precision", type=float, default=0.80)
    ap.add_argument("--gate-precision", type=float, default=0.75)
    ap.add_argument("--gate-recall", type=float, default=0.50)
    ap.add_argument("--gate-min-objects", type=int, default=30)
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "results" / "hazard_x86")
    ap.add_argument("--report-out", type=Path, default=None)
    ap.add_argument("--limit", type=int, default=0, help="first N images per split (smoke test)")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)

    manifest = json.loads((args.data / "manifest.json").read_text())
    names = manifest["classes"]
    ids = set(range(len(names)))
    val_images = images_of(args.data / "val")
    test_images = images_of(args.data / "test")
    if args.limit:
        val_images, test_images = val_images[:args.limit], test_images[:args.limit]

    mgr = ModelManager(input_size=args.imgsz, device=args.device, warmup_runs=2)
    info = mgr.load(args.model)
    model_names = [info.names[i] for i in sorted(info.names)]
    if model_names != names:
        sys.exit(f"model classes {model_names} != dataset classes {names}")

    print(f"validation: {len(val_images)} images")
    v_rec, v_cnt, v_n, _ = run_split(mgr, val_images, "clean")
    chosen = choose_conf(v_rec, v_cnt, ids, v_n, args.min_precision)
    if chosen is None:
        sys.exit(f"no threshold reaches precision {args.min_precision} on validation")
    conf = chosen["threshold"]
    val_classes = per_class(v_rec, v_cnt, names, conf, v_n)
    print(f"operating confidence {conf} (validation P {chosen['precision']:.3f} R {chosen['recall']:.3f})")

    results = {"conditions": {}}
    for cond in CONDITIONS:
        print(f"test / {cond}: {len(test_images)} images")
        rec, cnt, n, times = run_split(mgr, test_images, cond, seed=1)
        overall = ea.metrics_at(rec, cnt, ids, conf, n)
        aps = [ea.average_precision(rec, cnt, c) for c in ids if cnt.get(c)]
        results["conditions"][cond] = {
            "overall": {k: clean(v) for k, v in overall.items()},
            "map50": clean(float(np.mean(aps))) if aps else None,
            "classes": {k: {kk: clean(vv) for kk, vv in m.items()} for k, m in per_class(rec, cnt, names, conf, n).items()},
        }
        if cond == "clean":
            results["pc_gpu_latency_ms_median"] = clean(float(np.median(times)), 1)

    test_clean = results["conditions"]["clean"]["classes"]
    gate = {}
    for name in names:
        v, t = val_classes[name], test_clean[name]
        reasons = []
        for split, m in (("validation", v), ("test", t)):
            if not (m["precision"] == m["precision"] and m["precision"] is not None and m["precision"] >= args.gate_precision):
                reasons.append(f"{split} precision {clean(m['precision'])} < {args.gate_precision}")
            if not (m["recall"] is not None and m["recall"] == m["recall"] and m["recall"] >= args.gate_recall):
                reasons.append(f"{split} recall {clean(m['recall'])} < {args.gate_recall}")
        if (t["objects"] or 0) < args.gate_min_objects:
            reasons.append(f"only {t['objects']} test objects (< {args.gate_min_objects})")
        gate[name] = {
            "precision": clean(t["precision"]), "recall": clean(t["recall"]), "ap50": clean(t["ap50"]),
            "test_objects": t["objects"], "false_negatives": t["fn"],
            "validation_precision": clean(v["precision"]), "validation_recall": clean(v["recall"]),
            "recall_low_light": results["conditions"]["low_light"]["classes"][name]["recall"],
            "recall_motion_blur": results["conditions"]["motion_blur"]["classes"][name]["recall"],
            "status": "experimental" if not reasons else "unreliable",
            "why_not": reasons,
        }

    coco = {}
    overlap = json.loads((args.data / "coco_overlap_test.json").read_text())
    if args.limit:
        overlap = overlap[:args.limit]
    shared = sorted({b["label"] for e in overlap for b in e["boxes"]})
    for model_path in args.coco_models:
        cm = ModelManager(input_size=args.coco_imgsz, device=args.device, warmup_runs=2)
        cinfo = cm.load(model_path)
        name_to_id = {n: i for i, n in enumerate(shared)}
        class_map = {cid: name_to_id.get(n) for cid, n in cinfo.names.items()}
        truth = {}
        for e in overlap:
            truth[str((args.data / e["image"]).resolve())] = e["boxes"]

        def gts_for(path, w, h, truth=truth):
            return [(name_to_id[b["label"]], (b["xywhn"][0] - b["xywhn"][2] / 2) * w, (b["xywhn"][1] - b["xywhn"][3] / 2) * h,
                     (b["xywhn"][0] + b["xywhn"][2] / 2) * w, (b["xywhn"][1] + b["xywhn"][3] / 2) * h)
                    for b in truth[str(Path(path).resolve())]]
        rows = {}
        for cond in ("clean", "low_light", "motion_blur"):
            rec, cnt, n, _ = run_split(cm, [args.data / e["image"] for e in overlap], cond, seed=1,
                                       gts_for=gts_for, class_map=class_map)
            per = {}
            for name, cid in name_to_id.items():
                m = ea.metrics_at(rec, cnt, {cid}, args.coco_conf, n)
                per[name] = {"recall": clean(m["recall"]), "objects": m["objects"], "false_negatives": m["fn"]}
            allm = ea.metrics_at(rec, cnt, set(name_to_id.values()), args.coco_conf, n)
            rows[cond] = {"recall": clean(allm["recall"]), "objects": allm["objects"], "classes": per}
        coco[Path(model_path).name + f"@{args.coco_imgsz}"] = rows
        print(f"COCO {model_path}: shared-class recall {rows['clean']['recall']}")

    report = {
        "created": time.strftime("%Y-%m-%d %H:%M"),
        "measured_on": f"PC ({platform.processor() or platform.machine()}, {args.device}); held-out ROD test split "
                       "(grouped by source photo/video/session). NOT measured on the glasses.",
        "dataset": manifest["source"], "model": Path(args.model).name, "input_size": args.imgsz,
        "confidence": conf, "confidence_chosen_on": "validation split",
        "validation_at_confidence": {k: clean(v) for k, v in chosen.items()},
        "gate": {"precision": args.gate_precision, "recall": args.gate_recall,
                 "min_test_objects": args.gate_min_objects, "required_on": "validation and test"},
        "classes": gate,
    }
    full = {"report": report, "test": results, "coco_models_on_rod_test": coco,
            "split": {k: manifest[k] for k in ("split_images", "split_boxes", "groups", "published_split_leakage")}}
    (args.out / "hazard_eval.json").write_text(json.dumps(full, indent=2))
    if args.report_out:
        args.report_out.parent.mkdir(parents=True, exist_ok=True)
        args.report_out.write_text(json.dumps(report, indent=2))
    write_markdown(args.out / "hazard_eval.md", full)
    print(json.dumps({k: (v["status"], v["precision"], v["recall"]) for k, v in gate.items()}, indent=1))


def f(v, d=2):
    return "—" if v is None else f"{v:.{d}f}"


def write_markdown(path, full):
    r, t = full["report"], full["test"]
    lines = [f"# Hazard specialist — held-out evaluation ({r['created']})", "",
             f"Measured on: {r['measured_on']}", f"Model: `{r['model']}` at {r['input_size']} px; "
             f"confidence {r['confidence']} chosen on the validation split.", "",
             "| Class | Test objects | Precision | Recall | AP50 | Missed | Recall, low light | Recall, blur | Status |",
             "|---|---|---|---|---|---|---|---|---|"]
    for name, g in r["classes"].items():
        lines.append(f"| {name} | {g['test_objects']} | {f(g['precision'])} | {f(g['recall'])} | {f(g['ap50'])} | "
                     f"{g['false_negatives']} | {f(g['recall_low_light'])} | {f(g['recall_motion_blur'])} | {g['status']} |")
    lines += ["", "| Condition | Precision | Recall | mAP50 |", "|---|---|---|---|"]
    for cond, c in t["conditions"].items():
        lines.append(f"| {cond} | {f(c['overall']['precision'])} | {f(c['overall']['recall'])} | {f(c['map50'])} |")
    if full["coco_models_on_rod_test"]:
        lines += ["", "COCO models on the same ROD test images (shared classes, recall at the deployed confidence):", "",
                  "| Model | Clean | Low light | Motion blur |", "|---|---|---|---|"]
        for m, rows in full["coco_models_on_rod_test"].items():
            lines.append(f"| {m} | {f(rows['clean']['recall'])} | {f(rows['low_light']['recall'])} | {f(rows['motion_blur']['recall'])} |")
    lines += ["", "Classes marked unreliable:"] + [f"- {n}: {'; '.join(g['why_not'])}" for n, g in r["classes"].items() if g["why_not"]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
