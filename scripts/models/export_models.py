"""
Reproducible YOLO export for BASIRA (ONNX, NCNN, LiteRT FP32/INT8, ONNX INT8).

Uses the installed Ultralytics export API (8.4+: precision is `quantize=`, which
replaced the deprecated `half=` / `int8=` flags). Every artifact gets a JSON
provenance record next to it, and models/exported/<model>/manifest.json collects
them all.

Examples
    python scripts/models/export_models.py --model models/yolo11n.pt --imgsz 224
    python scripts/models/export_models.py --formats onnx ncnn --imgsz 224 320 416
    python scripts/models/export_models.py --formats litert_fp32 litert_int8 \
        --calib-dir datasets/basira/calib/images --calib-id <manifest dataset_id>

Platform notes (Ultralytics 8.4.84)
    * LiteRT export (litert_torch) runs on Linux x86-64 or macOS only — not on
      Windows and not on the Raspberry Pi. Use WSL/Linux x86 and copy the .tflite.
    * NCNN and ONNX export run anywhere, including the Pi.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from basira.inference.model_manager import artifact_size_bytes, prepare_ultralytics_environment  # noqa: E402

prepare_ultralytics_environment(ROOT / ".runtime")

# name -> (ultralytics format, quantize, needs calibration, artifact suffix, precision label)
FORMATS = {
    "onnx":        ("onnx",   None, False, ".onnx",         "fp32"),
    "onnx_int8":   ("onnx",   8,    True,  "_int8.onnx",    "int8 static (QDQ, ONNX Runtime quantizer)"),
    "ncnn":        ("ncnn",   None, False, "_ncnn_model",   "fp32 weights (ncnn may use fp16 storage/arithmetic at runtime on ARM CPUs that support it)"),
    "litert_fp32": ("litert", None, False, "_fp32.tflite",  "fp32"),
    "litert_int8": ("litert", 8,    True,  "_int8.tflite",  "int8 static (int8 weights + int8 activations, float I/O)"),
}
DEFAULT_FORMATS = ["onnx", "ncnn", "litert_fp32", "litert_int8"]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def litert_supported() -> tuple[bool, str]:
    system, machine = platform.system(), platform.machine().lower()
    if system == "Darwin":
        return True, ""
    if system == "Linux" and machine in ("x86_64", "amd64"):
        return True, ""
    return False, (f"Ultralytics LiteRT export requires Linux x86-64 or macOS; this host is "
                   f"{system} {machine}. Run this script under WSL/Linux x86 and copy the .tflite.")


def build_calibration_yaml(calib_dir: Path, imgsz: int, names: dict, work: Path) -> Path:
    """Squash calibration frames to imgsz x imgsz exactly like detector.py does at runtime,
    so INT8 activation ranges are collected on the same input distribution."""
    import cv2

    images = sorted(p for p in calib_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    if not images:
        raise SystemExit(f"No calibration images in {calib_dir}")
    out = work / f"calib_{imgsz}" / "images"
    out.mkdir(parents=True, exist_ok=True)
    for p in images:
        img = cv2.imread(str(p))
        if img is not None:
            cv2.imwrite(str(out / p.name), cv2.resize(img, (imgsz, imgsz)))
    yaml_path = work / f"calib_{imgsz}.yaml"
    lines = [f"path: {out.parent.as_posix()}", "train: images", "val: images", "names:"]
    lines += [f"  {k}: \"{v}\"" for k, v in sorted(names.items())]
    yaml_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return yaml_path


def rel(path) -> str:
    """Repo-relative POSIX path for metadata (no host-specific absolute paths)."""
    p = Path(path).resolve()
    try:
        return p.relative_to(ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def export_one(args, fmt_name, imgsz, src_hash, names, work, calib_cache):
    from ultralytics import YOLO
    import ultralytics

    ul_format, quantize, needs_calib, suffix, precision = FORMATS[fmt_name]
    stem = Path(args.model).stem
    out_dir = Path(args.out) / stem
    out_dir.mkdir(parents=True, exist_ok=True)
    artifact = out_dir / f"{stem}_{imgsz}{suffix}"
    record = {
        "artifact": rel(artifact),
        "source_model": rel(args.model),
        "source_sha256": src_hash,
        "format": fmt_name,
        "ultralytics_format": ul_format,
        "precision": precision,
        "quantize_arg": quantize,
        "input_size": imgsz,
        "class_names": names,
        "ultralytics_version": ultralytics.__version__,
        "export_config": {"format": ul_format, "imgsz": imgsz, "quantize": quantize,
                          "batch": 1, "dynamic": False, "simplify": True, "nms": False},
        "calibration_dataset": None,
        "export_host": f"{platform.system()} {platform.machine()} / Python {platform.python_version()}",
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "pending",
    }

    if ul_format == "litert":
        ok, why = litert_supported()
        if not ok:
            record.update(status="skipped", error=why)
            return record

    kwargs = dict(format=ul_format, imgsz=imgsz, batch=1, verbose=False)
    if quantize is not None:
        kwargs["quantize"] = quantize
    if needs_calib:
        if not args.calib_dir:
            record.update(status="skipped", error="INT8 needs --calib-dir with representative BASIRA frames")
            return record
        if imgsz not in calib_cache:
            calib_cache[imgsz] = build_calibration_yaml(Path(args.calib_dir), imgsz, names, work)
        kwargs["data"] = str(calib_cache[imgsz])
        kwargs["fraction"] = 1.0
        n = len(list(Path(args.calib_dir).glob("*.*")))
        record["calibration_dataset"] = {"dir": rel(args.calib_dir), "id": args.calib_id, "images": n,
                                         "preprocessing": f"squash to {imgsz}x{imgsz} (matches detector.py)"}
        record["export_config"]["data"] = "<generated calibration yaml>"

    # Export from a uniquely named copy so Ultralytics' fixed output names don't collide
    src_copy = work / f"{stem}_{imgsz}.pt"
    if not src_copy.exists():
        shutil.copy2(args.model, src_copy)
    t0 = time.perf_counter()
    try:
        produced = Path(YOLO(str(src_copy)).export(**kwargs))
    except Exception as e:  # keep going with the other formats
        record.update(status="failed", error=f"{type(e).__name__}: {e}",
                      traceback=traceback.format_exc(limit=3))
        return record
    record["export_seconds"] = round(time.perf_counter() - t0, 2)

    if artifact.exists():
        shutil.rmtree(artifact) if artifact.is_dir() else artifact.unlink()
    shutil.move(str(produced), str(artifact))
    record["artifact_bytes"] = artifact_size_bytes(artifact)
    if artifact.is_file():
        record["artifact_sha256"] = sha256(artifact)
    record["status"] = "success"
    return record


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="models/yolo11n.pt")
    ap.add_argument("--imgsz", type=int, nargs="+", default=[224])
    ap.add_argument("--formats", nargs="+", default=DEFAULT_FORMATS, choices=sorted(FORMATS))
    ap.add_argument("--out", default="models/exported")
    ap.add_argument("--calib-dir", help="folder of representative BASIRA camera frames (INT8 only)")
    ap.add_argument("--calib-id", help="dataset_id from the calibration manifest, recorded in metadata")
    args = ap.parse_args()

    model = Path(args.model)
    if not model.is_file():
        raise SystemExit(f"Source model not found: {model}")
    src_hash = sha256(model)
    from ultralytics import YOLO
    names = {int(k): v for k, v in YOLO(str(model)).names.items()}

    records = []
    with tempfile.TemporaryDirectory(prefix="basira_export_") as tmp:
        work, calib_cache = Path(tmp), {}
        for imgsz in args.imgsz:
            for fmt in args.formats:
                print(f"\n=== {model.name} -> {fmt} @ {imgsz}px ===")
                rec = export_one(args, fmt, imgsz, src_hash, names, work, calib_cache)
                print(f"    {rec['status'].upper()}: {rec.get('artifact')} {rec.get('error', '')}")
                if rec["status"] == "success":
                    meta = Path(str(ROOT / rec["artifact"]) + ".export.json")
                    meta.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
                records.append(rec)

    manifest_path = Path(args.out) / model.stem / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else []
    keyed = {(r["format"], r["input_size"]): r for r in existing}
    for r in records:
        if r["status"] == "success" or (r["format"], r["input_size"]) not in keyed:
            keyed[(r["format"], r["input_size"])] = {k: v for k, v in r.items() if k != "traceback"}
    manifest_path.write_text(json.dumps(sorted(keyed.values(), key=lambda r: (r["input_size"], r["format"])),
                                        indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nManifest: {manifest_path}")
    failed = [r for r in records if r["status"] == "failed"]
    return 1 if failed else 0


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.exit(main())
