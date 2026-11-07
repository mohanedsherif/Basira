"""
Prove that PyTorch and torchvision in this environment belong together and actually work.

    python scripts/deploy/check_torch.py              # report; exit 1 on any problem
    python scripts/deploy/check_torch.py --expect-cpu # also require CPU-only builds (Raspberry Pi)
    python scripts/deploy/check_torch.py --json       # machine-readable report

`RuntimeError: operator torchvision::nms does not exist` is raised by `import torchvision` when
its compiled extension does not match the torch it is loaded next to: a different version, a
different build (+cpu vs PyPI), or a torchvision from apt seen through --system-site-packages
next to a torch from pip. Ultralytics only imports torchvision for streams and validation, but
EasyOCR always does, so a mismatch shows up as "reading text fails" on the Pi.

Checks, in order:
  1. torch and torchvision are installed once each on sys.path; a system copy of a different
     version (Debian python3-torch kept for other software) is accepted only when exactly one
     copy is inside the virtual environment, so the venv copy is the one imported
  2. both are loaded from the active virtual environment, not the system site-packages
  3. the versions are a released pair (torchvision 0.N+15 for torch 2.N) with the same build tag
  4. the metadata version equals the version the imported module reports
  5. with --expect-cpu: neither is a CUDA build
  6. torchvision's compiled operators load: torchvision.ops.nms runs and returns the right boxes
"""

from __future__ import annotations

import argparse
import importlib.metadata as md
import json
import sys
from pathlib import Path

PACKAGES = ("torch", "torchvision")


def split_version(version):
    """'2.12.1+cpu' -> ((2, 12, 1), 'cpu'); '0.27.1' -> ((0, 27, 1), '')."""
    public, _, local = str(version).partition("+")
    numbers = []
    for part in public.split("."):
        digits = ""
        for ch in part:             # leading digits only: "0rc1" is 0, not 01
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        numbers.append(int(digits))
        if digits != part:          # 1rc1, 0a0: stop at the pre-release marker
            break
    return tuple(numbers), local


def expected_torchvision_minor(torch_version):
    """torchvision minor released with this torch, or None if outside the known 2.x scheme."""
    (numbers, _) = split_version(torch_version)
    if len(numbers) >= 2 and numbers[0] == 2:
        return numbers[1] + 15      # 2.0 <-> 0.15 ... 2.12 <-> 0.27
    return None


def pair_problems(torch_version, vision_version):
    problems = []
    t_num, t_local = split_version(torch_version)
    v_num, v_local = split_version(vision_version)
    want = expected_torchvision_minor(torch_version)
    if want is None:
        problems.append(f"torch {torch_version} is outside the 2.x series this check knows")
    elif len(v_num) < 2 or v_num[0] != 0 or v_num[1] != want:
        problems.append(f"torchvision {vision_version} does not belong to torch {torch_version} "
                        f"(expected torchvision 0.{want}.x)")
    if t_local != v_local:
        problems.append(f"build tags differ: torch '+{t_local or 'none'}' vs torchvision "
                        f"'+{v_local or 'none'}'; they came from different indexes")
    return problems


def installed_copies(name, paths=None):
    """Every distribution of `name` visible on sys.path, as (version, location)."""
    copies = {}
    for dist in md.distributions(**({"path": list(paths)} if paths is not None else {})):
        meta_name = (dist.metadata["Name"] or "").lower().replace("_", "-")
        if meta_name == name:
            location = str(Path(dist.locate_file("")).resolve())
            copies.setdefault(location, dist.version)    # sys.path may list a directory twice
    return [(version, location) for location, version in copies.items()]


def in_virtualenv():
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def is_inside(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def run_nms():
    """Three boxes: the second overlaps the first heavily and must be suppressed."""
    import torch
    import torchvision

    boxes = torch.tensor([[0.0, 0.0, 10.0, 10.0], [1.0, 1.0, 11.0, 11.0], [50.0, 50.0, 60.0, 60.0]])
    scores = torch.tensor([0.9, 0.8, 0.7])
    keep = torchvision.ops.nms(boxes, scores, 0.5).tolist()
    if keep != [0, 2]:
        raise AssertionError(f"torchvision.ops.nms returned {keep}, expected [0, 2]")
    return keep


def check(expect_cpu=False):
    report = {"python": sys.version.split()[0], "prefix": sys.prefix, "virtualenv": in_virtualenv(),
              "problems": [], "warnings": []}
    problems, warnings = report["problems"], report["warnings"]

    for name in PACKAGES:
        copies = installed_copies(name)
        report[f"{name}_installed"] = [{"version": v, "location": loc} for v, loc in copies]
        if not copies:
            problems.append(f"{name} is not installed")
        elif len(copies) > 1:
            versions = {v for v, _ in copies}
            message = f"{name} is installed {len(copies)} times: " + "; ".join(f"{v} at {l}" for v, l in copies)
            inside = [loc for _, loc in copies if in_virtualenv() and is_inside(loc, sys.prefix)]
            if len(versions) == 1:
                warnings.append(message)        # a shadowed copy of the same version is harmless
            elif len(inside) == 1:
                # Exactly one copy in the venv, the rest in system site-packages: the venv copy
                # comes first on sys.path and is the one imported (checked again below, together
                # with a real NMS call). This is Debian python3-torch kept for other software.
                warnings.append(message + " (the venv copy shadows the system copy)")
            else:
                # No venv copy, or several: exactly how a broken mix happens when an install
                # half-fails.
                problems.append(message)
    if problems:
        return report

    try:
        import torch
    except Exception as e:                       # noqa: BLE001 - report any import failure
        problems.append(f"import torch failed: {type(e).__name__}: {e}")
        return report
    report["torch_version"] = torch.__version__
    report["torch_file"] = torch.__file__
    report["torch_cuda"] = torch.version.cuda
    try:
        import torchvision
    except Exception as e:                       # noqa: BLE001 - this is where the nms error appears
        problems.append(f"import torchvision failed: {type(e).__name__}: {e}")
        return report
    report["torchvision_version"] = torchvision.__version__
    report["torchvision_file"] = torchvision.__file__

    if in_virtualenv():
        for name, module in (("torch", torch), ("torchvision", torchvision)):
            if not is_inside(module.__file__, sys.prefix):
                problems.append(f"{name} is loaded from {module.__file__}, outside the virtual "
                                f"environment {sys.prefix} (a system package is leaking in)")
    else:
        warnings.append("not running in a virtual environment")

    for name, module in (("torch", torch), ("torchvision", torchvision)):
        meta = md.version(name)
        if split_version(meta) != split_version(module.__version__):
            problems.append(f"{name}: metadata says {meta} but the imported module is {module.__version__}")

    problems += pair_problems(torch.__version__, torchvision.__version__)

    if expect_cpu:
        if torch.version.cuda:
            problems.append(f"torch is a CUDA {torch.version.cuda} build; the Pi needs the +cpu wheel")
        if "+cu" in torchvision.__version__:
            problems.append(f"torchvision {torchvision.__version__} is a CUDA build")

    try:
        report["nms_keep"] = run_nms()
    except Exception as e:                       # noqa: BLE001
        problems.append(f"torchvision.ops.nms failed: {type(e).__name__}: {e}")
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--expect-cpu", action="store_true", help="fail on CUDA builds (Raspberry Pi)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    report = check(expect_cpu=args.expect_cpu)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Python      {report['python']}  venv={report['virtualenv']}  prefix={report['prefix']}")
        for name in PACKAGES:
            if f"{name}_version" in report:
                print(f"{name:<11} {report[f'{name}_version']}  {report[f'{name}_file']}")
        if "torch_cuda" in report:
            print(f"CUDA build  {report['torch_cuda'] or 'no (CPU only)'}")
        if "nms_keep" in report:
            print(f"nms         OK, kept boxes {report['nms_keep']}")
        for w in report["warnings"]:
            print(f"WARNING: {w}")
        for p in report["problems"]:
            print(f"PROBLEM: {p}")
        print("RESULT: " + ("PASS" if not report["problems"] else "FAIL"))
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
