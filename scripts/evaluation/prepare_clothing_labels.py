"""
Clothing colour labelling workflow, step 2 of 3: pre-fill the labels file with person boxes found
by the SAME detector and preprocessing as the glasses (runtime_predict), so the labeller only types
colours. Nothing is guessed about colour: the upper/lower columns are left empty.

1. Record and extract frames from the glasses (consenting people, one session = one place and time):
       python scripts/evaluation/field_dataset.py extract --recordings recordings --out datasets/clothing --every 1.0
2. Pre-fill boxes (this script; on the Pi or the dev PC with the same model):
       python scripts/evaluation/prepare_clothing_labels.py --images datasets/clothing/images \
           --out datasets/clothing/labels.csv
3. Open labels.csv in a spreadsheet. For each row type `upper` and `lower`: a colour name
   (red orange yellow green blue purple pink brown black white gray), or patterned / unknown /
   not_visible. Delete rows that are not a real person. Then score with evaluate_clothing_real.py.

Rows already in the output are kept (the script only adds frames not yet listed), so labelling
can continue across sessions. The session is the part of the file name before "__"
(field_dataset.py naming).
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

FIELDS = ["image", "session", "x1", "y1", "x2", "y2", "upper", "lower", "others"]
IMAGE_EXT = {".jpg", ".jpeg", ".png"}


def person_rows(image_name, boxes):
    """One row per person; every other detected box goes into 'others' so its pixels are excluded."""
    session = image_name.split("__", 1)[0] if "__" in image_name else ""
    rows = []
    for i, (label, box) in enumerate(boxes):
        if label != "person":
            continue
        others = ";".join(" ".join(str(round(v)) for v in b) for j, (_, b) in enumerate(boxes) if j != i)
        rows.append({"image": image_name, "session": session, "x1": round(box[0]), "y1": round(box[1]),
                     "x2": round(box[2]), "y2": round(box[3]), "upper": "", "lower": "", "others": others})
    return rows


def detect_all(images, detect):
    """detect(path) -> [(label, (x1, y1, x2, y2))]."""
    rows = []
    for path in images:
        rows.extend(person_rows(path.name, detect(path)))
    return rows


def runtime_detector():
    import cv2
    from basira.config import Config
    from basira.inference.detection import runtime_predict
    from basira.inference.model_manager import ModelManager
    models = ModelManager(input_size=Config.INPUT_SIZE, device=Config.DEVICE, threads=Config.INFERENCE_THREADS)
    models.load(Config.MODEL_PATH, Config.MODEL_BACKEND)

    def detect(path):
        frame = cv2.imread(str(path))
        if frame is None:
            return []
        _, boxes = runtime_predict(models, frame, conf=Config.CONFIDENCE)
        return [(d.label, tuple(d.bbox_xyxy)) for d in boxes]
    return detect


def main(argv=None, detect=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--images", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    existing = []
    if args.out.exists():
        with open(args.out, newline="", encoding="utf-8") as f:
            existing = list(csv.DictReader(f))
    done = {r["image"] for r in existing}
    images = sorted(p for p in args.images.iterdir() if p.suffix.lower() in IMAGE_EXT and p.name not in done)
    rows = detect_all(images, detect or runtime_detector())
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(existing + rows)
    print(f"{len(images)} new frame(s), {len(rows)} person row(s) added; {len(existing) + len(rows)} rows in {args.out}")
    return rows


if __name__ == "__main__":
    main()
