"""
Fetch a reproducible random subset of COCO val2017 for accuracy evaluation.

COCO128 (used by the older quality report) is taken from train2017, which the YOLO weights
were trained on, so it overstates accuracy. val2017 is the held-out split.

    python scripts/evaluation/fetch_coco_val.py --count 2000

The same --seed always selects the same images, and the chosen ids are written to
datasets/coco/val_subset.txt. Downloads resume: existing files are skipped.
"""

from __future__ import annotations

import argparse
import random
import shutil
import sys
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

LABELS_URL = "https://github.com/ultralytics/assets/releases/download/v0.0.0/coco2017labels.zip"
IMAGE_URL = "http://images.cocodataset.org/val2017/{}"


def download(url, target, attempts=4):
    tmp = target.with_suffix(target.suffix + ".part")
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=60) as response, open(tmp, "wb") as out:
                shutil.copyfileobj(response, out)
            tmp.replace(target)
            return True
        except OSError as e:
            if attempt == attempts - 1:
                print(f"  failed {url}: {e}", flush=True)
            time.sleep(1 + attempt)
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=20261105)
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--out", default=str(ROOT / "datasets" / "coco"))
    args = ap.parse_args()

    out = Path(args.out)
    labels_dir = out / "labels" / "val2017"
    images_dir = out / "images" / "val2017"
    images_dir.mkdir(parents=True, exist_ok=True)

    archive = out / "coco2017labels.zip"
    if not labels_dir.is_dir():
        if not archive.is_file():
            print("Downloading labels...", flush=True)
            if not download(LABELS_URL, archive):
                raise SystemExit("Could not download the labels.")
        with zipfile.ZipFile(archive) as z:
            for name in z.namelist():
                if name.startswith("coco/labels/val2017/") and name.endswith(".txt"):
                    (labels_dir).mkdir(parents=True, exist_ok=True)
                    (labels_dir / Path(name).name).write_bytes(z.read(name))
                elif name == "coco/val2017.txt":
                    (out / "val2017.txt").write_bytes(z.read(name))

    all_ids = sorted(Path(line.strip()).name
                     for line in (out / "val2017.txt").read_text().splitlines() if line.strip())
    chosen = sorted(random.Random(args.seed).sample(all_ids, min(args.count, len(all_ids))))

    def fetch(name):
        target = images_dir / name
        return target.is_file() or download(IMAGE_URL.format(name), target)

    started = time.time()
    done = failed = 0
    with ThreadPoolExecutor(args.workers) as pool:
        for ok in pool.map(fetch, chosen):
            done += ok
            failed += not ok
            if (done + failed) % 100 == 0:
                rate = (done + failed) / max(time.time() - started, 1)
                print(f"{done + failed}/{len(chosen)} ({rate:.1f} img/s)", flush=True)

    present = [n for n in chosen if (images_dir / n).is_file()]
    (out / "val_subset.txt").write_text(
        "".join(f"./images/val2017/{n}\n" for n in present), encoding="utf-8")
    yaml_path = out / "coco_val_subset.yaml"
    from ultralytics_names import COCO_NAMES
    names = "\n".join(f'  {i}: "{n}"' for i, n in enumerate(COCO_NAMES))
    yaml_path.write_text(f"path: {out.as_posix()}\ntrain: val_subset.txt\nval: val_subset.txt\nnames:\n{names}\n",
                         encoding="utf-8")
    print(f"{len(present)} images ready, {failed} failed. Dataset file: {yaml_path}")


if __name__ == "__main__":
    main()
