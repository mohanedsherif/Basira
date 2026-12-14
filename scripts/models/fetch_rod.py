"""
Download ROD (huggingface.co/datasets/Abtinzandi/Obstacle-Detection-Dataset-YOLO, MIT licence) as
plain files into datasets/rod_raw, resuming where a previous run stopped.

Hugging Face allows anonymous clients 3,000 file resolutions per 5 minutes; the 24,326 images
therefore take at least ~40 minutes. On HTTP 429 every worker waits for the server's Retry-After
instead of retrying blindly. Labels come from each split's metadata.csv (all boxes as JSON), so
only images and a few CSV files are fetched.

    python scripts/models/fetch_rod.py --out datasets/rod_raw
"""

from __future__ import annotations

import argparse
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

BASE = "https://huggingface.co/datasets/Abtinzandi/Obstacle-Detection-Dataset-YOLO/resolve/main"
RANGES = {"test": (19187, 20815), "valid": (20816, 24326), "train": (1, 19186)}   # image numbers per split
META = ["data.yaml", "rename_map.csv", "images_manifest.csv", "class_distribution.csv", "README.md",
        "train/metadata.csv", "valid/metadata.csv", "test/metadata.csv"]

_pause_until = 0.0
_lock = threading.Lock()
_session = threading.local()


def http():
    if not hasattr(_session, "s"):
        _session.s = requests.Session()
    return _session.s


def fetch(rel, dest, attempts=12):
    global _pause_until
    target = dest / rel
    if target.is_file() and target.stat().st_size > 0:
        return "skip"
    target.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(attempts):
        wait = _pause_until - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            r = http().get(f"{BASE}/{rel}", timeout=60)
        except requests.RequestException:
            time.sleep(3)
            continue
        if r.status_code == 429:
            retry = float(r.headers.get("Retry-After", 30)) + 1
            with _lock:
                _pause_until = max(_pause_until, time.time() + retry)
            continue
        if r.status_code != 200 or not r.content:
            time.sleep(2)
            continue
        tmp = target.with_suffix(target.suffix + ".part")
        tmp.write_bytes(r.content)
        tmp.replace(target)
        return "ok"
    return "failed"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=Path("datasets/rod_raw"))
    ap.add_argument("--workers", type=int, default=24)
    args = ap.parse_args(argv)
    for rel in META:
        print(rel, fetch(rel, args.out))
    # Paths come from each split's metadata.csv: train images are sharded into subfolders
    # (train/images/0/IMG_00001.jpg), which the dataset card does not mention.
    import csv
    todo = []
    for split in RANGES:
        with open(args.out / split / "metadata.csv", encoding="utf-8") as f:
            todo += [f"{split}/{row['file_name']}" for row in csv.DictReader(f)]
    todo = [rel for rel in todo if not ((args.out / rel).is_file() and (args.out / rel).stat().st_size)]
    print(f"{len(todo)} images to fetch", flush=True)
    done = failed = 0
    with ThreadPoolExecutor(args.workers) as pool:
        for i, result in enumerate(pool.map(lambda rel: fetch(rel, args.out), todo), 1):
            done += result == "ok"
            failed += result == "failed"
            if i % 1000 == 0:
                print(f"{i}/{len(todo)} fetched {done} failed {failed}", flush=True)
    print(f"DONE fetched {done} failed {failed}")
    for split in RANGES:
        print(split, sum(1 for _ in (args.out / split / "images").rglob("*.jpg")))


if __name__ == "__main__":
    main()
