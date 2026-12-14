"""
Build BASIRA's INT8 calibration set and a SEPARATE evaluation set from real camera frames.

Sources
    --stream URL     capture from the ESP32 MJPEG stream (walk the scenes listed below)
    --from-dir DIR   import existing JPEG/PNG frames (repeatable)

Near-duplicate frames are removed with a 64-bit difference hash, then frames are
split into calibration / evaluation by contiguous time blocks so neighbouring,
almost identical frames cannot leak between the two sets.

Target: 100–300 distinct calibration frames covering indoor rooms, corridors,
outdoor walkways, furniture, people, low/bright light, occlusion, close
obstacles and varied camera angles. Capture people only with informed consent.

Examples
    python scripts/models/build_calibration_dataset.py --stream http://192.168.100.35:81/stream \
        --minutes 15 --every 0.5 --out datasets/basira
    python scripts/models/build_calibration_dataset.py --from-dir prototypes/seesay --out datasets/basira_provisional
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
IMAGE_EXT = (".jpg", ".jpeg", ".png")


def dhash(img, size=8) -> int:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    small = cv2.resize(gray, (size + 1, size), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def dedupe(frames, max_distance):
    """Keep a frame only if it differs from every kept frame by > max_distance bits."""
    kept, hashes = [], []
    for item in frames:
        h = dhash(item["image"])
        if all(hamming(h, k) > max_distance for k in hashes):
            item["dhash"] = f"{h:016x}"
            kept.append(item)
            hashes.append(h)
    return kept


def split_blocks(frames, block, eval_every):
    """Contiguous blocks of `block` frames; every `eval_every`-th block goes to eval."""
    calib, evaluation = [], []
    for i, item in enumerate(frames):
        (evaluation if (i // block) % eval_every == eval_every - 1 else calib).append(item)
    return calib, evaluation


def from_dirs(dirs):
    frames = []
    for d in dirs:
        for p in sorted(Path(d).rglob("*")):
            if p.suffix.lower() in IMAGE_EXT:
                img = cv2.imread(str(p))
                if img is not None:
                    frames.append({"image": img, "source": str(p), "t": p.name})
    return frames


def from_stream(url, minutes, every):
    sys.path.insert(0, str(ROOT / "src"))
    from basira.camera.streamer import StreamerThread

    stream = StreamerThread(url)
    stream.start()
    frames, last_id, deadline = [], -1, time.monotonic() + minutes * 60
    next_grab = 0.0
    print("Capturing — walk through the scene checklist. Ctrl+C to stop early.")
    try:
        while time.monotonic() < deadline:
            frame, fid, _ = stream.get_latest(copy=True)
            now = time.monotonic()
            if frame is not None and fid != last_id and now >= next_grab:
                frames.append({"image": frame, "source": url,
                               "t": datetime.now(timezone.utc).isoformat(timespec="milliseconds")})
                last_id, next_grab = fid, now + every
                if len(frames) % 20 == 0:
                    print(f"  {len(frames)} frames")
            time.sleep(0.01)
    except KeyboardInterrupt:
        pass
    finally:
        stream.stop()
    return frames


def write_split(items, folder: Path):
    img_dir = folder / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    records = []
    for i, item in enumerate(items):
        name = f"{i:05d}.jpg"
        ok, buf = cv2.imencode(".jpg", item["image"], [cv2.IMWRITE_JPEG_QUALITY, 95])
        if not ok:
            continue
        data = buf.tobytes()
        (img_dir / name).write_bytes(data)
        h, w = item["image"].shape[:2]
        records.append({"file": name, "sha256": hashlib.sha256(data).hexdigest(),
                        "source": item["source"], "captured": item["t"],
                        "dhash": item["dhash"], "width": w, "height": h})
    return records


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stream", help="MJPEG stream URL")
    ap.add_argument("--minutes", type=float, default=10.0)
    ap.add_argument("--every", type=float, default=0.5, help="seconds between captured frames")
    ap.add_argument("--from-dir", action="append", default=[])
    ap.add_argument("--out", default="datasets/basira")
    ap.add_argument("--max-hamming", type=int, default=6, help="dHash distance treated as duplicate")
    ap.add_argument("--block", type=int, default=10, help="frames per split block")
    ap.add_argument("--eval-every", type=int, default=4, help="every Nth block becomes evaluation data")
    ap.add_argument("--notes", default="", help="free-text description: scenes, lighting, consent")
    args = ap.parse_args()

    frames = []
    if args.stream:
        frames += from_stream(args.stream, args.minutes, args.every)
    frames += from_dirs(args.from_dir)
    if not frames:
        raise SystemExit("No frames collected. Use --stream and/or --from-dir.")

    distinct = dedupe(frames, args.max_hamming)
    calib, evaluation = split_blocks(distinct, args.block, args.eval_every)
    out = Path(args.out)
    calib_rec = write_split(calib, out / "calib")
    eval_rec = write_split(evaluation, out / "eval")

    dataset_id = hashlib.sha256(
        "".join(sorted(r["sha256"] for r in calib_rec)).encode()).hexdigest()[:16]
    manifest = {
        "dataset_id": dataset_id,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sources": ([args.stream] if args.stream else []) + args.from_dir,
        "frames_collected": len(frames),
        "frames_after_dedupe": len(distinct),
        "dedupe": {"method": "dHash 8x8", "max_hamming": args.max_hamming},
        "split": {"method": "contiguous blocks", "block": args.block, "eval_every": args.eval_every},
        "calibration_images": len(calib_rec),
        "evaluation_images": len(eval_rec),
        "representative": len(calib_rec) >= 100,
        "notes": args.notes,
        "calib": calib_rec,
        "eval": eval_rec,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"collected {len(frames)} -> {len(distinct)} distinct -> "
          f"{len(calib_rec)} calibration / {len(eval_rec)} evaluation  (dataset_id {dataset_id})")
    if len(calib_rec) < 100:
        print("WARNING: fewer than 100 distinct calibration frames — INT8 results from this set "
              "are PROVISIONAL and must not be used to pick the deployment model.")


if __name__ == "__main__":
    main()
