"""
Clothing colour on REAL, human-labelled frames: the measurement the 90 % precision gate needs.
(evaluate_clothing_color.py ranks the methods on synthetic images only.)

No data ships with this script. Frames come from the glasses' own camera (field_dataset.py
extract), from consenting people, labelled by a person. Labels file (CSV, UTF-8, header row):

    image,session,x1,y1,x2,y2,upper,lower,others
    S03_hall__clip01__12.0.jpg,S03_hall,212,40,380,470,blue,black,
    S03_hall__clip01__13.0.jpg,S03_hall,10,60,150,400,patterned,unknown,"300 50 420 470"

  * x1..y2: the person box in frame pixels (what the detector gives; draw it as YOLO would).
  * upper / lower: one of the colour names below, or
      "patterned"   more than one strong colour (the method must stay silent),
      "unknown"     the labeller cannot tell (dark, blurred, hidden): the method must stay silent,
      "not_visible" the region is out of frame (no score either way).
  * others: boxes of other people/objects in the frame, "x1 y1 x2 y2" separated by ";".
  * session: one place and time. Tune thresholds on some sessions and report on OTHERS
    (--report-sessions), never on frames from a session used for tuning.

    python scripts/evaluation/evaluate_clothing_real.py --images datasets/clothing/images \
        --labels datasets/clothing/labels.csv --methods hsv lab --out benchmarks/results/clothing_real

Measures, per method and per region (upper/lower):
  * macro precision: mean over colours of (correct claims of that colour / claims of that colour).
    Colours with fewer than --min-class-claims claims are listed but left out of the mean, and
    the report says how many were left out;
  * recall per colour: correct claims / regions labelled that colour;
  * claim rate on clear regions: a method that is silent on everything hard has high precision
    and a low claim rate; both are reported side by side so that cannot pass unnoticed;
  * unknown rejection: share of "patterned"/"unknown" regions where the method said nothing;
  * time per person (this machine; the Pi must be measured on the Pi).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from basira.perception.clothing_color import CLOTHING_COLORS, describe_clothing  # noqa: E402

SILENT_LABELS = {"patterned", "unknown"}
SKIP_LABELS = {"not_visible", ""}


def read_labels(path):
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        for n, row in enumerate(csv.DictReader(f), start=2):
            try:
                box = tuple(float(row[k]) for k in ("x1", "y1", "x2", "y2"))
            except (KeyError, ValueError):
                raise SystemExit(f"{path}:{n}: x1, y1, x2, y2 must be numbers")
            others = []
            for part in (row.get("others") or "").split(";"):
                if part.strip():
                    values = part.split()
                    if len(values) != 4:
                        raise SystemExit(f"{path}:{n}: each 'others' box needs 4 numbers")
                    others.append(tuple(float(v) for v in values))
            labels = {}
            for region in ("upper", "lower"):
                label = (row.get(region) or "").strip().lower()
                if label not in CLOTHING_COLORS and label not in SILENT_LABELS | SKIP_LABELS:
                    raise SystemExit(f"{path}:{n}: unknown {region} label {label!r} "
                                     f"(colours: {', '.join(CLOTHING_COLORS)}; or patterned/unknown/not_visible)")
                labels[region] = label
            rows.append({"image": row["image"], "session": row.get("session") or "", "box": box,
                         "others": others, **labels})
    return rows


def score(records, min_class_claims):
    """records: (truth, predicted or None). Returns the measures above."""
    claims, correct, truth_count = Counter(), Counter(), Counter()
    clear = silent_ok = silent_total = clear_claims = 0
    confusion = defaultdict(Counter)
    for truth, pred in records:
        if truth in SKIP_LABELS:
            continue
        if truth in SILENT_LABELS:
            silent_total += 1
            silent_ok += pred is None
            if pred is not None:
                claims[pred] += 1           # a claim on a region that has no single colour is wrong
                confusion[truth][pred] += 1
            continue
        clear += 1
        truth_count[truth] += 1
        if pred is None:
            confusion[truth]["(silent)"] += 1
            continue
        clear_claims += 1
        claims[pred] += 1
        correct[pred] += pred == truth
        confusion[truth][pred] += 1
    per_class = {}
    for name in CLOTHING_COLORS:
        per_class[name] = {
            "labelled": truth_count[name], "claims": claims[name], "correct": correct[name],
            "precision": correct[name] / claims[name] if claims[name] else None,
            "recall": correct[name] / truth_count[name] if truth_count[name] else None,
        }
    counted = [c for c in per_class.values() if c["claims"] >= min_class_claims]
    all_claims = sum(claims.values())
    return {
        "macro_precision": sum(c["precision"] for c in counted) / len(counted) if counted else None,
        "classes_in_macro": len(counted),
        "classes_left_out": sorted(k for k, c in per_class.items() if 0 < c["claims"] < min_class_claims),
        "micro_precision": sum(correct.values()) / all_claims if all_claims else None,
        "macro_recall": (sum(c["recall"] for c in per_class.values() if c["recall"] is not None)
                         / max(1, sum(1 for c in per_class.values() if c["recall"] is not None))),
        "claim_rate_on_clear": clear_claims / clear if clear else None,
        "unknown_rejection": silent_ok / silent_total if silent_total else None,
        "clear_regions": clear, "silent_regions": silent_total,
        "per_class": per_class,
        "confusion": {k: dict(v) for k, v in confusion.items()},
    }


def run(rows, images, methods, min_share, min_class_claims):
    results = {}
    for method in methods:
        records = {"upper": [], "lower": []}
        times, missing = [], []
        for row in rows:
            frame = cv2.imread(str(images / row["image"]))
            if frame is None:
                missing.append(row["image"])
                continue
            started = time.perf_counter()
            result = describe_clothing(frame, row["box"], row["others"], method=method, min_share=min_share)
            times.append(time.perf_counter() - started)
            records["upper"].append((row["upper"], result.upper.color))
            records["lower"].append((row["lower"], result.lower.color))
        times.sort()
        results[method] = {
            "people": len(times),
            "missing_images": missing,
            "ms_per_person_median": 1000 * times[len(times) // 2] if times else None,
            "ms_per_person_p95": 1000 * times[int(0.95 * (len(times) - 1))] if times else None,
            "upper": score(records["upper"], min_class_claims),
            "lower": score(records["lower"], min_class_claims),
        }
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--images", required=True, type=Path)
    ap.add_argument("--labels", required=True, type=Path)
    ap.add_argument("--methods", nargs="+", default=["hsv", "lab"], choices=["hsv", "lab"])
    ap.add_argument("--min-share", type=float, default=0.55)
    ap.add_argument("--min-class-claims", type=int, default=10)
    ap.add_argument("--report-sessions", nargs="*", default=None,
                    help="score only these sessions (the held-out ones)")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    rows = read_labels(args.labels)
    if args.report_sessions is not None:
        rows = [r for r in rows if r["session"] in set(args.report_sessions)]
    if not rows:
        raise SystemExit("no labelled people to score")
    results = {"labels": str(args.labels), "people": len(rows),
               "sessions": sorted({r["session"] for r in rows}), "min_share": args.min_share,
               "methods": run(rows, args.images, args.methods, args.min_share, args.min_class_claims)}
    text = json.dumps(results, indent=2, ensure_ascii=False)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "clothing_real.json").write_text(text, encoding="utf-8")
    for method, r in results["methods"].items():
        for region in ("upper", "lower"):
            s = r[region]
            fmt = lambda v: "n/a" if v is None else f"{v:.3f}"    # noqa: E731
            print(f"{method:4} {region:5} macro P {fmt(s['macro_precision'])} ({s['classes_in_macro']} classes) "
                  f"recall {fmt(s['macro_recall'])} claim rate {fmt(s['claim_rate_on_clear'])} "
                  f"unknown rejection {fmt(s['unknown_rejection'])}")
        print(f"{method:4} median {r['ms_per_person_median']} ms/person on this machine")
    return results


if __name__ == "__main__":
    main()
