"""
Ground-truth accuracy of Basira's detection path on labelled images.

Runs every image through ModelManager.predict, the call the detector makes, keeps all
detections down to a low confidence, and computes metrics offline at each threshold:

    precision, recall, F1, false positives per image, false-negative rate, AP50, mAP50-95,
    and cross-class duplicates (one object reported as two classes, e.g. car + truck)

The operating confidence is chosen on one half of the images and reported on the other half,
so it is not tuned on its own test data. Results are accuracy only; speed lives in the
benchmark reports. COCO photos are not head-mounted footage, so these numbers show how the
model behaves on held-out photographs, not how it performs on the street.

    python scripts/evaluation/evaluate_accuracy.py --models models/yolo11n.pt --imgsz 320 416 640 \
        --list datasets/coco/val_subset.txt --device cuda --out benchmarks/results/accuracy_windows
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts" / "evaluation"))

from basira.inference.model_manager import ModelManager, prepare_ultralytics_environment  # noqa: E402
from ultralytics_names import COCO_NAMES  # noqa: E402

prepare_ultralytics_environment(ROOT / ".runtime")

# Objects that matter for walking, grouped the way the report discusses them.
GROUPS = {
    "people": ["person"],
    "animals": ["dog", "cat"],
    "vehicles": ["bicycle", "car", "motorcycle", "bus", "truck", "train"],
    "furniture": ["chair", "couch", "dining table", "bench", "bed"],
    "street": ["traffic light", "stop sign", "fire hydrant", "parking meter", "potted plant"],
    "carried": ["backpack", "suitcase", "handbag", "umbrella"],
    "everyday": ["bottle", "cup", "cell phone", "laptop", "book"],
}
HAZARD_CLASSES = GROUPS["people"] + GROUPS["animals"] + GROUPS["vehicles"] + GROUPS["furniture"]
THRESHOLDS = [round(t, 2) for t in np.arange(0.10, 0.96, 0.05)]
LOW_CONF = 0.05
IOU_MATCH = 0.5
IOU_RANGE = [round(0.5 + 0.05 * i, 2) for i in range(10)]   # COCO mAP50-95
DUPLICATE_IOU = 0.7      # two kept boxes of different classes overlapping this much: one object
# An object filling this share of the frame is close enough to matter to someone walking.
# COCO also labels tiny background objects, which would otherwise dominate recall.
NEAR_AREA = 0.05


def read_labels(image_path, width, height):
    """YOLO label file for an image -> list of (class id, x1, y1, x2, y2) in pixels."""
    parts = list(Path(image_path).parts)
    parts[len(parts) - 1 - parts[::-1].index("images")] = "labels"
    label = Path(*parts).with_suffix(".txt")
    boxes = []
    if label.is_file():
        for line in label.read_text().splitlines():
            values = line.split()
            if len(values) < 5:
                continue
            c, x, y, w, h = int(values[0]), *map(float, values[1:5])
            boxes.append((c, (x - w / 2) * width, (y - h / 2) * height,
                          (x + w / 2) * width, (y + h / 2) * height))
    return boxes


# ── Image conditions (synthetic stand-ins for what a walking camera sees) ──
def low_light(img):
    return np.clip((img / 255.0) ** 2.2 * 255 * 0.6, 0, 255).astype(np.uint8)


def overexposed(img):
    return cv2.convertScaleAbs(img, alpha=1.6, beta=60)


def motion_blur(img):
    size = 15
    kernel = np.zeros((size, size), np.float32)
    kernel[size // 2, :] = 1.0 / size
    return cv2.filter2D(img, -1, kernel)


def sensor_noise(img, rng):
    return np.clip(img + rng.normal(0, 25, img.shape), 0, 255).astype(np.uint8)


def jpeg_artifacts(img):
    return cv2.imdecode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 15])[1], cv2.IMREAD_COLOR)


def distant(img):
    """Same scene, half the size, on a grey canvas: every object is twice as far away."""
    h, w = img.shape[:2]
    canvas = np.full_like(img, 114)
    small = cv2.resize(img, (w // 2, h // 2), interpolation=cv2.INTER_AREA)
    canvas[h // 4:h // 4 + h // 2, w // 4:w // 4 + w // 2] = small
    return canvas


def distant_boxes(boxes, width, height):
    return [(c, width / 4 + x1 / 2, height / 4 + y1 / 2, width / 4 + x2 / 2, height / 4 + y2 / 2)
            for c, x1, y1, x2, y2 in boxes]


def occluded(img, boxes, rng):
    """Cover about a third of each labelled object, like a partly hidden obstacle."""
    out = img.copy()
    for _, x1, y1, x2, y2 in boxes:
        w, h = x2 - x1, y2 - y1
        if w < 4 or h < 4:
            continue
        cw, ch = w * 0.6, h * 0.6
        cx = x1 + rng.uniform(0, w - cw)
        cy = y1 + rng.uniform(0, h - ch)
        out[int(cy):int(cy + ch), int(cx):int(cx + cw)] = 114
    return out


CONDITIONS = ("clean", "low_light", "overexposed", "motion_blur", "noise", "jpeg", "distant", "occluded")


def apply_condition(name, img, boxes, rng):
    h, w = img.shape[:2]
    if name == "clean":
        return img, boxes
    if name == "low_light":
        return low_light(img), boxes
    if name == "overexposed":
        return overexposed(img), boxes
    if name == "motion_blur":
        return motion_blur(img), boxes
    if name == "noise":
        return sensor_noise(img, rng), boxes
    if name == "jpeg":
        return jpeg_artifacts(img), boxes
    if name == "distant":
        return distant(img), distant_boxes(boxes, w, h)
    if name == "occluded":
        return occluded(img, boxes, rng), boxes
    raise ValueError(name)


# ── Matching ───────────────────────────────────────────────────────────────
def iou_matrix(a, b):
    a, b = np.asarray(a, np.float32), np.asarray(b, np.float32)
    ix = np.maximum(0, np.minimum(a[:, None, 2], b[None, :, 2]) - np.maximum(a[:, None, 0], b[None, :, 0]))
    iy = np.maximum(0, np.minimum(a[:, None, 3], b[None, :, 3]) - np.maximum(a[:, None, 1], b[None, :, 1]))
    inter = ix * iy
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(area_a[:, None] + area_b[None, :] - inter, 1e-6)


def match_image(dets, gts, frame_area):
    """Greedy matching per class, highest confidence first. Returns (class, confidence, is_tp)
    for every detection, the ground-truth count per class, (class, confidence it was found at,
    0 if missed) for each near object, records at every IoU of IOU_RANGE, and the
    cross-class duplicate pairs as (confidence of the weaker box)."""
    base = _match_at(dets, gts, frame_area, IOU_MATCH)
    by_iou = {t: _match_at(dets, gts, frame_area, t)[0] for t in IOU_RANGE}
    return (*base, by_iou, cross_class_duplicates(dets))


def cross_class_duplicates(dets):
    """min(confidence) of each pair of boxes with different classes and IoU >= DUPLICATE_IOU."""
    if len(dets) < 2:
        return []
    boxes = [d[2] for d in dets]
    ious = iou_matrix(boxes, boxes)
    pairs = []
    for i in range(len(dets)):
        for j in range(i + 1, len(dets)):
            if dets[i][0] != dets[j][0] and ious[i, j] >= DUPLICATE_IOU:
                pairs.append(min(dets[i][1], dets[j][1]))
    return pairs


def _match_at(dets, gts, frame_area, iou_match):
    records = []
    near = []
    counts = defaultdict(int)
    by_class = defaultdict(list)
    for g in gts:
        by_class[g[0]].append(g[1:])
        counts[g[0]] += 1
    det_by_class = defaultdict(list)
    for class_id, confidence, box in dets:
        det_by_class[class_id].append((confidence, box))
    matched = {}
    for class_id, items in det_by_class.items():
        items.sort(key=lambda d: -d[0])
        truth = by_class.get(class_id, [])
        if not truth:
            records += [(class_id, c, False) for c, _ in items]
            continue
        found_at = [0.0] * len(truth)
        ious = iou_matrix([b for _, b in items], truth)
        taken = np.zeros(len(truth), bool)
        for i, (confidence, _) in enumerate(items):
            row = np.where(taken, -1.0, ious[i])
            j = int(row.argmax())
            hit = row[j] >= iou_match
            if hit:
                taken[j] = True
                found_at[j] = confidence
            records.append((class_id, confidence, bool(hit)))
        matched[class_id] = found_at
    for class_id, truth in by_class.items():
        found_at = matched.get(class_id, [0.0] * len(truth))
        for box, confidence in zip(truth, found_at):
            if (box[2] - box[0]) * (box[3] - box[1]) / frame_area >= NEAR_AREA:
                near.append((class_id, confidence))
    return records, counts, near


def metrics_at(records, counts, class_ids, threshold, images):
    tp = sum(1 for c, conf, hit in records if c in class_ids and conf >= threshold and hit)
    fp = sum(1 for c, conf, hit in records if c in class_ids and conf >= threshold and not hit)
    total = sum(counts.get(c, 0) for c in class_ids)
    fn = total - tp
    precision = tp / (tp + fp) if tp + fp else float("nan")
    recall = tp / total if total else float("nan")
    f1 = 2 * precision * recall / (precision + recall) if tp else 0.0
    return {"threshold": threshold, "tp": tp, "fp": fp, "fn": fn, "objects": total,
            "precision": precision, "recall": recall, "f1": f1,
            "false_negative_rate": fn / total if total else float("nan"),
            "false_positives_per_image": fp / images if images else float("nan")}


def average_precision(records, counts, class_id):
    """Area under the precision envelope (all-point interpolation), IoU 0.5."""
    total = counts.get(class_id, 0)
    items = sorted(((conf, hit) for c, conf, hit in records if c == class_id), key=lambda r: -r[0])
    if not total or not items:
        return float("nan") if not total else 0.0
    hits = np.array([h for _, h in items], float)
    tp = np.cumsum(hits)
    recall = np.concatenate(([0.0], tp / total, [tp[-1] / total]))
    precision = np.concatenate(([1.0], tp / np.arange(1, len(tp) + 1), [0.0]))
    precision = np.maximum.accumulate(precision[::-1])[::-1]
    return float(np.sum((recall[1:] - recall[:-1]) * precision[1:]))


def evaluate_images(manager, images, condition, preprocess, seed, agnostic=False):
    """All (record list, counts) per image, for one condition and preprocessing mode."""
    rng = np.random.default_rng(seed)
    per_image = []
    size = manager.info.input_size
    for path in images:
        img = cv2.imread(str(path))
        if img is None:
            continue
        h, w = img.shape[:2]
        gts = read_labels(path, w, h)
        img, gts = apply_condition(condition, img, gts, rng)
        if preprocess == "squash":
            result = manager.predict(cv2.resize(img, (size, size)), conf=LOW_CONF, max_det=100, agnostic=agnostic)
            sx, sy = w / size, h / size
            dets = [(d.class_id, d.confidence, (d.bbox_xyxy[0] * sx, d.bbox_xyxy[1] * sy,
                                                d.bbox_xyxy[2] * sx, d.bbox_xyxy[3] * sy))
                    for d in result.detections]
        else:
            result = manager.predict(img, conf=LOW_CONF, max_det=100, agnostic=agnostic)
            dets = [(d.class_id, d.confidence, d.bbox_xyxy) for d in result.detections]
        per_image.append(match_image(dets, gts, w * h))
    return per_image


def combine(per_image):
    records, counts = [], defaultdict(int)
    for r, c, *_ in per_image:
        records += r
        for k, v in c.items():
            counts[k] += v
    return records, counts


def near_recall(per_image, class_ids, threshold):
    found = [conf for _, _, near, *_ in per_image for c, conf in near if c in class_ids]
    if not found:
        return float("nan"), 0
    return sum(1 for conf in found if conf >= threshold) / len(found), len(found)


def summarise(per_image, operating_conf):
    records, counts = combine(per_image)
    images = len(per_image)
    ids = {n: i for i, n in enumerate(COCO_NAMES)}
    hazard = {ids[n] for n in HAZARD_CLASSES}
    aps = [average_precision(records, counts, c) for c in range(len(COCO_NAMES)) if counts.get(c)]
    present = [c for c in range(len(COCO_NAMES)) if counts.get(c)]
    ap_range = []
    for t in IOU_RANGE:
        recs = [r for item in per_image for r in item[3][t]]
        ap_range.append(np.mean([average_precision(recs, counts, c) for c in present]))
    duplicates = sum(1 for item in per_image for conf in item[4] if conf >= operating_conf)
    out = {
        "images": images,
        "mAP50_all_classes": float(np.mean(aps)) if aps else float("nan"),
        "mAP50_95_all_classes": float(np.mean(ap_range)) if present else float("nan"),
        "cross_class_duplicates_per_100_images": 100 * duplicates / images if images else float("nan"),
        "hazard": metrics_at(records, counts, hazard, operating_conf, images),
        "near_hazard_recall": near_recall(per_image, hazard, operating_conf)[0],
        "near_hazard_objects": near_recall(per_image, hazard, operating_conf)[1],
        "groups": {g: metrics_at(records, counts, {ids[n] for n in names}, operating_conf, images)
                   for g, names in GROUPS.items()},
        "classes": {n: {**metrics_at(records, counts, {ids[n]}, operating_conf, images),
                        "near_recall": near_recall(per_image, {ids[n]}, operating_conf)[0],
                        "AP50": average_precision(records, counts, ids[n])}
                    for names in GROUPS.values() for n in names},
    }
    return out


def choose_threshold(per_image, min_precision):
    """Highest-recall threshold on the tuning half that keeps hazard precision acceptable."""
    records, counts = combine(per_image)
    ids = {n: i for i, n in enumerate(COCO_NAMES)}
    hazard = {ids[n] for n in HAZARD_CLASSES}
    sweep = [metrics_at(records, counts, hazard, t, len(per_image)) for t in THRESHOLDS]
    allowed = [s for s in sweep if s["precision"] >= min_precision]
    best = max(allowed or sweep, key=lambda s: s["recall"] if allowed else s["f1"])
    return best["threshold"], sweep


def fmt(v, d=3):
    return "n/a" if v is None or v != v else f"{v:.{d}f}"


def run(args):
    from basira.utils.performance_monitor import collect_environment

    list_file = Path(args.list)
    images = [list_file.parent / line.strip()
              for line in list_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.limit:
        images = images[:args.limit]
    tune, test = images[0::2], images[1::2]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    env = collect_environment()
    (out / "environment.json").write_text(json.dumps(env, indent=2, default=str), encoding="utf-8")

    report = {"host": env["host_label"], "dataset": args.list, "images_total": len(images),
              "tuning_images": len(tune), "test_images": len(test), "min_precision": args.min_precision,
              "iou_match": IOU_MATCH, "runs": []}
    for model in args.models:
        for imgsz in args.imgsz:
            manager = ModelManager(input_size=imgsz, device=args.device, warmup_runs=1, logger=lambda *_: None)
            info = manager.load(model)
            for preprocess in args.preprocess:
              for nms in args.nms:
                agnostic = nms == "agnostic"
                started = time.time()
                tuning = evaluate_images(manager, tune, "clean", preprocess, 1, agnostic)
                threshold, sweep = choose_threshold(tuning, args.min_precision)
                entry = {"model": Path(model).name, "format": info.format, "input_size": info.input_size,
                         "preprocess": preprocess, "nms": nms, "chosen_confidence": threshold,
                         "sweep_on_tuning_half": sweep, "conditions": {}}
                first = preprocess == args.preprocess[0] and nms == args.nms[0]
                conditions = args.conditions if first else ["clean"]
                clean = None
                for condition in conditions:
                    per_image = evaluate_images(manager, test, condition, preprocess, 2, agnostic)
                    if condition == "clean":
                        clean = per_image
                    entry["conditions"][condition] = summarise(per_image, threshold)
                    c = entry["conditions"][condition]
                    hazard = c["hazard"]
                    print(f"{Path(model).name} {info.input_size}px {preprocess} nms={nms} {condition}: conf {threshold} "
                          f"P {fmt(hazard['precision'])} R {fmt(hazard['recall'])} "
                          f"mAP50 {fmt(c['mAP50_all_classes'])} mAP50-95 {fmt(c['mAP50_95_all_classes'])} "
                          f"dup/100 {fmt(c['cross_class_duplicates_per_100_images'], 1)}", flush=True)
                # What the shipped default of 0.85 costs, on the same test images.
                for legacy in args.compare_conf:
                    summary = summarise(clean or evaluate_images(manager, test, "clean", preprocess, 2, agnostic), legacy)
                    entry.setdefault("legacy_confidence", {})[str(legacy)] = {
                        **summary["hazard"], "near_hazard_recall": summary["near_hazard_recall"]}
                entry["seconds"] = round(time.time() - started, 1)
                report["runs"].append(entry)
                (out / "accuracy_results.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            manager.close()
    write_markdown(out, report)
    print(f"Results: {out / 'accuracy_summary.md'}")


def write_markdown(out, report):
    lines = [
        f"# Basira detection accuracy — {report['host']}",
        "",
        f"Dataset: {report['dataset']}. {report['images_total']} images: {report['tuning_images']} choose the "
        f"confidence (hazard precision >= {report['min_precision']}), the other {report['test_images']} are reported "
        f"below. Match rule: same class, IoU >= {report['iou_match']}.",
        "",
        "Hazard classes: " + ", ".join(HAZARD_CLASSES) + ".",
        "",
        "COCO photographs are not head-mounted footage. These are model-level results, not field accuracy.",
        "",
        "## Model, input size and preprocessing (clean test images)",
        "",
        f"Near = objects covering at least {NEAR_AREA:.0%} of the frame.",
        "",
        "| Model | Runtime | Input | Preprocess | NMS | Conf | mAP50 (80) | mAP50-95 (80) | Hazard P | Hazard R | Near R | Hazard F1 | FN rate | FP / image | Dup / 100 img |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in report["runs"]:
        c = r["conditions"]["clean"]
        h = c["hazard"]
        lines.append(f"| {r['model']} | {r['format']} | {r['input_size']} | {r['preprocess']} | {r.get('nms', 'class')} | {r['chosen_confidence']} | "
                     f"{fmt(c['mAP50_all_classes'])} | {fmt(c.get('mAP50_95_all_classes'))} | {fmt(h['precision'])} | {fmt(h['recall'])} | "
                     f"{fmt(c['near_hazard_recall'])} | {fmt(h['f1'])} | "
                     f"{fmt(h['false_negative_rate'])} | {fmt(h['false_positives_per_image'], 2)} | "
                     f"{fmt(c.get('cross_class_duplicates_per_100_images'), 1)} |")
    legacy = [(r, k, v) for r in report["runs"] for k, v in r.get("legacy_confidence", {}).items()]
    if legacy:
        lines += ["", "## Effect of the original 0.85 confidence default", "",
                  "| Model | Input | Conf | Hazard P | Hazard R | Near R | FN rate |", "|---|---|---|---|---|---|---|"]
        for r, k, v in legacy:
            lines.append(f"| {r['model']} | {r['input_size']} | {k} | {fmt(v['precision'])} | {fmt(v['recall'])} | "
                         f"{fmt(v['near_hazard_recall'])} | {fmt(v['false_negative_rate'])} |")
    for r in report["runs"]:
        if len(r["conditions"]) < 2:
            continue
        lines += ["", f"## Image conditions: {r['model']} {r['input_size']}px, conf {r['chosen_confidence']}", "",
                  "| Condition | Hazard P | Hazard R | Near R | FN rate | FP / image | person R | car R | chair R |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for name, c in r["conditions"].items():
            h = c["hazard"]
            lines.append(f"| {name} | {fmt(h['precision'])} | {fmt(h['recall'])} | {fmt(c['near_hazard_recall'])} | {fmt(h['false_negative_rate'])} | "
                         f"{fmt(h['false_positives_per_image'], 2)} | {fmt(c['classes']['person']['recall'])} | "
                         f"{fmt(c['classes']['car']['recall'])} | {fmt(c['classes']['chair']['recall'])} |")
        lines += ["", f"## Per class: {r['model']} {r['input_size']}px, clean, conf {r['chosen_confidence']}", "",
                  "| Class | Objects | Precision | Recall | Near R | F1 | FN rate | AP50 |", "|---|---|---|---|---|---|---|---|"]
        for name, m in r["conditions"]["clean"]["classes"].items():
            lines.append(f"| {name} | {m['objects']} | {fmt(m['precision'])} | {fmt(m['recall'])} | {fmt(m['near_recall'])} | {fmt(m['f1'])} | "
                         f"{fmt(m['false_negative_rate'])} | {fmt(m['AP50'])} |")
    (out / "accuracy_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=["models/yolo11n.pt"])
    ap.add_argument("--imgsz", nargs="+", type=int, default=[320])
    ap.add_argument("--preprocess", nargs="+", default=["letterbox"], choices=("letterbox", "squash"))
    ap.add_argument("--conditions", nargs="+", default=list(CONDITIONS), choices=CONDITIONS)
    ap.add_argument("--list", default="datasets/coco/val_subset.txt")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--device", default="auto")
    ap.add_argument("--min-precision", type=float, default=0.85)
    ap.add_argument("--compare-conf", nargs="*", type=float, default=[0.85])
    ap.add_argument("--out", default="benchmarks/results/accuracy")
    ap.add_argument("--nms", nargs="+", default=["class"], choices=("class", "agnostic"),
                    help="NMS per class (Ultralytics default, the shipped behaviour) or class-agnostic")
    run(ap.parse_args())


if __name__ == "__main__":
    main()
