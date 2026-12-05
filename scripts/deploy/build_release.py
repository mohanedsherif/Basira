"""
Build the exact file set that goes to the Raspberry Pi, with SHA-256 manifests.

Files come from an allow-list, so virtual environments, datasets, caches, Windows binaries,
face data and .env can never be included by accident. A secret scan refuses the release if a
credential-looking value shows up in anything that would be sent.

    python scripts/deploy/build_release.py --out dist/release [--edition core|full] [--archive]

Writes <out>/app (code) and <out>/models, each with a MANIFEST.sha256, plus
<out>/models/MODEL_MANIFEST.json (size, checksum and owning feature of every model file).

--archive also writes, next to <out>, a versioned basira-<edition>-<commit>.tar.gz, its
.tar.gz.sha256 and a .manifest.json (commit, branch, exact Python pins per OS, every file with
its SHA-256). It refuses uncommitted code: a release must be traceable to one commit.
The archive is installed on the Pi with app/scripts/deploy/install_release.sh.

The code is the same for both editions: every feature stays in the release, switched by the
profile. Only the models differ. The build FAILS when a mandatory model file of the chosen
edition is missing, empty or structurally wrong, because a Pi without its detector or voice
cannot warn anyone.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EDITIONS = ("core", "full")

APP_INCLUDE = [
    "src", "scripts/deploy", "scripts/benchmarks", "scripts/evaluation", "scripts/models", "tests", "config",
    "deployment",
    ".env.example", "requirements.txt", "requirements-pi.txt", "pyproject.toml",
    "README.md", "docs/deployment.md",
]


@dataclass(frozen=True)
class ModelEntry:
    name: str
    feature: str
    editions: tuple            # editions that ship it
    required: bool             # build fails without it (in those editions)
    files: tuple               # paths relative to models/


def _ncnn(stem):
    d = f"exported/yolo11n/{stem}_ncnn_model"
    return (f"{d}/metadata.yaml", f"{d}/model.ncnn.param", f"{d}/model.ncnn.bin")


MODELS = (
    ModelEntry("yolo11n_416_ncnn", "object detection (production, BASIRA_MODEL_PATH)",
               EDITIONS, True, _ncnn("yolo11n_416")),
    ModelEntry("yolo11n_320_ncnn", "object detection (fallback, BASIRA_FALLBACK_MODEL_PATH)",
               EDITIONS, True, _ncnn("yolo11n_320")),
    ModelEntry("distance_kitti", "spoken metres (trained on KITTI, see scripts/models/train_distance_model.py)",
               EDITIONS, True, ("distance/distance_model.json",)),
    ModelEntry("piper_en_US_lessac", "offline English voice",
               EDITIONS, True, ("piper/en_US-lessac-medium.onnx", "piper/en_US-lessac-medium.onnx.json")),
    ModelEntry("piper_ar_JO_kareem", "offline Arabic voice",
               EDITIONS, True, ("piper/ar_JO-kareem-medium.onnx", "piper/ar_JO-kareem-medium.onnx.json")),
    ModelEntry("easyocr_craft_arabic", "OCR (text detection + Arabic/English recognition)",
               ("full",), True, ("easyocr/craft_mlt_25k.pth", "easyocr/arabic.pth")),
    ModelEntry("yunet_sface", "face recognition",
               ("full",), True, ("face_detection_yunet_2023mar.onnx", "face_recognition_sface_2021dec.onnx")),
    ModelEntry("midas_v21_small_tflite", "depth estimation (LiteRT; feature off until validated)",
               ("full",), True, ("midas_v21_small_256.tflite",)),
    ModelEntry("yolo11n_224_ncnn", "validation only: speed comparison in run_pi_validation.sh",
               ("full",), False, _ncnn("yolo11n_224")),
)
# Deliberately not shipped: yolo11n.pt (no Pi profile loads it; the NCNN 320 model is the
# fallback), midas_v21_small_256.onnx (duplicate of the .tflite; only needed if LiteRT fails on
# the Pi), yolo26n (not adopted), ONNX and INT8 exports (benchmarks; INT8 rejected for accuracy),
# model_ncnn.py (an export-time example script).

NCNN_PARAM_MAGIC = b"7767517"


def model_problem(path):
    """Why a model file is unusable, or None. Cheap structural checks, not a model load."""
    if not path.is_file():
        return "missing"
    size = path.stat().st_size
    if size == 0:
        return "empty"
    if path.name.endswith(".param"):
        with open(path, "rb") as fh:
            if not fh.read(len(NCNN_PARAM_MAGIC)) == NCNN_PARAM_MAGIC:
                return "not an NCNN .param file"
    elif path.suffix == ".json":
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError):
            return "not valid JSON"
    elif path.suffix in (".bin", ".onnx", ".pth", ".tflite") and size < 1024:
        return f"only {size} bytes (truncated, or a Git LFS pointer)"
    return None


def models_for(edition):
    return [m for m in MODELS if edition in m.editions]


def check_models(models_root, edition):
    """(files to ship, problems with mandatory files, notes about optional files missing)."""
    ship, problems, notes = [], [], []
    for model in models_for(edition):
        bad = [(f, model_problem(models_root / f)) for f in model.files]
        bad = [(f, why) for f, why in bad if why]
        if not bad:
            ship.extend(model.files)
        elif model.required:
            problems += [f"{f}: {why} (needed for {model.feature})" for f, why in bad]
        else:
            notes.append(f"{model.name} not included: " + ", ".join(f"{f} {why}" for f, why in bad))
    return ship, problems, notes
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


def git_revision(root, paths=APP_INCLUDE):
    """'<commit>' or '<commit>+dirty', so a release can be traced to the code it came from.

    Only the paths that are shipped count: a modified, staged or untracked file under any of them
    makes the revision dirty, while unrelated work elsewhere in the checkout (notes, stray
    downloads) does not, because none of it can reach the archive."""
    try:
        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True,
                             text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--", *paths],
                               cwd=root, capture_output=True, text=True, check=True).stdout.strip()
        return rev + ("+dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _git(root, *args):
    try:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def lock_pins(root, edition):
    """{codename: {package: version}} from the lock files setup_pi.sh installs for an edition."""
    pins = {}
    suffix = "-core" if edition == "core" else ""
    for lock in sorted((root / "deployment").glob(f"requirements-pi-*{suffix}.lock")):
        codename = lock.name[len("requirements-pi-"):-len(f"{suffix}.lock")]
        if "-" in codename:          # requirements-pi-trixie-core.lock seen from the full edition
            continue
        entries = {}
        for raw in lock.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if "==" in line:
                name, version = (part.strip() for part in line.split("==", 1))
                entries[name] = version
        pins[codename] = entries
    return pins


def archive_name(edition, revision):
    return f"basira-{edition}-{revision.replace('+', '-')}"


def write_archive(out, edition, root=ROOT, archive_dir=None, allow_dirty=False):
    """Pack <out>/app and <out>/models into a versioned .tar.gz with a .sha256 and a manifest."""
    revision = (out / "app" / "RELEASE").read_text(encoding="utf-8").split("source_revision=")[1].split()[0]
    if not allow_dirty and (revision.endswith("+dirty") or revision == "unknown"):
        raise SystemExit(f"Refusing to archive source revision {revision!r}: commit the code first, "
                         "so the release can be traced to exactly one commit.")
    name = archive_name(edition, revision)
    archive_dir = Path(archive_dir) if archive_dir else out.parent
    archive_dir.mkdir(parents=True, exist_ok=True)

    def files_of(directory):
        rows = []
        for line in (directory / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
            digest, relative = line.split("  ", 1)
            rows.append({"path": relative, "bytes": (directory / relative).stat().st_size, "sha256": digest})
        return rows

    app_files, model_files = files_of(out / "app"), files_of(out / "models")
    manifest = {
        "name": name,
        "edition": edition,
        "profile": f"basira-{edition}",
        "source_revision": revision,
        "source_commit": _git(root, "rev-parse", "HEAD"),
        "branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
        "built_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "target": "Raspberry Pi OS 64-bit (aarch64): trixie with Python 3.13 or bookworm with Python 3.11",
        "python_packages": lock_pins(root, edition),
        "python_packages_note": ("numpy is pinned on the Pi to the system python3-numpy; "
                                 + ("easyocr==1.7.2 is added with --no-deps" if edition == "full"
                                    else "no OCR, depth or cloud-voice packages")),
        "app_bytes": sum(f["bytes"] for f in app_files),
        "model_bytes": sum(f["bytes"] for f in model_files),
        "app_files": app_files,
        "model_files": model_files,
    }
    manifest_text = json.dumps(manifest, indent=2) + "\n"

    def normalise(info):
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mode = 0o755 if info.isdir() or info.name.endswith(".sh") else 0o644
        return info

    archive = archive_dir / f"{name}.tar.gz"
    with tarfile.open(archive, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        for part in ("app", "models"):
            names = ["MANIFEST.sha256"] + [r["path"] for r in (app_files if part == "app" else model_files)]
            for relative in sorted(set(names)):
                tar.add(out / part / relative, arcname=f"{name}/{part}/{relative}", filter=normalise)
        manifest_path = archive_dir / f"{name}.manifest.json"
        manifest_path.write_text(manifest_text, encoding="utf-8", newline="\n")
        tar.add(manifest_path, arcname=f"{name}/RELEASE_MANIFEST.json", filter=normalise)
    digest = sha256(archive)
    (archive_dir / f"{name}.tar.gz.sha256").write_text(f"{digest}  {name}.tar.gz\n", encoding="utf-8",
                                                        newline="\n")
    return archive, digest, manifest


def write_model_manifest(models_out, edition, revision):
    by_file = {f: m for m in MODELS for f in m.files}
    entries = []
    for line in (models_out / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        model = by_file[relative]
        entries.append({"path": relative, "bytes": (models_out / relative).stat().st_size,
                        "sha256": digest, "model": model.name, "feature": model.feature,
                        "required": model.required})
    manifest = {"edition": edition, "profile": f"basira-{edition}", "source_revision": revision,
                "total_bytes": sum(e["bytes"] for e in entries), "files": entries}
    path = models_out / "MODEL_MANIFEST.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


def build(out, edition, root=ROOT):
    models_root = root / "models"
    ship, problems, notes = check_models(models_root, edition)
    if problems:
        raise SystemExit(f"Refusing to build the {edition} release: mandatory model files are unusable:\n  "
                         + "\n  ".join(problems))
    for note in notes:
        print(f"  {note}")
    app = [e for e in APP_INCLUDE if (root / e).exists()]
    app_count = stage(root, app, out / "app", scan=True)
    model_count = stage(models_root, ship, out / "models")
    manifest = write_model_manifest(out / "models", edition, git_revision(root))
    (out / "app" / "RELEASE").write_text(
        f"edition={edition}\nprofile=basira-{edition}\nsource_revision={manifest['source_revision']}\n"
        f"source_commit={_git(root, 'rev-parse', 'HEAD')}\n",
        encoding="utf-8", newline="\n")
    # Listed in the checksum manifests too: deploy_pi.sh removes files a manifest does not name.
    for directory, name in ((out / "app", "RELEASE"), (out / "models", "MODEL_MANIFEST.json")):
        with open(directory / "MANIFEST.sha256", "a", encoding="utf-8", newline="\n") as fh:
            fh.write(f"{sha256(directory / name)}  {name}\n")
    return app_count, model_count, manifest


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "dist" / "release"))
    ap.add_argument("--edition", choices=EDITIONS, default="core")
    ap.add_argument("--archive", action="store_true", help="also write a versioned .tar.gz for the Pi")
    ap.add_argument("--archive-dir", help="where the archive goes (default: the parent of --out)")
    args = ap.parse_args(argv)
    out = Path(args.out)
    app_count, model_count, manifest = build(out, args.edition)
    print(f"edition: {args.edition} (profile basira-{args.edition}), source {manifest['source_revision']}")
    print(f"app: {app_count} files")
    print(f"models: {model_count} files, {manifest['total_bytes'] / 2**20:.0f} MB")
    size = sum(f.stat().st_size for f in out.rglob('*') if f.is_file())
    print(f"{size / 2**20:.0f} MB in {out}")
    if args.archive:
        archive, digest, _ = write_archive(out, args.edition, archive_dir=args.archive_dir)
        print(f"archive: {archive} ({archive.stat().st_size / 2**20:.0f} MB)")
        print(f"sha256:  {digest}")


if __name__ == "__main__":
    main()
