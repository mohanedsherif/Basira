"""
The detector exactly as it was before the December 2026 detection upgrade, loaded from git history,
so the old and new pipelines can be scored on identical inputs without re-implementing the old one.

LEGACY_REV is the last commit before the upgrade (c44a260). Its detector.py is compiled into the
current `basira.perception` package as `basira.perception._legacy_detector`; every module it
imports (alerts.TemporalConfirmer, phrases, Config...) still exists. Not shipped to the glasses:
this file lives under scripts/ and is used only for evaluation.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEGACY_REV = "c44a260"
_NAME = "basira.perception._legacy_detector"


def load_legacy_detector_module(rev=LEGACY_REV):
    if _NAME in sys.modules:
        return sys.modules[_NAME]
    import basira.perception  # noqa: F401  (parent package for the relative imports)
    source = subprocess.check_output(["git", "show", f"{rev}:src/basira/perception/detector.py"], cwd=ROOT)
    spec = importlib.util.spec_from_loader(_NAME, loader=None)
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "basira.perception"
    module.__file__ = f"{rev}:src/basira/perception/detector.py"
    sys.modules[_NAME] = module
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


def detector_module(pipeline):
    """'new' -> the current detector module; 'legacy' -> the pre-upgrade one."""
    if pipeline == "legacy":
        return load_legacy_detector_module()
    from basira.perception import detector
    return detector
