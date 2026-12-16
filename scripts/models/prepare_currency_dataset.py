"""
Egyptian banknote dataset: inventory, then a leak-free classification split.
Plan and gates: audit_reports/BASIRA_CURRENCY_TRAINING_PLAN.md. Nothing is downloaded here.

Input layout (only what you have collected or approved; nothing is invented):

    datasets/egp_raw/
      own/<class>/<note>__<session>/*.jpg     own photographs; <note> = a private id of the
                                              physical note (serial suffix), <session> = place+day
      public/<source>/<class>/*.jpg           an APPROVED public dataset, already cropped to notes
      SOURCES.csv                             source,url,licence,approved_by,approved_on

Classes (plan §2): egp_5, egp_10_paper, egp_10_polymer, egp_20_paper, egp_20_polymer, egp_50,
egp_100, egp_200, egp_small, not_a_note, other_currency.

    # 1. Inventory only: counts per class / note / session against the plan's minima. Writes nothing.
    python scripts/models/prepare_currency_dataset.py --raw datasets/egp_raw --inventory

    # 2. Build datasets/egp_notes/{train,val,test}/<class>/ (ImageFolder; YOLO-cls reads it).
    python scripts/models/prepare_currency_dataset.py --raw datasets/egp_raw --out datasets/egp_notes

Rules enforced:
  * a public source without a licence row in SOURCES.csv is refused, not skipped silently;
  * public images go to train only (never val or test);
  * own photographs are grouped by physical note AND session, and near-identical images (64-bit
    difference hash) join one group, so a group never straddles two splits;
  * the manifest records every file's SHA-256, its group, and any cross-split near-duplicate left
    (must be 0; the build fails otherwise).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare_hazard_dataset import UnionFind, dhash, near_duplicate_pairs  # noqa: E402

CLASSES = ("egp_5", "egp_10_paper", "egp_10_polymer", "egp_20_paper", "egp_20_polymer", "egp_50",
           "egp_100", "egp_200", "egp_small", "not_a_note", "other_currency")
NOTE_CLASSES = CLASSES[:9]
SPLITS = {"train": 0.70, "val": 0.15, "test": 0.15}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
HAMMING_MAX = 4

# Plan §5 minima.
MIN_TRAIN_VAL_PER_CLASS = 300
MIN_NOTES_PER_CLASS = 5
MIN_SESSIONS_PER_CLASS = 3
MIN_NEGATIVES = 1500


def read_sources(raw):
    path = raw / "SOURCES.csv"
    if not path.exists():
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {r["source"]: r for r in csv.DictReader(f) if (r.get("licence") or "").strip()}


def collect(raw):
    """Every image with its class, origin and grouping keys. Raises on unknown classes and on
    public sources without a recorded licence."""
    images, problems = [], []
    own = raw / "own"
    if own.is_dir():
        for class_dir in sorted(p for p in own.iterdir() if p.is_dir()):
            if class_dir.name not in CLASSES:
                problems.append(f"unknown class folder {class_dir}")
                continue
            for group_dir in sorted(p for p in class_dir.iterdir() if p.is_dir()):
                note, _, session = group_dir.name.partition("__")
                if not session:
                    problems.append(f"{group_dir}: name it <note>__<session>")
                    continue
                for img in sorted(group_dir.iterdir()):
                    if img.suffix.lower() in IMAGE_EXT:
                        images.append({"path": img, "cls": class_dir.name, "origin": "own",
                                       "note": f"{class_dir.name}/{note}", "session": session})
    sources = read_sources(raw)
    public = raw / "public"
    if public.is_dir():
        for source_dir in sorted(p for p in public.iterdir() if p.is_dir()):
            if source_dir.name not in sources:
                problems.append(f"public source {source_dir.name!r} has no licence row in SOURCES.csv")
                continue
            for class_dir in sorted(p for p in source_dir.iterdir() if p.is_dir()):
                if class_dir.name not in CLASSES:
                    problems.append(f"unknown class folder {class_dir}")
                    continue
                for img in sorted(class_dir.iterdir()):
                    if img.suffix.lower() in IMAGE_EXT:
                        images.append({"path": img, "cls": class_dir.name, "origin": f"public:{source_dir.name}",
                                       "note": None, "session": None})
    return images, problems, sources


def inventory(images):
    by_class = defaultdict(lambda: {"own": 0, "public": 0, "notes": set(), "sessions": set()})
    for im in images:
        c = by_class[im["cls"]]
        c["own" if im["origin"] == "own" else "public"] += 1
        if im["note"]:
            c["notes"].add(im["note"])
            c["sessions"].add(im["session"])
    rows, gaps = [], []
    for name in CLASSES:
        c = by_class[name]
        row = {"class": name, "own": c["own"], "public": c["public"], "notes": len(c["notes"]),
               "sessions": len(c["sessions"])}
        rows.append(row)
        if name in NOTE_CLASSES and name != "egp_small":
            if c["own"] + c["public"] < MIN_TRAIN_VAL_PER_CLASS:
                gaps.append(f"{name}: {c['own'] + c['public']} images < {MIN_TRAIN_VAL_PER_CLASS}")
            if len(c["notes"]) < MIN_NOTES_PER_CLASS:
                gaps.append(f"{name}: {len(c['notes'])} physical notes < {MIN_NOTES_PER_CLASS}")
            if len(c["sessions"]) < MIN_SESSIONS_PER_CLASS:
                gaps.append(f"{name}: {len(c['sessions'])} sessions < {MIN_SESSIONS_PER_CLASS}")
    negatives = by_class["not_a_note"]["own"] + by_class["not_a_note"]["public"]
    if negatives < MIN_NEGATIVES:
        gaps.append(f"not_a_note: {negatives} images < {MIN_NEGATIVES}")
    return rows, gaps


def group_images(images, hashes, max_bits):
    """Own images: one group per (note, session), merged by near-duplicate pixels across groups.
    Public images: near-duplicates of an own image join that image's group (so they can only be
    used where it is), otherwise their own singleton group."""
    uf = UnionFind(len(images))
    first = {}
    for i, im in enumerate(images):
        if im["origin"] == "own":
            key = (im["note"], im["session"])
            if key in first:
                uf.union(first[key], i)
            else:
                first[key] = i
    valid = [i for i, h in enumerate(hashes) if h is not None]
    for a, b in near_duplicate_pairs([hashes[i] for i in valid], max_bits):
        uf.union(valid[a], valid[b])
    groups = defaultdict(list)
    for i in range(len(images)):
        groups[uf.find(i)].append(i)
    return groups


def assign(groups, images, seed):
    rng = random.Random(seed)
    assignment = {}
    have = defaultdict(Counter)
    totals = Counter(im["cls"] for im in images if im["origin"] == "own")
    order = list(groups)
    rng.shuffle(order)
    for g in order:
        members = groups[g]
        if any(images[i]["origin"] != "own" for i in members):
            assignment[g] = "train"            # public data, or own data mixed with it: train only
            continue
        cls = Counter(images[i]["cls"] for i in members).most_common(1)[0][0]
        deficit = {s: SPLITS[s] * totals[cls] - have[s][cls] for s in SPLITS}
        split = max(deficit, key=lambda s: (deficit[s], rng.random()))
        assignment[g] = split
        have[split][cls] += len(members)
    return assignment


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--inventory", action="store_true", help="count and check only; write nothing")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--hamming", type=int, default=HAMMING_MAX)
    args = ap.parse_args(argv)

    images, problems, sources = collect(args.raw)
    rows, gaps = inventory(images)
    print(f"{'class':16} {'own':>6} {'public':>7} {'notes':>6} {'sessions':>8}")
    for r in rows:
        print(f"{r['class']:16} {r['own']:6} {r['public']:7} {r['notes']:6} {r['sessions']:8}")
    for p in problems:
        print("PROBLEM:", p)
    for g in gaps:
        print("BELOW PLAN MINIMUM:", g)
    if args.inventory:
        return {"rows": rows, "gaps": gaps, "problems": problems}
    if problems:
        raise SystemExit("fix the problems above first")
    if not args.out:
        raise SystemExit("--out is required to build")
    if not images:
        raise SystemExit("no images")

    hashes = [dhash(im["path"]) for im in images]
    groups = group_images(images, hashes, args.hamming)
    assignment = assign(groups, images, args.seed)
    split_of = {i: assignment[g] for g, members in groups.items() for i in members}
    group_of = {i: min(members) for members in groups.values() for i in members}

    # Cross-split near-duplicates after grouping: 0 by construction; checked, not assumed.
    leaks = [(a, b) for a, b in near_duplicate_pairs([h or 0 for h in hashes], args.hamming)
             if hashes[a] is not None and hashes[b] is not None and split_of[a] != split_of[b]]
    if leaks:
        raise SystemExit(f"{len(leaks)} near-duplicate pairs straddle splits; not building")

    if args.out.exists():
        raise SystemExit(f"{args.out} exists; choose a new folder (a split is never rebuilt in place)")
    files = []
    for i, im in enumerate(images):
        split = split_of[i]
        dst = args.out / split / im["cls"] / f"{i:06d}{im['path'].suffix.lower()}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(im["path"], dst)
        files.append({"file": str(dst.relative_to(args.out)).replace("\\", "/"), "class": im["cls"],
                      "split": split, "origin": im["origin"], "group": group_of[i],
                      "sha256": sha256(dst)})
    distribution = {s: dict(Counter(f["class"] for f in files if f["split"] == s)) for s in SPLITS}
    manifest = {"classes": list(CLASSES), "seed": args.seed, "hamming": args.hamming,
                "sources": sources, "distribution": distribution, "cross_split_near_duplicates": 0,
                "public_in_val_or_test": sum(1 for f in files if f["origin"] != "own" and f["split"] != "train"),
                "files": files}
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(distribution, indent=1))
    return manifest


if __name__ == "__main__":
    main()
