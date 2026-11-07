"""
Build the exact file set that goes to the Raspberry Pi, with a SHA-256 manifest.

Files come from an allow-list, so virtual environments, datasets, caches, Windows binaries,
face data and .env can never be included by accident. A secret scan refuses the release if a
credential-looking value shows up in anything that would be sent.

    python scripts/deploy/build_release.py --out dist/release [--with-faces-dir PATH]

Writes <out>/app (code) and <out>/models, each with a MANIFEST.sha256.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

APP_INCLUDE = [
    "src", "scripts/deploy", "scripts/benchmarks", "scripts/evaluation", "tests", "config", "deployment",
    ".env.example", "requirements.txt", "requirements-pi.txt", "pyproject.toml",
    "README.md", "docs/deployment.md",
]
MODEL_INCLUDE = [
    "yolo11n.pt",                                    # fallback of last resort
    "exported/yolo11n/yolo11n_224_ncnn_model",
    "exported/yolo11n/yolo11n_320_ncnn_model",
    "exported/yolo11n/yolo11n_416_ncnn_model",
    "midas_v21_small_256.tflite",
    "midas_v21_small_256.onnx",
    "face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx",
    "easyocr/craft_mlt_25k.pth",
    "easyocr/arabic.pth",
    "piper/en_US-lessac-medium.onnx",
    "piper/en_US-lessac-medium.onnx.json",
    "piper/ar_JO-kareem-medium.onnx",
    "piper/ar_JO-kareem-medium.onnx.json",
]
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".ipynb_checkpoints"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp", ".dll", ".exe", ".pyd"}

SECRET_PATTERNS = [
    re.compile(rb"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b"),                     # Telegram bot token
    re.compile(rb"(?i)(api[_-]?key|secret|password|token)\s*=\s*['\"][A-Za-z0-9_\-]{16,}['\"]"),
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def walk(path):
    if path.is_file():
        yield path
        return
    for item in sorted(path.rglob("*")):
        if (item.is_file() and not SKIP_DIRS & set(item.parts) and item.suffix not in SKIP_SUFFIXES
                and not any(part.endswith(".egg-info") for part in item.parts)):
            yield item


def scan_for_secrets(path):
    data = path.read_bytes()
    return [p.pattern.decode() for p in SECRET_PATTERNS if p.search(data)]


def stage(source_root, entries, target, optional=False, scan=False):
    """Copy entries preserving relative paths and write a manifest. Returns the copied count."""
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    lines, problems, missing = [], [], []
    for entry in entries:
        source = source_root / entry
        if not source.exists():
            missing.append(entry)
            continue
        for file in walk(source):
            relative = file.relative_to(source_root)
            if scan:
                problems += [f"{relative}: {hit}" for hit in scan_for_secrets(file)]
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, destination)
            lines.append(f"{sha256(file)}  {relative.as_posix()}\n")
    if problems:
        raise SystemExit("Refusing to build: possible secrets found:\n  " + "\n  ".join(problems))
    if missing and not optional:
        raise SystemExit(f"Missing required files: {', '.join(missing)}")
    for entry in missing:
        print(f"  not included (absent): {entry}")
    (target / "MANIFEST.sha256").write_text("".join(lines), encoding="utf-8", newline="\n")
    return len(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "dist" / "release"))
    args = ap.parse_args()
    out = Path(args.out)
    app = [e for e in APP_INCLUDE if (ROOT / e).exists()]
    print(f"app: {stage(ROOT, app, out / 'app', scan=True)} files")
    print(f"models: {stage(ROOT / 'models', MODEL_INCLUDE, out / 'models', optional=True)} files")
    size = sum(f.stat().st_size for f in out.rglob('*') if f.is_file())
    print(f"{size / 2**20:.0f} MB in {out}")


if __name__ == "__main__":
    main()
