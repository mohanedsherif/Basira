"""
The detector exactly as it was before the December 2026 detection upgrade, so the old and new
pipelines can be scored on identical inputs without re-implementing the old one.

LEGACY_REV is the last commit before the upgrade (c44a260). Its detector.py is compiled into the
current `basira.perception` package as `basira.perception._legacy_detector`; every module it
imports (alerts.TemporalConfirmer, phrases, Config...) still exists. Not shipped to the glasses'
runtime: this file lives under scripts/ and is used only for evaluation.

Where the source comes from, in order:
  1. git history (`git show c44a260:src/basira/perception/detector.py`), in a development checkout;
  2. legacy/detector_c44a260.py.txt next to this file, a byte-exact copy of that same git blob,
     for release archives installed without .git (the Raspberry Pi).
Both are checked against LEGACY_BLOB, the git object id of the file at LEGACY_REV, so the legacy
pipeline is always the authentic old code and never a stand-in. Anyone with the repository can
confirm the pin: `git rev-parse c44a260:src/basira/perception/detector.py`.

When neither source is available, LegacyDetectorUnavailable is raised (tests skip on it). When a
source is present but its bytes do not match the pin, LegacyDetectorCorrupt is raised: that is a
damaged or altered file, which must fail loudly rather than be skipped.
"""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEGACY_REV = "c44a260"
LEGACY_PATH = "src/basira/perception/detector.py"
LEGACY_BLOB = "0864614e393e1dd50b7a31c791622272ed8f0783"      # git object id of LEGACY_PATH at LEGACY_REV
FIXTURE = Path(__file__).resolve().parent / "legacy" / f"detector_{LEGACY_REV}.py.txt"
_NAME = "basira.perception._legacy_detector"


class LegacyDetectorUnavailable(RuntimeError):
    """Neither git history nor the versioned fixture can supply the legacy detector."""


class LegacyDetectorCorrupt(RuntimeError):
    """A legacy source was found but is not the authentic file (checksum mismatch or broken code)."""


def git_blob_id(data: bytes) -> str:
    """The id git gives a file with these exact bytes (`git hash-object`)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _from_git(rev, root):
    """(source, origin) from git history, or (None, why) when git cannot supply it."""
    try:
        source = subprocess.run(["git", "show", f"{rev}:{LEGACY_PATH}"], cwd=root, capture_output=True,
                                check=True, timeout=30).stdout
    except FileNotFoundError:
        return None, "git is not installed"
    except subprocess.CalledProcessError as e:
        message = e.stderr.decode("utf-8", "replace").strip().splitlines()
        return None, f"git could not read {rev}:{LEGACY_PATH} ({message[-1] if message else f'exit {e.returncode}'})"
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"git failed: {e}"
    return source, f"{rev}:{LEGACY_PATH}"


def _from_fixture(fixture):
    if not fixture.is_file():
        return None, f"no fixture at {fixture}"
    return fixture.read_bytes(), f"{LEGACY_REV}:{LEGACY_PATH} (fixture {fixture.name})"


def legacy_source(rev=LEGACY_REV, root=ROOT, fixture=None, expected_blob=LEGACY_BLOB):
    """(source bytes, origin) of the legacy detector, verified against the pinned git blob id."""
    fixture = FIXTURE if fixture is None else fixture
    reasons = []
    for fetch in (lambda: _from_git(rev, root), lambda: _from_fixture(fixture)):
        source, origin = fetch()
        if source is None:
            reasons.append(origin)
            continue
        actual = git_blob_id(source)
        if actual != expected_blob:
            raise LegacyDetectorCorrupt(f"{origin} has git blob id {actual}, expected {expected_blob}: "
                                        "not the authentic pre-upgrade detector")
        return source, origin
    raise LegacyDetectorUnavailable(f"legacy detector {rev}:{LEGACY_PATH} unavailable: " + "; ".join(reasons))


def load_legacy_detector_module(rev=LEGACY_REV, root=ROOT, fixture=None, expected_blob=LEGACY_BLOB):
    if _NAME in sys.modules:
        return sys.modules[_NAME]
    import basira.perception  # noqa: F401  (parent package for the relative imports)
    source, origin = legacy_source(rev, root, fixture, expected_blob)
    spec = importlib.util.spec_from_loader(_NAME, loader=None)
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "basira.perception"
    module.__file__ = f"{rev}:{LEGACY_PATH}"
    module.__legacy_origin__ = origin
    sys.modules[_NAME] = module
    try:
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    except Exception as e:
        del sys.modules[_NAME]           # never leave a half-built module cached for the next caller
        raise LegacyDetectorCorrupt(f"legacy detector from {origin} failed to load: {e!r}") from e
    return module


def detector_module(pipeline):
    """'new' -> the current detector module; 'legacy' -> the pre-upgrade one."""
    if pipeline == "legacy":
        return load_legacy_detector_module()
    from basira.perception import detector
    return detector
