"""
Field dataset from the glasses' own camera: extract frames from recordings, then score models on
the frames you annotated. This is the evidence COCO and ROD photographs cannot give.

1. Record on the Pi (service stopped), 640x480 like the live pipeline, one folder per session
   (a session = one place and time; never split a session between tuning and testing):
       rpicam-vid -t 60s --width 640 --height 480 --framerate 30 --codec libav -o recordings/S01_corridor/clip01.mp4
   Next to each clip, <clip>.events.json (format in evaluate_sequences.py) may list
   "conditions": ["indoor", "dark", "blurred", "crowded", "occluded", "outdoor", "bright"].

2. Extract frames (every --every seconds) into a YOLO-style folder:
       python scripts/evaluation/field_dataset.py extract --recordings recordings --out datasets/field --every 1.0
   Frames are named <session>__<clip>__<seconds>.jpg; frames.csv carries session and conditions.

3. Annotate datasets/field/images with any YOLO-format tool (CVAT, Label Studio, labelImg) using
   the class list written to datasets/field/classes.txt (COCO hazards + experimental hazards).
   Label every instance of every listed class in a frame; leave other objects unlabelled.
   An image with an empty .txt is a reviewed frame with nothing to label; an image with NO .txt is
   treated as not annotated yet and skipped.

4. Score, old and new models on identical frames:
       python scripts/evaluation/field_dataset.py score --data datasets/field \
           --model yolo11n=models/exported/yolo11n/yolo11n_416_ncnn_model \
           --model yolo11s=models/exported/yolo11s/yolo11s_416_ncnn_model \
           --hazard models/exported/hazard/hazard_yolo11n_416_ncnn_model --out benchmarks/results/field
   Per class precision/recall, critical-hazard false-negative rate, and both per condition and per
   session. Confidence is the deployed one (0.40 COCO; the hazard report's value for the specialist).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts" / "evaluation"))

import evaluate_accuracy as ea  # noqa: E402

COCO_FIELD = ["person", "bicycle", "car", "motorcycle", "bus", "truck", "dog", "chair", "couch", "dining table",
              "bench", "bed", "traffic light", "stop sign", "fire hydrant", "backpack", "suitcase", "potted plant"]
HAZARD_FIELD = ["stairs", "pole", "manhole", "guard rail", "trash bin", "traffic cone", "traffic barrel",
                "plant pot", "electrical box", "bicycle rack", "tree"]
CLASSES = COCO_FIELD + HAZARD_FIELD
# Missing one of these is a critical false negative.
CRITICAL = {"person", "bicycle", "car", "motorcycle", "bus", "truck", "stairs", "manhole"}


def extract(args):
    out = args.out
    (out / "images").mkdir(parents=True, exist_ok=True)
    (out / "labels").mkdir(parents=True, exist_ok=True)
    (out / "classes.txt").write_text("\n".join(CLASSES) + "\n")
    rows = []
    for video in sorted(args.recordings.rglob("*")):
        if video.suffix.lower() not in (".mp4", ".mkv", ".avi", ".h264", ".mov"):
            continue
        session = video.parent.name if video.parent != args.recordings else video.stem
        meta_file = video.with_suffix(video.suffix + ".events.json")
        meta_file = meta_file if meta_file.is_file() else video.with_suffix(".events.json")
        conditions = json.loads(meta_file.read_text()).get("conditions", []) if meta_file.is_file() else []
        cap = cv2.VideoCapture(str(video))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        step = max(1, round(args.every * fps))
        i = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if i % step == 0:
                name = f"{session}__{video.stem}__{i / fps:07.2f}.jpg"
                cv2.imwrite(str(out / "images" / name), frame)
                rows.append({"image": name, "session": session, "clip": video.stem, "t": round(i / fps, 2),
                             "conditions": ";".join(conditions)})
            i += 1
        cap.release()
    with open(out / "frames.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["image", "session", "clip", "t", "conditions"])
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} frames from {len({r['session'] for r in rows})} sessions -> {out}")


def load_model(spec, device, threads):
    from basira.inference.model_manager import ModelManager
    manager = ModelManager(input_size=416, device=device, threads=threads, warmup_runs=1, logger=lambda *_: None)
    info = manager.load(spec)
    return manager, info


def predictions(manager, info, img, conf):
    size = info.input_size
    h, w = img.shape[:2]
    result = manager.predict(cv2.resize(img, (size, size)), conf=conf, max_det=100)
    sx, sy = w / size, h / size
    index = {n: i for i, n in enumerate(CLASSES)}
    return [(index[d.label], d.confidence, (d.bbox_xyxy[0] * sx, d.bbox_xyxy[1] * sy, d.bbox_xyxy[2] * sx, d.bbox_xyxy[3] * sy))
            for d in result.detections if d.label in index]


def summarise(records, counts, images):
    per = {}
    for cid, name in enumerate(CLASSES):
        if counts.get(cid) or any(c == cid for c, _, _ in records):
            m = ea.metrics_at(records, counts, {cid}, 0.0, images)
            per[name] = {k: m[k] for k in ("objects", "tp", "fp", "fn", "precision", "recall")}
    crit = {i for i, n in enumerate(CLASSES) if n in CRITICAL}
    cm = ea.metrics_at(records, counts, crit, 0.0, images)
    return {"images": images, "classes": per,
            "critical": {"objects": cm["objects"], "missed": cm["fn"], "false_negative_rate": cm["false_negative_rate"]}}


def score(args):
    frames = {}
    with open(args.data / "frames.csv", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            frames[row["image"]] = row
    annotated = [n for n in frames if (args.data / "labels" / Path(n).with_suffix(".txt")).is_file()]
    if not annotated:
        sys.exit("no annotated frames yet (labels/*.txt)")
    names = (args.data / "classes.txt").read_text().split("\n")
    if [n for n in names if n] != CLASSES:
        sys.exit("classes.txt differs from this script's class list; re-extract or fix the mapping")
    hazard = None
    if args.hazard:
        from basira.perception.hazard_specialist import load_report
        report = load_report(args.hazard_report) or {}
        hazard = (*load_model(args.hazard, args.device, args.threads), float(report.get("confidence") or 0.40))
    results = {"frames_annotated": len(annotated), "sessions": sorted({frames[n]["session"] for n in annotated}),
               "measured_on": args.machine, "models": {}}
    for spec in args.model:
        name, path = spec.split("=", 1)
        manager, info = load_model(path, args.device, args.threads)
        groups = defaultdict(lambda: ([], defaultdict(int), [0]))
        for image in annotated:
            img = cv2.imread(str(args.data / "images" / image))
            h, w = img.shape[:2]
            gts = ea.read_labels(args.data / "images" / image, w, h)
            dets = predictions(manager, info, img, args.conf)
            if hazard:
                dets += predictions(hazard[0], hazard[1], img, hazard[2])
            records, counts, _ = ea._match_at(dets, gts, w * h, ea.IOU_MATCH)
            keys = ["all", "session:" + frames[image]["session"]]
            keys += ["condition:" + c for c in frames[image]["conditions"].split(";") if c]
            for key in keys:
                g = groups[key]
                g[0].extend(records)
                for k, v in counts.items():
                    g[1][k] += v
                g[2][0] += 1
        results["models"][name + (" + hazard" if hazard else "")] = {
            key: summarise(rec, cnt, n[0]) for key, (rec, cnt, n) in sorted(groups.items())}
        manager.close()
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "field_results.json").write_text(json.dumps(results, indent=2, default=lambda v: None))
    for model, groups in results["models"].items():
        c = groups["all"]["critical"]
        print(f"{model}: critical missed {c['missed']}/{c['objects']} (FNR {c['false_negative_rate']:.3f})")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--recordings", type=Path, required=True)
    e.add_argument("--out", type=Path, default=ROOT / "datasets" / "field")
    e.add_argument("--every", type=float, default=1.0)
    s = sub.add_parser("score")
    s.add_argument("--data", type=Path, default=ROOT / "datasets" / "field")
    s.add_argument("--model", action="append", required=True, help="name=path")
    s.add_argument("--hazard", default="")
    s.add_argument("--hazard-report", default=str(ROOT / "models" / "hazard" / "hazard_classes.json"))
    s.add_argument("--conf", type=float, default=0.40)
    s.add_argument("--device", default="cpu")
    s.add_argument("--threads", type=int, default=3)
    s.add_argument("--machine", default="state where this ran, e.g. 'Raspberry Pi 5' or 'PC'")
    s.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "results" / "field")
    args = ap.parse_args(argv)
    extract(args) if args.cmd == "extract" else score(args)


if __name__ == "__main__":
    main()
