"""
Check and derive the Raspberry Pi lock files against the real target, from the development PC.

    python scripts/deploy/pi_locks.py check                 # all four locks
    python scripts/deploy/pi_locks.py derive-core            # rewrite the -core locks from the full ones

Why not `pip install --dry-run --platform ...`: pip evaluates environment markers against the
Python running pip (Windows, 3.13), not the Pi, so it reports false conflicts and misses real
ones. This tool reads each pinned wheel's own metadata (PEP 658 `.metadata` files) for Linux
aarch64 and evaluates markers for the target Python. For every lock it checks:

  * an aarch64 wheel exists for the pin (the Pi must never build from source),
  * the wheel's Requires-Python admits the target Python (upper bounds included),
  * every requirement on NumPy admits the system NumPy that Picamera2 is built against,
  * the lock is closed: every dependency is pinned (or provided by apt) and the pin satisfies it.

setup_pi.sh installs with --no-deps, so a closed lock is what stops pip from pulling an
unpinned package, such as a second torch or a CUDA build, onto the Pi.

The editions:
    core  camera, YOLO detection, obstacle alerts, offline voice, API, SOS
    full  core + OCR (EasyOCR), depth (LiteRT), optional cloud voices
EasyOCR itself is installed by setup_pi.sh with --no-deps and is not in any lock.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from email.parser import Parser
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
LOCK_DIR = ROOT / "deployment"
TORCH_INDEX = "https://download.pytorch.org/whl/cpu"


@dataclass(frozen=True)
class Target:
    codename: str
    python: str          # major.minor of the system Python
    glibc_minor: int     # 2.<n>
    numpy: str           # python3-numpy shipped by the OS (Picamera2 is built against it)


TARGETS = {
    "bookworm": Target("bookworm", "3.11", 36, "1.24.2"),
    "trixie": Target("trixie", "3.13", 41, "2.2.4"),
}

# Provided by apt and deliberately absent from the locks (setup_pi.sh pins the venv to it).
SYSTEM_PACKAGES = {"numpy"}

# Top-level runtime needs of each edition. Everything else in a lock must be reachable from these.
CORE_ROOTS = [
    "ultralytics", "torch", "torchvision", "ncnn", "opencv-python", "requests",
    "pygame", "piper-tts", "onnxruntime", "psutil", "pytest",
]
FULL_EXTRA_ROOTS = [
    # EasyOCR's dependencies (EasyOCR itself goes in with --no-deps)
    "python-bidi", "pyclipper", "shapely", "scikit-image", "scipy", "pyyaml",
    "ai-edge-litert",      # MiDaS depth (.tflite)
    "edge-tts", "gtts",    # optional cloud voices, off unless BASIRA_TTS_ALLOW_CLOUD=true
]
EDITIONS = {"core": CORE_ROOTS, "full": CORE_ROOTS + FULL_EXTRA_ROOTS}


def lock_path(codename, edition):
    suffix = "" if edition == "full" else f"-{edition}"
    return LOCK_DIR / f"requirements-pi-{codename}{suffix}.lock"


# ── lock files ────────────────────────────────────────────────────────────────

def read_lock(path):
    """Returns ({canonical name: version}, header comment lines)."""
    pins, header = {}, []
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("#") and not pins:
            header.append(raw)
            continue
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if "==" not in line:
            raise ValueError(f"{path}: not an exact pin: {raw!r}")
        name, version = (part.strip() for part in line.split("==", 1))
        pins[canonicalize_name(name)] = version
    return pins, header


def marker_env(target):
    return {
        "python_version": target.python, "python_full_version": f"{target.python}.0",
        "sys_platform": "linux", "platform_system": "Linux", "platform_machine": "aarch64",
        "os_name": "posix", "implementation_name": "cpython",
        "platform_python_implementation": "CPython", "platform_release": "", "platform_version": "",
        "implementation_version": f"{target.python}.0", "extra": "",
    }


def wheel_matches(filename, target):
    """True if a wheel file installs on the target (Linux aarch64, CPython target.python, glibc)."""
    if not filename.endswith(".whl"):
        return False
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        return False
    pyvers, abi, plats = parts[-3], parts[-2], parts[-1]
    cp = "cp" + target.python.replace(".", "")
    py_ok = False
    for py in pyvers.split("."):
        if py in (cp, "py3", f"py{target.python.replace('.', '')}"):
            py_ok = True
        elif abi == "abi3" and py.startswith("cp3") and int(py[3:] or 0) <= int(cp[3:]):
            py_ok = True
    if not py_ok or abi.endswith("t"):          # free-threaded builds do not load in the system Python
        return False
    if abi not in ("none", "abi3", cp):
        return False
    for plat in plats.split("."):
        if plat in ("any", "linux_aarch64", "manylinux2014_aarch64"):
            return True
        m = re.fullmatch(r"manylinux_2_(\d+)_aarch64", plat)
        if m and int(m.group(1)) <= target.glibc_minor:
            return True
    return False


# ── metadata from the indexes ─────────────────────────────────────────────────

@dataclass
class WheelInfo:
    filename: str | None          # None: no wheel for the target
    requires_python: str | None
    requires_dist: list[str]


def _get(url, attempts=5):
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == attempts - 1:
                raise
        except OSError:
            if attempt == attempts - 1:
                raise
        time.sleep(2 * (attempt + 1))
    return None


def _parse_metadata(text):
    msg = Parser().parsestr(text)
    return msg.get("Requires-Python"), msg.get_all("Requires-Dist") or []


class IndexFetcher:
    """Reads the metadata of the exact wheel the Pi would install. Cached per (name, version)."""

    def __init__(self, target):
        self.target = target
        self._cache = {}
        self._torch_pages = {}

    def __call__(self, name, version):
        key = (name, version)
        if key not in self._cache:
            self._cache[key] = self._fetch(name, version)
        return self._cache[key]

    def _fetch(self, name, version):
        if "+" in version:      # local version: only on the PyTorch CPU index
            if name not in self._torch_pages:
                page = _get(f"{TORCH_INDEX}/{name}/") or b""
                self._torch_pages[name] = page.decode().replace("%2B", "+")
            files = sorted(set(re.findall(rf"{re.escape(name)}-{re.escape(version)}-[^\"<#/]+\.whl",
                                          self._torch_pages[name])))
            urls = [(f, f"{TORCH_INDEX}/{f.replace('+', '%2B')}") for f in files]
        else:
            data = _get(f"https://pypi.org/pypi/{name}/{version}/json")
            if data is None:
                return WheelInfo(None, None, [])
            meta = json.loads(data)
            urls = [(u["filename"], u["url"]) for u in meta["urls"]]
        for filename, url in urls:
            if wheel_matches(filename, self.target):
                raw = _get(url + ".metadata")
                if raw is None and "+" not in version:
                    info = meta["info"]
                    return WheelInfo(filename, info.get("requires_python"), info.get("requires_dist") or [])
                requires_python, requires_dist = _parse_metadata(raw.decode("utf-8", "replace"))
                return WheelInfo(filename, requires_python, requires_dist)
        return WheelInfo(None, None, [])


# ── checks ────────────────────────────────────────────────────────────────────

def active_requirements(requires_dist, target):
    env = marker_env(target)
    reqs = []
    for text in requires_dist:
        req = Requirement(text)
        if req.marker is None or req.marker.evaluate(env):
            reqs.append(req)
    return reqs


def dependency_closure(roots, pins, deps_of):
    """Names reachable from roots through pinned packages. deps_of(name) -> [Requirement].
    Returns (reachable, problems)."""
    reachable, problems, todo = set(), [], [canonicalize_name(r) for r in roots]
    while todo:
        name = todo.pop()
        if name in reachable or name in SYSTEM_PACKAGES:
            continue
        if name not in pins:
            problems.append(f"{name} is needed but not pinned in the lock")
            continue
        reachable.add(name)
        for req in deps_of(name):
            dep = canonicalize_name(req.name)
            if dep in SYSTEM_PACKAGES:
                continue
            if dep in pins and req.specifier and not req.specifier.contains(
                    Version(pins[dep].split("+")[0]), prereleases=True):
                problems.append(f"{name} requires {req}, lock pins {dep}=={pins[dep]}")
            todo.append(dep)
    return reachable, problems


def check_lock(pins, roots, target, fetch):
    """All problems with one lock for one target. Empty list = installable and closed."""
    problems = []
    py = Version(f"{target.python}.0")
    numpy = Version(target.numpy)

    def deps_of(name):
        return active_requirements(fetch(name, pins[name]).requires_dist, target)

    for name, version in sorted(pins.items()):
        info = fetch(name, version)
        if info.filename is None:
            problems.append(f"{name}=={version}: no Linux aarch64 wheel for Python {target.python}")
            continue
        if info.requires_python and not SpecifierSet(info.requires_python).contains(py, prereleases=True):
            problems.append(f"{name}=={version}: Requires-Python {info.requires_python} excludes {target.python}")
        for req in deps_of(name):
            if canonicalize_name(req.name) == "numpy" and req.specifier and not req.specifier.contains(numpy):
                problems.append(f"{name}=={version} requires {req}, system NumPy is {target.numpy}")

    reachable, closure_problems = dependency_closure(roots, pins, deps_of)
    problems += closure_problems
    unused = sorted(set(pins) - reachable)
    if unused:
        problems.append("pinned but not needed by any root: " + ", ".join(unused))
    return problems


def derive_core(full_pins, header, target, fetch):
    """Text of the core lock: the full lock restricted to what the core roots need."""
    def deps_of(name):
        return active_requirements(fetch(name, full_pins[name]).requires_dist, target)

    reachable, problems = dependency_closure(CORE_ROOTS, full_pins, deps_of)
    if problems:
        raise SystemExit("Cannot derive the core lock:\n  " + "\n  ".join(problems))
    lines = [
        f"# basira-core: exact aarch64 package set for Raspberry Pi OS {target.codename} "
        f"(Python {target.python}).",
        f"# GENERATED by scripts/deploy/pi_locks.py derive-core from requirements-pi-{target.codename}.lock;",
        "# do not edit by hand. Same versions as the full lock, minus OCR, depth and cloud-voice packages.",
    ]
    names = sorted(reachable, key=str.lower)
    dropped = set(full_pins) - reachable

    def about_dropped(comment):     # "# backports-strenum stays on ..." when that package is gone
        words = comment.lstrip("# ").split()
        return bool(words) and canonicalize_name(words[0]) in dropped

    lines += [h for h in header[1:] if h.strip() and not about_dropped(h)]
    lines += [f"{n}=={full_pins[n]}" for n in names]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["check", "derive-core"])
    ap.add_argument("--codename", choices=sorted(TARGETS), action="append")
    args = ap.parse_args(argv)
    failed = False
    for codename in args.codename or sorted(TARGETS):
        target = TARGETS[codename]
        fetch = IndexFetcher(target)
        if args.command == "derive-core":
            full_pins, header = read_lock(lock_path(codename, "full"))
            text = derive_core(full_pins, header, target, fetch)
            lock_path(codename, "core").write_text(text, encoding="utf-8", newline="\n")
            print(f"wrote {lock_path(codename, 'core').relative_to(ROOT)}")
        for edition, roots in EDITIONS.items():
            path = lock_path(codename, edition)
            pins, _ = read_lock(path)
            problems = check_lock(pins, roots, target, fetch)
            status = "OK" if not problems else f"{len(problems)} problem(s)"
            print(f"{path.name}: {len(pins)} pins, Python {target.python} aarch64, "
                  f"NumPy {target.numpy}: {status}")
            for p in problems:
                print(f"  - {p}")
            failed |= bool(problems)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
