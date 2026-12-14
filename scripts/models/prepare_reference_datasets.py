"""
Prepare the reference datasets used until a full BASIRA capture exists.

* Splits COCO128 (labelled, https://github.com/ultralytics/assets/releases/download/v0.0.0/coco128.zip,
  sha256 61e5e3028863d8ffc3b81d6a514603954889f0edd5e4b44c4ce60b2da99aeb8e) into disjoint halves:
  even-indexed images -> INT8 calibration, odd-indexed -> ground-truth evaluation (mAP).
* Builds datasets/calib_provisional/: BASIRA provisional calibration frames + the COCO calibration half.

COCO is NOT BASIRA imagery; results calibrated or evaluated on it are labelled provisional.

    python scripts/models/prepare_reference_datasets.py
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "datasets"


def main():
    coco_images = sorted((DATA / "coco128" / "images" / "train2017").glob("*.jpg"))
    if not coco_images:
        raise SystemExit("Unzip coco128.zip into datasets/ first (see docstring).")
    calib, evaluation = coco_images[0::2], coco_images[1::2]

    split_dir = DATA / "coco128_split"
    split_dir.mkdir(exist_ok=True)
    (split_dir / "calib.txt").write_text("\n".join(p.as_posix() for p in calib) + "\n")
    (split_dir / "eval.txt").write_text("\n".join(p.as_posix() for p in evaluation) + "\n")

    # Ultralytics dataset yaml for ground-truth validation on the eval half
    from ultralytics.utils import YAML
    coco_names = YAML.load(Path(__import__("ultralytics").__file__).parent / "cfg/datasets/coco.yaml")["names"]
    lines = [f"path: {split_dir.as_posix()}", "train: eval.txt", "val: eval.txt", "names:"]
    lines += [f"  {k}: \"{v}\"" for k, v in coco_names.items()]
    (split_dir / "coco128_eval.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    out = DATA / "calib_provisional"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    basira = sorted((DATA / "basira_provisional" / "calib" / "images").glob("*.jpg"))
    for p in basira:
        shutil.copy2(p, out / f"basira_{p.name}")
    for p in calib:
        shutil.copy2(p, out / f"coco_{p.name}")
    manifest = {
        "dataset_id": "calib_provisional_v1",
        "basira_frames": len(basira),
        "coco128_calibration_half": len(calib),
        "coco128_eval_half_disjoint": len(evaluation),
        "representative_of_basira": False,
        "note": "Provisional: replace with >=100 distinct captured BASIRA frames before choosing INT8.",
    }
    (out.parent / "calib_provisional.json").write_text(json.dumps(manifest, indent=2))
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
