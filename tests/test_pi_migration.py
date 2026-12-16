"""Raspberry Pi migration safeguards.

F3  check_torch.py proves torch and torchvision are one matched, working pair, and setup_pi.sh
    refuses installs that could mix packages (apt torch, unpinned resolution).
F7  build_release.py refuses a release whose mandatory YOLO or Piper files are unusable.
    The two editions (basira-core, basira-full) and their lock files stay consistent.

Everything here runs on Windows. None of it shows that anything works on a Raspberry Pi.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
from packaging.requirements import Requirement

import build_release
import check_torch
import pi_locks
from basira import env as basira_env
from basira.config import Config
from test_deployment import (BASH, needs_bash, executable, posix, run_group,  # noqa: F401
                             write_fake_models, world, deploy)


# ── F3: torch / torchvision pairing ───────────────────────────────────────────

@pytest.mark.parametrize("torch_v,vision_v", [
    ("2.12.1+cpu", "0.27.1+cpu"),
    ("2.12.1", "0.27.1"),
    ("2.5.1+cpu", "0.20.1+cpu"),
    ("2.0.0", "0.15.2"),
    ("2.12.1+cu130", "0.27.1+cu130"),
])
def test_released_pairs_are_accepted(torch_v, vision_v):
    assert check_torch.pair_problems(torch_v, vision_v) == []


@pytest.mark.parametrize("torch_v,vision_v,needle", [
    ("2.12.1+cpu", "0.26.0+cpu", "does not belong"),     # torch upgraded, torchvision left behind
    ("2.12.1+cpu", "0.27.1", "build tags differ"),       # torch from the CPU index, torchvision from PyPI
    ("2.12.1", "0.27.1+cpu", "build tags differ"),
    ("2.12.1+cpu", "0.27.1+cu130", "build tags differ"),
    ("3.0.0", "0.27.1", "outside the 2.x series"),
])
def test_mismatched_pairs_are_refused(torch_v, vision_v, needle):
    assert any(needle in p for p in check_torch.pair_problems(torch_v, vision_v))


def test_split_version():
    assert check_torch.split_version("2.12.1+cpu") == ((2, 12, 1), "cpu")
    assert check_torch.split_version("0.27.1") == ((0, 27, 1), "")
    assert check_torch.split_version("2.13.0rc1") == ((2, 13, 0), "")


def fake_dist(site, name, version):
    info = site / f"{name}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")


def test_two_installed_copies_are_both_found(tmp_path):
    """A pip torchvision in the venv and an apt one in dist-packages: the mix behind the nms error."""
    venv, system = tmp_path / "venv", tmp_path / "dist-packages"
    fake_dist(venv, "torchvision", "0.27.1+cpu")
    fake_dist(system, "torchvision", "0.21.0")
    copies = check_torch.installed_copies("torchvision", [str(venv), str(system)])
    assert sorted(v for v, _ in copies) == ["0.21.0", "0.27.1+cpu"]


def test_duplicate_versions_are_a_problem(monkeypatch):
    copies = {"torch": [("2.12.1+cpu", "/venv")],
              "torchvision": [("0.27.1+cpu", "/venv"), ("0.21.0", "/usr/lib/python3/dist-packages")]}
    monkeypatch.setattr(check_torch, "installed_copies", lambda name, paths=None: copies[name])
    report = check_torch.check()
    assert any("installed 2 times" in p for p in report["problems"])


def test_broken_torchvision_import_is_reported(monkeypatch):
    """What `operator torchvision::nms does not exist` looks like to the checker."""
    monkeypatch.setattr(check_torch, "installed_copies", lambda name, paths=None: [("1", "/venv")])
    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "torchvision":
            raise RuntimeError("operator torchvision::nms does not exist")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    monkeypatch.delitem(sys.modules, "torchvision", raising=False)
    report = check_torch.check()
    assert any("torchvision::nms does not exist" in p for p in report["problems"])


torch_installed = pytest.mark.skipif(
    not all(check_torch.installed_copies(n) for n in ("torch", "torchvision")),
    reason="torch/torchvision not installed")


@torch_installed
def test_this_environment_passes_and_nms_really_runs():
    report = check_torch.check()
    assert report["problems"] == [], report
    assert report["nms_keep"] == [0, 2]


@torch_installed
def test_expect_cpu_matches_the_installed_build():
    import torch
    report = check_torch.check(expect_cpu=True)
    cuda_problems = [p for p in report["problems"] if "CUDA" in p]
    assert bool(cuda_problems) == bool(torch.version.cuda)


def add_debian_torch_to_sys_path(monkeypatch, tmp_path):
    """The Pi's layout: the venv sees system site-packages, where Debian's python3-torch lives.
    Metadata only, appended after the venv, so the venv's real torch is still the one imported."""
    system = tmp_path / "dist-packages"
    fake_dist(system, "torch", "2.6.0+debian")
    fake_dist(system, "torchvision", "0.21.0")
    monkeypatch.setattr(sys, "path", [*sys.path, str(system)])
    return system


def only_the_imported_copy(monkeypatch):
    """installed_copies() reduced to the copy each module is really imported from, so a test
    can examine one check without the duplicate-copy check stopping it first."""
    import torch
    import torchvision
    modules = {"torch": torch, "torchvision": torchvision}
    real = check_torch.installed_copies

    def imported(name, paths=None):
        return [(v, loc) for v, loc in real(name, paths) if check_torch.is_inside(modules[name].__file__, loc)]
    monkeypatch.setattr(check_torch, "installed_copies", imported)


@torch_installed
@pytest.mark.parametrize("system_copy", [False, True], ids=["dev-pc", "pi-with-debian-torch"])
def test_torch_loaded_from_outside_the_venv_is_refused(monkeypatch, tmp_path, system_copy):
    """Regression (Pi, 2026-11-21): on the Pi a second, Debian torch is always visible, and with
    the fake prefix the duplicate check returned first, so the leak check under test never ran."""
    if system_copy:
        add_debian_torch_to_sys_path(monkeypatch, tmp_path)
    only_the_imported_copy(monkeypatch)
    monkeypatch.setattr(check_torch, "in_virtualenv", lambda: True)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "some-other-venv"))
    report = check_torch.check()
    assert any("outside the virtual environment" in p for p in report["problems"]), report
    assert duplicate_problems(report) == []


VENV_PAIR = ("2.12.1+cpu", "0.27.1+cpu")       # pip, inside ~/basira/venv
DEBIAN_PAIR = ("2.6.0+debian", "0.21.0")        # python3-torch in /usr/lib/python3/dist-packages
PIP_USER_PAIR = ("2.5.1", "0.20.1")             # a stray `pip install --user`


def torch_layout(monkeypatch, tmp_path, *, venv_pair, system_sites, active="basira-venv"):
    """A deterministic environment for check_torch: package discovery sees exactly the sites made
    here and nothing installed on the host. `venv_pair` (or None) goes inside the venv's own
    site-packages; `system_sites` maps a site name to the pair installed there. `active` names the
    venv sys.prefix points at, which may be a different venv than the one holding a copy.
    Returns the expected (version, location) copies of torch and torchvision, in sys.path order."""
    venv = tmp_path / "basira-venv"
    sites = [(venv / "lib" / "python3.13" / "site-packages", venv_pair)]
    sites += [(tmp_path / name, pair) for name, pair in system_sites.items()]
    expected = {"torch": [], "torchvision": []}
    for site, pair in sites:
        site.mkdir(parents=True, exist_ok=True)
        for name, version in zip(("torch", "torchvision"), pair or ()):
            fake_dist(site, name, version)
            expected[name].append((version, str(site.resolve())))
    real = check_torch.installed_copies
    monkeypatch.setattr(check_torch, "installed_copies",
                        lambda name, paths=None: real(name, [str(s) for s, _ in sites]))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / active))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "usr"))   # in_virtualenv() is really True
    # Discovery is what these tests examine; the host's real torch must not be imported. A
    # None entry makes `import torch` fail at once, which also shows the check got that far.
    monkeypatch.setitem(sys.modules, "torch", None)
    return expected


def assert_reported_copies(report, expected):
    """The report names each copy, with its version and location, structurally and in the text."""
    for name, copies in expected.items():
        assert [(c["version"], c["location"]) for c in report[f"{name}_installed"]] == copies
        if len(copies) > 1:
            lines = [m for m in report["problems"] + report["warnings"]
                     if m.startswith(f"{name} is installed {len(copies)} times: ")]
            assert len(lines) == 1, report
            assert all(f"{v} at {loc}" in lines[0] for v, loc in copies), lines[0]


def duplicate_problems(report):
    return [p for p in report["problems"] if " is installed " in p]


@pytest.mark.parametrize("system_sites", [
    {"dist-packages": DEBIAN_PAIR, "user-site": PIP_USER_PAIR},
    {"dist-packages": DEBIAN_PAIR, "injected-debian": DEBIAN_PAIR, "user-site": PIP_USER_PAIR},
], ids=["two-system-copies", "three-system-copies"])
def test_a_venv_holding_no_copy_next_to_system_copies_is_a_duplicate_problem(monkeypatch, tmp_path,
                                                                            system_sites):
    """A venv without its own torch, seeing several different system copies: which one gets
    imported depends on sys.path order, so the mix is refused before anything is imported.
    Regression (Pi, 2026-11-22): the old version of this test also counted the host's real
    torch copies, so the Pi reported 3 copies where the test expected 2."""
    expected = torch_layout(monkeypatch, tmp_path, venv_pair=None, system_sites=system_sites)
    report = check_torch.check()
    assert report["virtualenv"] is True
    assert_reported_copies(report, expected)
    assert len(duplicate_problems(report)) == 2, report      # torch and torchvision
    assert not any(check_torch.is_inside(loc, sys.prefix) for _, loc in expected["torch"])
    assert "torch_version" not in report                       # stopped before the import


def test_pi_layout_venv_copy_shadows_the_debian_copies(monkeypatch, tmp_path):
    """The Pi's real layout under test: the BASIRA venv pair, Debian's python3-torch and the
    copy a test injects. Exactly one copy sits in the active venv, so it is imported first:
    a warning naming all three, not a problem."""
    expected = torch_layout(monkeypatch, tmp_path, venv_pair=VENV_PAIR,
                            system_sites={"dist-packages": DEBIAN_PAIR, "injected-debian": DEBIAN_PAIR})
    report = check_torch.check()
    assert_reported_copies(report, expected)
    assert len(expected["torch"]) == 3 and duplicate_problems(report) == []
    assert sum(w.endswith("(the venv copy shadows the system copy)") for w in report["warnings"]) == 2
    assert check_torch.is_inside(expected["torch"][0][1], sys.prefix)
    assert len(report["problems"]) == 1 and report["problems"][0].startswith("import torch failed")


def test_pi_layout_seen_from_a_different_venv_is_a_duplicate_problem(monkeypatch, tmp_path):
    """The same three copies, but the active venv is another one (what the old test set up with
    its fake prefix): no copy is inside it, so all three are reported, with their locations."""
    expected = torch_layout(monkeypatch, tmp_path, venv_pair=VENV_PAIR, active="some-other-venv",
                            system_sites={"dist-packages": DEBIAN_PAIR, "injected-debian": DEBIAN_PAIR})
    report = check_torch.check()
    assert_reported_copies(report, expected)
    assert len(duplicate_problems(report)) == 2 and len(expected["torchvision"]) == 3
    assert "torch_version" not in report


def test_a_same_version_shadow_is_only_a_warning(monkeypatch, tmp_path):
    """Two copies of one version (a venv copy and its system twin) cannot mix."""
    expected = torch_layout(monkeypatch, tmp_path, venv_pair=DEBIAN_PAIR,
                            system_sites={"dist-packages": DEBIAN_PAIR})
    report = check_torch.check()
    assert_reported_copies(report, expected)
    assert duplicate_problems(report) == []
    assert sum(" is installed 2 times: " in w for w in report["warnings"]) == 2


@torch_installed
def test_this_environment_still_passes_with_a_shadowed_system_copy(monkeypatch, tmp_path):
    """The real check on the Pi's layout: the venv pair shadows Debian's and NMS still runs."""
    add_debian_torch_to_sys_path(monkeypatch, tmp_path)
    report = check_torch.check()
    if check_torch.in_virtualenv():
        assert report["problems"] == [], report
        assert sum("shadows the system copy" in w for w in report["warnings"]) == 2
    else:                                   # not in a venv: different copies are a problem
        assert duplicate_problems(report), report


@torch_installed
def test_cli_exit_code_and_json(root):
    out = subprocess.run([sys.executable, str(root / "scripts/deploy/check_torch.py"), "--json"],
                         capture_output=True, text=True, timeout=120)
    report = json.loads(out.stdout)
    assert out.returncode == (1 if report["problems"] else 0)
    assert report["torch_version"] and report["torchvision_version"]


# ── F7: mandatory models in the release ───────────────────────────────────────

def make_repo(tmp_path, edition="full"):
    repo = tmp_path / "repo"
    (repo / "src" / "basira").mkdir(parents=True)
    (repo / "src" / "basira" / "app.py").write_text("x = 1\n", encoding="utf-8")
    write_fake_models(repo / "models", edition)
    return repo


@pytest.mark.parametrize("edition", build_release.EDITIONS)
def test_complete_models_build(tmp_path, edition):
    repo = make_repo(tmp_path, edition)
    _, count, manifest = build_release.build(tmp_path / "out", edition, root=repo)
    assert manifest["edition"] == edition and count == len(manifest["files"])


@pytest.mark.parametrize("relative,damage,why", [
    ("exported/yolo11n/yolo11n_416_ncnn_model/model.ncnn.bin", "delete", "missing"),
    ("exported/yolo11n/yolo11n_416_ncnn_model/metadata.yaml", "delete", "missing"),
    ("exported/yolo11n/yolo11n_320_ncnn_model/model.ncnn.param", "garbage", "not an NCNN .param"),
    ("exported/yolo11n/yolo11n_320_ncnn_model/model.ncnn.bin", "pointer", "Git LFS pointer"),
    ("piper/en_US-lessac-medium.onnx", "delete", "missing"),
    ("piper/ar_JO-kareem-medium.onnx", "empty", "empty"),
    ("piper/ar_JO-kareem-medium.onnx.json", "garbage", "not valid JSON"),
])
@pytest.mark.parametrize("edition", build_release.EDITIONS)
def test_unusable_mandatory_yolo_or_piper_file_stops_the_build(tmp_path, edition, relative, damage, why):
    repo = make_repo(tmp_path, edition)
    path = repo / "models" / relative
    if damage == "delete":
        path.unlink()
    elif damage == "empty":
        path.write_bytes(b"")
    elif damage == "pointer":
        path.write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\n")
    else:
        path.write_bytes(b"\x00garbage")
    with pytest.raises(SystemExit, match=why):
        build_release.build(tmp_path / "out", edition, root=repo)
    assert not (tmp_path / "out").exists()      # nothing half-built is left to deploy


def test_full_edition_requires_its_feature_models(tmp_path):
    repo = make_repo(tmp_path, "full")
    (repo / "models" / "easyocr" / "arabic.pth").unlink()
    with pytest.raises(SystemExit, match="OCR"):
        build_release.build(tmp_path / "out", "full", root=repo)


def test_core_edition_does_not_need_or_ship_feature_models(tmp_path):
    repo = make_repo(tmp_path, "core")
    build_release.build(tmp_path / "out", "core", root=repo)
    shipped = {p.relative_to(tmp_path / "out" / "models").as_posix()
               for p in (tmp_path / "out" / "models").rglob("*") if p.is_file()}
    assert not any(s.startswith(("easyocr/", "face_", "midas")) for s in shipped)


def test_optional_validation_model_may_be_absent(tmp_path, capsys):
    repo = make_repo(tmp_path, "full")
    for f in build_release._ncnn("yolo11n_224"):
        (repo / "models" / f).unlink()
    build_release.build(tmp_path / "out", "full", root=repo)
    assert "yolo11n_224_ncnn not included" in capsys.readouterr().out


def test_model_manifest_matches_the_shipped_files(tmp_path):
    repo = make_repo(tmp_path, "full")
    _, _, manifest = build_release.build(tmp_path / "out", "full", root=repo)
    models_out = tmp_path / "out" / "models"
    for entry in manifest["files"]:
        assert entry["sha256"] == build_release.sha256(models_out / entry["path"])
        assert entry["bytes"] == (models_out / entry["path"]).stat().st_size
        assert entry["feature"]
    listed = (models_out / "MANIFEST.sha256").read_text().splitlines()
    assert any(line.endswith("  MODEL_MANIFEST.json") for line in listed)
    assert any(line.endswith("  RELEASE") for line in (tmp_path / "out/app/MANIFEST.sha256").read_text().splitlines())


def installed_edition(app_root):
    """The edition of an installed release (its app/RELEASE says `edition=…`), or None in a
    development checkout, which has no RELEASE file and must hold the models of every edition."""
    release = Path(app_root) / "RELEASE"
    if not release.is_file():
        return None
    for line in release.read_text(encoding="utf-8").splitlines():
        if line.startswith("edition="):
            edition = line.split("=", 1)[1].strip()
            if edition not in build_release.EDITIONS:
                raise ValueError(f"{release}: unknown edition {edition!r}")
            return edition
    raise ValueError(f"{release} names no edition")      # never guess: that would hide a check


@pytest.mark.parametrize("edition", build_release.EDITIONS)
def test_this_repository_has_every_mandatory_model(root, edition):
    """A development checkout checks every edition. An installed release (the Pi) holds only its
    own edition's models (app/models -> ~/basira/models), so the other edition is skipped with
    the reason, never passed: on 2026-11-21 [full] failed on the Core-only Pi."""
    installed = installed_edition(root)
    if installed is not None and edition != installed:
        pytest.skip(f"installed release is basira-{installed}; basira-{edition} models are not shipped with it")
    _, problems, _ = build_release.check_models(root / "models", edition)
    assert problems == []


def test_edition_detection_for_checkouts_and_releases(tmp_path):
    assert installed_edition(tmp_path) is None                   # development checkout
    (tmp_path / "RELEASE").write_text("edition=core\nprofile=basira-core\nsource_revision=abc\n",
                                      encoding="utf-8")
    assert installed_edition(tmp_path) == "core"
    (tmp_path / "RELEASE").write_text("profile=basira-core\n", encoding="utf-8")
    with pytest.raises(ValueError, match="names no edition"):
        installed_edition(tmp_path)
    (tmp_path / "RELEASE").write_text("edition=everything\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown edition"):
        installed_edition(tmp_path)


def test_core_only_install_checks_core_and_skips_full(tmp_path):
    """The Pi of 2026-11-21: an installed Core release with only Core models."""
    app = make_repo(tmp_path, "core")
    (app / "RELEASE").write_text("edition=core\n", encoding="utf-8")
    test_this_repository_has_every_mandatory_model(app, "core")             # really checked
    with pytest.raises(pytest.skip.Exception, match="basira-core; basira-full models"):
        test_this_repository_has_every_mandatory_model(app, "full")
    (app / "models" / "piper" / "en_US-lessac-medium.onnx").unlink()       # and a Core gap still fails
    with pytest.raises(AssertionError):
        test_this_repository_has_every_mandatory_model(app, "core")


def test_a_real_release_names_its_edition(tmp_path):
    """build_release writes the line installed_edition() reads; a format change must fail here."""
    repo = make_repo(tmp_path, "core")
    build_release.build(tmp_path / "out", "core", root=repo)
    assert installed_edition(tmp_path / "out" / "app") == "core"


def test_this_checkout_checks_every_edition(root):
    """No coverage is lost on the development PC: both editions are really checked here."""
    if installed_edition(root) is not None:
        pytest.skip("running from an installed release, not a development checkout")
    for edition in build_release.EDITIONS:
        _, problems, _ = build_release.check_models(root / "models", edition)
        assert problems == [], edition


def test_unused_models_are_not_shipped():
    shipped = {f for m in build_release.MODELS for f in m.files}
    for excluded in ("yolo11n.pt", "midas_v21_small_256.onnx", "yolo26n.pt"):
        assert excluded not in shipped
    assert not any(f.endswith(("model_ncnn.py", ".onnx")) and "exported/" in f for f in shipped)


def test_pi_profile_does_not_load_the_unshipped_pt_model(root):
    pi = basira_env.parse_env_file(root / "config/profiles/pi.env")
    shipped = {f for m in build_release.MODELS for f in m.files}
    for key in ("BASIRA_MODEL_PATH", "BASIRA_FALLBACK_MODEL_PATH"):
        directory = pi[key].removeprefix("models/")
        assert f"{directory}/model.ncnn.bin" in shipped, key


# ── lock files ────────────────────────────────────────────────────────────────

TARGET = pi_locks.TARGETS["trixie"]


@pytest.mark.parametrize("filename,ok", [
    ("torch-2.12.1+cpu-cp313-cp313-manylinux_2_28_aarch64.whl", True),
    ("ai_edge_litert-2.3.0-cp313-cp313-manylinux_2_27_aarch64.whl", True),
    ("requests-2.34.2-py3-none-any.whl", True),
    ("shapely-2.2.0-cp313-cp313-manylinux2014_aarch64.manylinux_2_17_aarch64.whl", True),
    ("x-1.0-cp312-abi3-manylinux_2_28_aarch64.whl", True),
    ("torch-2.12.1+cpu-cp313-cp313t-manylinux_2_28_aarch64.whl", False),   # free-threaded
    ("x-1.0-cp313-cp313-manylinux_2_45_aarch64.whl", False),                # glibc too new
    ("x-1.0-cp313-cp313-manylinux_2_28_x86_64.whl", False),
    ("x-1.0-cp312-cp312-manylinux_2_28_aarch64.whl", False),
    ("x-1.0.tar.gz", False),
])
def test_wheel_matching(filename, ok):
    assert pi_locks.wheel_matches(filename, TARGET) is ok


def fake_fetch(table):
    def fetch(name, version):
        wheel, requires_python, deps = table[name]
        return pi_locks.WheelInfo(wheel, requires_python, deps)
    return fetch


def test_a_closed_lock_passes():
    pins = {"app": "1.0", "lib": "2.0"}
    fetch = fake_fetch({"app": ("app.whl", ">=3.10", ["lib>=2", "numpy>=1.23"]),
                        "lib": ("lib.whl", None, ['colorama; sys_platform == "win32"'])})
    assert pi_locks.check_lock(pins, ["app"], TARGET, fetch) == []


@pytest.mark.parametrize("table,needle", [
    ({"app": ("app.whl", None, ["lib"])}, "lib is needed but not pinned"),
    ({"app": (None, None, [])}, "no Linux aarch64 wheel"),
    ({"app": ("app.whl", "<3.11", [])}, "Requires-Python <3.11 excludes 3.13"),      # backports-strenum 1.3.1
    ({"app": ("app.whl", None, ["numpy>=2.3"])}, "system NumPy is 2.2.4"),
])
def test_lock_problems_are_found(table, needle):
    problems = pi_locks.check_lock({"app": "1.0"}, ["app"], TARGET, fake_fetch(table))
    assert any(needle in p for p in problems), problems


def test_pin_outside_a_dependency_range_is_found():
    fetch = fake_fetch({"app": ("a.whl", None, ["lib>=3"]), "lib": ("l.whl", None, [])})
    problems = pi_locks.check_lock({"app": "1", "lib": "2.0"}, ["app"], TARGET, fetch)
    assert any("requires lib>=3" in p for p in problems)


def test_unneeded_pin_is_found():
    fetch = fake_fetch({"app": ("a.whl", None, []), "extra": ("e.whl", None, [])})
    problems = pi_locks.check_lock({"app": "1", "extra": "1"}, ["app"], TARGET, fetch)
    assert any("not needed by any root: extra" in p for p in problems)


def test_markers_are_evaluated_for_the_pi_not_this_pc():
    reqs = pi_locks.active_requirements(
        ['numpy>=1.26; python_version >= "3.12"', 'pywin32; sys_platform == "win32"',
         'nvidia-x; platform_machine == "x86_64"', 'thing; extra == "docs"', "always"],
        pi_locks.TARGETS["bookworm"])
    assert [r.name for r in reqs] == ["always"]


def test_core_lock_is_derived_from_the_full_one():
    full = {"app": "1", "lib": "2", "ocr": "3"}
    fetch = fake_fetch({"app": ("a.whl", None, ["lib"]), "lib": ("l.whl", None, []), "ocr": ("o.whl", None, [])})
    original = pi_locks.CORE_ROOTS
    try:
        pi_locks.CORE_ROOTS = ["app"]
        text = pi_locks.derive_core(full, ["# full header", "# ocr is pinned for a reason"], TARGET, fetch)
    finally:
        pi_locks.CORE_ROOTS = original
    assert "app==1\nlib==2\n" in text and "ocr==" not in text
    assert "ocr is pinned" not in text      # header notes about dropped packages go too


@pytest.mark.parametrize("codename", sorted(pi_locks.TARGETS))
def test_committed_core_lock_is_a_subset_of_the_full_lock(codename):
    core, _ = pi_locks.read_lock(pi_locks.lock_path(codename, "core"))
    full, _ = pi_locks.read_lock(pi_locks.lock_path(codename, "full"))
    assert core and set(core) < set(full)
    assert all(full[name] == version for name, version in core.items())
    for heavy in ("scikit-image", "ai-edge-litert", "edge-tts", "shapely"):
        assert heavy not in core and heavy in full


@pytest.mark.parametrize("codename", sorted(pi_locks.TARGETS))
@pytest.mark.parametrize("edition", ["core", "full"])
def test_locks_pin_a_matched_cpu_torch_pair_and_no_numpy(codename, edition):
    pins, _ = pi_locks.read_lock(pi_locks.lock_path(codename, edition))
    assert pins["torch"].endswith("+cpu") and pins["torchvision"].endswith("+cpu")
    assert check_torch.pair_problems(pins["torch"], pins["torchvision"]) == []
    assert "numpy" not in pins
    assert not any(name.startswith("nvidia-") and name != "nvidia-ml-py" for name in pins)


def test_edition_roots_cover_the_requirement_files(root):
    declared = set()
    for name in ("requirements.txt", "requirements-pi.txt"):
        for line in (root / name).read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith(("-", "--")):
                declared.add(pi_locks.canonicalize_name(Requirement(line).name))
    roots = {pi_locks.canonicalize_name(r) for r in pi_locks.EDITIONS["full"]}
    assert declared - pi_locks.SYSTEM_PACKAGES <= roots


# ── profiles ──────────────────────────────────────────────────────────────────

def project(tmp_path, profiles):
    (tmp_path / "config" / "profiles").mkdir(parents=True)
    for name, text in profiles.items():
        (tmp_path / "config" / "profiles" / f"{name}.env").write_text(text, encoding="utf-8")
    return tmp_path


def test_profile_extends_its_base(tmp_path):
    root = project(tmp_path, {"pi": "A=base\nB=base\n", "edition": "BASIRA_PROFILE_EXTENDS=pi\nB=own\n"})
    assert basira_env.profile_values(root, "edition") == {"A": "base", "B": "own"}


def test_profile_inheritance_loop_is_an_error(tmp_path):
    root = project(tmp_path, {"a": "BASIRA_PROFILE_EXTENDS=b\n", "b": "BASIRA_PROFILE_EXTENDS=a\n"})
    with pytest.raises(ValueError, match="loop"):
        basira_env.profile_values(root, "a")


def test_unknown_profile_fails_validation(monkeypatch):
    monkeypatch.setattr(Config, "PROFILE", "basira-cor")
    assert any("basira-cor" in p for p in Config.validate())


FLAGS = ["CAMERA_BACKEND", "MODEL_PATH", "API_ENABLED", "SOS_DRY_RUN", "OCR_ENABLED", "FACE_RECOGNITION",
         "DEPTH_ESTIMATION", "SCENE_VLM_ENABLED", "COLOR_DETECTION", "CURRENCY_DETECTION",
         "EMOTION_DETECTION", "TTS_ALLOW_CLOUD", "API_HOST", "CLOTHING_COLOR_ENABLED",
         "DEPTH_METRIC_FUSION", "DISTANCE_MODE"]


def edition_config(root, profile):
    code = ("import json; from basira.config import Config; "
            f"print(json.dumps({{k: str(getattr(Config, k)) for k in {FLAGS!r}}}))")
    env = {k: v for k, v in os.environ.items() if not k.startswith("BASIRA_")}
    env.update(BASIRA_PROFILE=profile, PYTHONPATH=str(root / "src"), BASIRA_ENV_FILE="none")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.parametrize("profile", ["basira-core", "basira-full"])
def test_editions_keep_the_pi_base_and_unreliable_features_off(root, profile):
    cfg = edition_config(root, profile)
    assert cfg["CAMERA_BACKEND"] == "picamera2"
    assert cfg["MODEL_PATH"].replace("\\", "/").endswith("yolo11n_416_ncnn_model")
    assert cfg["API_ENABLED"] == "True" and cfg["SOS_DRY_RUN"] == "True"
    for unreliable in ("CURRENCY_DETECTION", "EMOTION_DETECTION", "COLOR_DETECTION",
                       "CLOTHING_COLOR_ENABLED", "DEPTH_ESTIMATION", "SCENE_VLM_ENABLED", "TTS_ALLOW_CLOUD",
                       "FACE_RECOGNITION", "DEPTH_METRIC_FUSION"):
        assert cfg[unreliable] == "False", unreliable
    assert cfg["DISTANCE_MODE"] == "off", "no spoken metres until a distance method is validated"


def test_core_turns_off_what_it_does_not_install(root):
    cfg = edition_config(root, "basira-core")
    assert cfg["OCR_ENABLED"] == "False" and cfg["FACE_RECOGNITION"] == "False"


def test_full_turns_on_ocr_but_keeps_faces_off_until_validated(root):
    # Face recognition ships in the full edition but stays off by default until
    # the track-based identity work is validated on the Pi (Phase 1, Task 1).
    cfg = edition_config(root, "basira-full")
    assert cfg["OCR_ENABLED"] == "True" and cfg["FACE_RECOGNITION"] == "False"


def test_every_feature_module_is_still_in_the_code(root):
    for module in ("currency_detector", "emotion_detector", "depth_estimator", "ocr_reader",
                   "face_recognizer", "color_detector", "scene_describer"):
        assert (root / "src/basira/perception" / f"{module}.py").is_file(), module


# ── setup_pi.sh guards, run for real in a sandbox ─────────────────────────────

SANDBOX_NUMPY = "2.2.4"

# The venv's python inside the sandbox. It records every call and does nothing: no pip, no
# downloads, no torch. A real interpreter here is what made three tests download torch on the
# Pi (2026-11-21) until the 60 s timeout.
STUB_VENV_PYTHON = """#!/usr/bin/env bash
echo "venv-python $*" >> "{log}"
[ "$1" = "-" ] && cat >/dev/null                       # heredoc script (the pip check filter)
[ "$1" = "-c" ] && case "$2" in *secrets.token_urlsafe*) echo sandbox-token ;; esac
exit 0
"""

# python3 on PATH: answers --version, turns `-m venv DIR` into the stub above, and trips on
# anything else, so setup_pi.sh can never reach a real interpreter through PATH.
FAKE_PYTHON3 = """#!/usr/bin/env bash
echo "python3 $*" >> "{log}"
if [ "$1" = "--version" ]; then echo "Python 3.13.5"; exit 0; fi
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
    dir="${{@: -1}}"; mkdir -p "$dir/bin"; cp "{stub}" "$dir/bin/python"; chmod +x "$dir/bin/python"; exit 0
fi
echo "TRIPWIRE python3 $*" >> "{log}"; exit 97
"""

# BASIRA_SYSTEM_PYTHON (setup_pi.sh's /usr/bin/python3): only the read-only NumPy query.
FAKE_SYSTEM_PYTHON = """#!/usr/bin/env bash
echo "system-python $*" >> "{log}"
case "$2" in *numpy.__version__*) echo "{numpy}"; exit 0 ;; esac
echo "TRIPWIRE system-python $*" >> "{log}"; exit 97
"""

# Anything that installs, downloads or changes the system outside sudo. setup_pi.sh never calls
# these directly; if it ever does, the test fails instead of the Pi changing.
TRIPWIRE_TOOLS = ("pip", "pip3", "curl", "wget", "systemctl", "loginctl", "usermod", "useradd",
                  "apt", "dpkg", "tee", "git")

# Belt and braces: even a pip that slipped past the stubs finds no index and no network.
NO_NETWORK = {"PIP_NO_INDEX": "1", "PIP_INDEX_URL": "http://127.0.0.1:9/blocked",
              "PIP_EXTRA_INDEX_URL": "", "PIP_FIND_LINKS": "",
              "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
              "http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9", "NO_PROXY": ""}


def tripwires(log):
    return [line for line in log.read_text().splitlines() if line.startswith("TRIPWIRE")] if log.exists() else []


@pytest.fixture
def pi_sandbox(tmp_path, root):
    """setup_pi.sh against a sandbox HOME. Every privileged, installing or networked step is a
    recording fake; `run` fails the test the moment a tripwire fires."""
    home = tmp_path / "home"
    app = home / "basira" / "app"
    (app / "config" / "profiles").mkdir(parents=True)
    (app / "deployment").mkdir()
    (app / "scripts" / "deploy").mkdir(parents=True)
    (app / "requirements-pi.txt").write_text("numpy\n", encoding="utf-8")
    (app / ".env.example").write_text("BASIRA_API_TOKEN=\n", encoding="utf-8")
    for edition in ("core", "full"):
        (app / "config" / "profiles" / f"basira-{edition}.env").write_text("X=1\n", encoding="utf-8")
    (app / "deployment" / "requirements-pi-trixie-core.lock").write_text("torch==2.12.1+cpu\n", encoding="utf-8")
    script = app / "scripts" / "deploy" / "setup_pi.sh"
    script.write_bytes((root / "scripts" / "deploy" / "setup_pi.sh").read_bytes())
    os_release = tmp_path / "os-release"
    os_release.write_text('PRETTY_NAME="Fake Trixie"\nVERSION_CODENAME=trixie\n', encoding="utf-8")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log = tmp_path / "privileged.log"
    lg = posix(log)
    executable(fake_bin / "uname", '#!/usr/bin/env bash\necho aarch64\n')
    executable(fake_bin / "dpkg-query", '#!/usr/bin/env bash\nexit 0\n')
    for tool in ("sudo", "apt-get"):     # must never be reached by the refusals under test
        executable(fake_bin / tool, f'#!/usr/bin/env bash\necho "{tool} $*" >> "{lg}"\nexit 1\n')
    for tool in TRIPWIRE_TOOLS:
        executable(fake_bin / tool, f'#!/usr/bin/env bash\necho "TRIPWIRE {tool} $*" >> "{lg}"\nexit 97\n')
    stub = tmp_path / "stub-venv-python"
    executable(stub, STUB_VENV_PYTHON.format(log=lg))
    executable(fake_bin / "python3", FAKE_PYTHON3.format(log=lg, stub=posix(stub)))
    system_python = tmp_path / "system-python3"
    executable(system_python, FAKE_SYSTEM_PYTHON.format(log=lg, numpy=SANDBOX_NUMPY))

    def run(*args):
        env = {**os.environ, **NO_NETWORK, "HOME": posix(home), "BASIRA_OS_RELEASE": posix(os_release),
               "BASIRA_SYSTEM_PYTHON": posix(system_python)}
        command = f'export PATH="{posix(fake_bin)}:$PATH"; hash -r; bash "{posix(script)}" {" ".join(args)}'
        done = run_group([BASH, "-c", command], env=env, text=True, encoding="utf-8", errors="replace",
                         timeout=60)
        assert not tripwires(log), f"setup_pi.sh reached a real tool: {tripwires(log)}\n{done.stdout}{done.stderr}"
        return done

    def calls():
        return log.read_text().splitlines() if log.exists() else []

    def privileged():
        return [c for c in calls() if c.startswith(("sudo ", "apt-get "))]
    return types.SimpleNamespace(run=run, app=app, home=home, fake_bin=fake_bin, log=log, calls=calls,
                                 privileged=privileged)


@needs_bash
def test_setup_refuses_apt_pytorch(pi_sandbox):
    executable(pi_sandbox.fake_bin / "dpkg-query",
               "#!/usr/bin/env bash\necho 'python3-torch install ok installed'\n"
               "echo 'python3-torchvision install ok installed'\n")
    done = pi_sandbox.run()
    assert done.returncode != 0
    assert "python3-torch python3-torchvision" in done.stderr
    assert not pi_sandbox.privileged()      # refused before any apt or sudo call


@needs_bash
def test_setup_refuses_to_install_without_a_lock(pi_sandbox):
    done = pi_sandbox.run("--edition", "full")      # only the core lock exists in the sandbox
    assert done.returncode != 0 and "no lock file for trixie" in done.stderr
    assert not pi_sandbox.privileged()


@needs_bash
def test_setup_rejects_an_unknown_edition(pi_sandbox):
    done = pi_sandbox.run("--edition", "everything")
    assert done.returncode != 0 and "must be core or full" in done.stderr


def test_setup_installs_only_pinned_wheels_and_gates_on_the_torch_check(root):
    text = (root / "scripts/deploy/setup_pi.sh").read_text(encoding="utf-8")
    install = text[text.index('-m pip install --no-deps --only-binary=:all:'):]
    assert '-r "$LOCK"' in install[:300]
    assert "check_torch.py\" --expect-cpu" in text and "pip check" in text
    assert '-r "$APP/requirements-pi.txt"' not in text     # the old unpinned fallback is gone


def test_verify_runs_the_torch_check(root):
    text = (root / "scripts/deploy/verify_pi.sh").read_text(encoding="utf-8")
    assert "check_torch.py\" --expect-cpu" in text


# ── read-only first inspection ────────────────────────────────────────────────

@needs_bash
def test_readonly_inspection_parses(root):
    done = subprocess.run([BASH, "-n", "scripts/deploy/pi_readonly_inspect.sh"], cwd=root,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_readonly_inspection_changes_nothing(root):
    text = (root / "scripts/deploy/pi_readonly_inspect.sh").read_text(encoding="utf-8")
    code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    for forbidden in ("sudo", "apt", "pip install", "rm ", "mv ", "cp ", "mkdir", "tee ", "systemctl start",
                      "systemctl stop", "systemctl enable", "systemctl restart", "chmod", "chown", " > ", ">>"):
        assert forbidden not in code, forbidden
    assert b"\r\n" not in (root / "scripts/deploy/pi_readonly_inspect.sh").read_bytes()


def test_core_never_speaks_distances(root):
    code = "from basira.config import Config; print(Config.DISTANCE_MODE)"
    env = {k: v for k, v in os.environ.items() if not k.startswith("BASIRA_")}
    env.update(BASIRA_PROFILE="basira-core", PYTHONPATH=str(root / "src"), BASIRA_ENV_FILE="none")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "off", out.stderr


def test_inspection_masks_secrets_and_never_prints_env_files(root):
    text = (root / "scripts/deploy/pi_readonly_inspect.sh").read_text(encoding="utf-8")
    code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    assert "mask <" in text                                  # pip.conf is shown only through mask()
    for leak in ('cat "$HOME/basira/.env"', "cat ~/basira/.env", "printenv", "history", ".ssh/", "-o args"):
        assert leak not in code, leak


def test_setup_ignores_pip_configuration_files(root):
    text = (root / "scripts/deploy/setup_pi.sh").read_text(encoding="utf-8")
    assert "export PIP_CONFIG_FILE=/dev/null" in text


# ── release archive and install_release.sh (Windows-friendly route, no SSH keys) ──

def git_repo(tmp_path, edition="core", version=b"v1", app_text="x = 1\n"):
    """A committed miniature project, so build_release sees a clean revision."""
    if shutil.which("git") is None:
        pytest.skip("git executable not installed: archive tests build a temporary git repository")
    repo = tmp_path / f"repo-{version.decode()}"
    (repo / "src" / "basira").mkdir(parents=True)
    (repo / "src" / "basira" / "app.py").write_text(app_text, encoding="utf-8")
    (repo / "deployment").mkdir()
    (repo / "deployment" / "requirements-pi-trixie-core.lock").write_text("torch==2.12.1+cpu\n", encoding="utf-8")
    (repo / "deployment" / "requirements-pi-trixie.lock").write_text("torch==2.12.1+cpu\neasyocr==1\n",
                                                                      encoding="utf-8")
    (repo / "scripts" / "deploy").mkdir(parents=True)
    for name in ("install_release.sh", "health_gate.sh"):
        (repo / "scripts" / "deploy" / name).write_bytes(
            (Path(__file__).resolve().parents[1] / "scripts/deploy" / name).read_bytes())
    write_fake_models(repo / "models", edition, version=version)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run(git + args, cwd=repo, check=True, capture_output=True)
    return repo


def build_archive(tmp_path, repo, edition="core"):
    out = tmp_path / f"dist-{repo.name}" / "release"
    build_release.build(out, edition, root=repo)
    return build_release.write_archive(out, edition, root=repo)


def test_archive_refuses_uncommitted_code(tmp_path):
    repo = git_repo(tmp_path)
    (repo / "src" / "basira" / "app.py").write_text("x = 2\n", encoding="utf-8")
    out = tmp_path / "dist" / "release"
    build_release.build(out, "core", root=repo)
    with pytest.raises(SystemExit, match="commit the code first"):
        build_release.write_archive(out, "core", root=repo)


def test_archive_refuses_untracked_file_in_shipped_code(tmp_path):
    repo = git_repo(tmp_path)
    (repo / "src" / "basira" / "new_module.py").write_text("y = 1\n", encoding="utf-8")
    out = tmp_path / "dist" / "release"
    build_release.build(out, "core", root=repo)
    with pytest.raises(SystemExit, match="commit the code first"):
        build_release.write_archive(out, "core", root=repo)


def test_archive_ignores_unrelated_untracked_files(tmp_path):
    repo = git_repo(tmp_path)
    (repo / "notes.md").write_text("scratch\n", encoding="utf-8")       # never shipped
    archive, _, manifest = build_archive(tmp_path, repo)
    assert "dirty" not in manifest["source_revision"]
    assert "notes.md" not in {f["path"] for f in manifest["app_files"]}


def test_archive_records_commit_pins_and_checksums(tmp_path):
    import hashlib
    import tarfile
    repo = git_repo(tmp_path)
    archive, digest, manifest = build_archive(tmp_path, repo)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert manifest["source_commit"] == commit and "dirty" not in manifest["source_revision"]
    assert archive.name == f"basira-core-{manifest['source_revision']}.tar.gz"
    assert commit.startswith(manifest["source_revision"])
    assert manifest["python_packages"] == {"trixie": {"torch": "2.12.1+cpu"}}     # core lock only
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    assert (archive.parent / f"{archive.name}.sha256").read_text() == f"{digest}  {archive.name}\n"
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    top = archive.name[:-len(".tar.gz")]
    assert f"{top}/RELEASE_MANIFEST.json" in names
    assert f"{top}/app/scripts/deploy/install_release.sh" in names
    assert all(n.startswith(top + "/") for n in names)
    shipped = {n[len(f"{top}/models/"):] for n in names if n.startswith(f"{top}/models/")}
    assert {f["path"] for f in manifest["model_files"]} <= shipped


@pytest.fixture
def pi_home(tmp_path):
    """Fake Pi tools for install_release.sh; run(script, *args) runs it with HOME in the sandbox."""
    home = tmp_path / "pihome"
    home.mkdir()
    fake_bin = tmp_path / "pibin"
    fake_bin.mkdir()
    executable(fake_bin / "uname", "#!/usr/bin/env bash\necho aarch64\n")
    executable(fake_bin / "python3", "#!/usr/bin/env bash\necho 3.13\n")
    executable(fake_bin / "dpkg-query", "#!/usr/bin/env bash\nexit 0\n")
    executable(fake_bin / "systemctl", '#!/usr/bin/env bash\n[ -f "$HOME/service-active" ]\n')
    executable(fake_bin / "df", "#!/usr/bin/env bash\necho 'Filesystem 1M-blocks Used Available Use% Mounted'\n"
                                "echo '/dev/root 60000 10000 50000 17% /'\n")
    os_release = tmp_path / "os-release"
    os_release.write_text('PRETTY_NAME="Fake Trixie"\nVERSION_CODENAME=trixie\n', encoding="utf-8")

    def run(script, *args, **extra_env):
        env = {**os.environ, "HOME": posix(home), "BASIRA_OS_RELEASE": posix(os_release), **extra_env}
        command = f'export PATH="{posix(fake_bin)}:$PATH"; hash -r; bash "{posix(script)}" {" ".join(args)}'
        return run_group([BASH, "-c", command], env=env, text=True,
                         encoding="utf-8", errors="replace", timeout=120)
    return types.SimpleNamespace(home=home, run=run, bin=fake_bin)


def extract(tmp_path, archive):
    import tarfile
    staging = tmp_path / f"staging-{archive.name}"
    with tarfile.open(archive) as tar:
        tar.extractall(staging, filter="data")
    top = staging / archive.name[:-len(".tar.gz")]
    return top, top / "app" / "scripts" / "deploy" / "install_release.sh"


BIN_416 = "exported/yolo11n/yolo11n_416_ncnn_model/model.ncnn.bin"


@needs_bash
def test_install_release_check_install_upgrade_and_rollback(tmp_path, pi_home):
    _, script1 = extract(tmp_path, build_archive(tmp_path, git_repo(tmp_path, version=b"v1"))[0])
    base = pi_home.home / "basira"

    done = pi_home.run(script1, "--check")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "first installation" in done.stdout and not base.exists()       # preflight changes nothing

    done = pi_home.run(script1, "--install")
    assert done.returncode == 0, done.stdout + done.stderr
    first = (base / "app" / "RELEASE").read_text()
    assert (base / "release-tool.sh").is_file() and (base / "install-history.log").is_file()
    v1_bytes = (base / "models" / BIN_416).read_bytes()

    (base / "data" / "keep.txt").write_text("user data", encoding="utf-8")
    (base / ".env").write_text("BASIRA_API_TOKEN=abc\n", encoding="utf-8")
    _, script2 = extract(tmp_path, build_archive(tmp_path, git_repo(tmp_path, version=b"v2"))[0])
    done = pi_home.run(script2, "--install")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (base / "app" / "RELEASE").read_text() != first
    assert (base / "models" / BIN_416).read_bytes() != v1_bytes
    backups = [d for d in (base / "backups").iterdir() if d.is_dir()]
    assert len(backups) == 1
    assert (backups[0] / "app" / "RELEASE").read_text() == first           # old app moved, not deleted
    assert (backups[0] / "models" / BIN_416).read_bytes() == v1_bytes        # replaced model kept
    assert (backups[0] / "env.backup").read_text() == "BASIRA_API_TOKEN=abc\n"
    assert (base / "data" / "keep.txt").read_text() == "user data"          # data untouched

    done = pi_home.run(base / "release-tool.sh", "--rollback")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (base / "app" / "RELEASE").read_text() == first
    assert (base / "models" / BIN_416).read_bytes() == v1_bytes
    assert "models match the restored manifest" in done.stdout
    assert (base / "data" / "keep.txt").read_text() == "user data"


@needs_bash
def test_install_release_refuses_while_the_service_runs(tmp_path, pi_home):
    _, script = extract(tmp_path, build_archive(tmp_path, git_repo(tmp_path))[0])
    (pi_home.home / "service-active").write_text("", encoding="utf-8")
    done = pi_home.run(script, "--install")
    assert done.returncode != 0 and "stop it first" in done.stdout
    assert not (pi_home.home / "basira").exists()


@needs_bash
def test_install_release_refuses_a_tampered_release(tmp_path, pi_home):
    rel, script = extract(tmp_path, build_archive(tmp_path, git_repo(tmp_path))[0])
    (rel / "models" / "piper" / "en_US-lessac-medium.onnx").write_bytes(b"tampered" * 200)
    done = pi_home.run(script, "--install")
    assert done.returncode != 0 and "do not match" in done.stdout
    assert not (pi_home.home / "basira").exists()


# ── Debian python3-torch kept next to the venv's pinned pair (Raspberry Pi of 2026-11-07) ──

def shadowed(monkeypatch, tmp_path, copies):
    venv = tmp_path / "venv"
    monkeypatch.setattr(check_torch, "in_virtualenv", lambda: True)
    monkeypatch.setattr(sys, "prefix", str(venv))
    table = {name: [(v, str(venv / loc) if loc.startswith("site") else loc) for v, loc in rows]
             for name, rows in copies.items()}
    monkeypatch.setattr(check_torch, "installed_copies", lambda name, paths=None: table[name])
    return check_torch.check()


def test_debian_pair_shadowed_by_the_venv_pair_is_only_a_warning(monkeypatch, tmp_path):
    report = shadowed(monkeypatch, tmp_path, {
        "torch": [("2.12.1+cpu", "site-packages"), ("2.6.0+debian", "/usr/lib/python3/dist-packages")],
        "torchvision": [("0.27.1+cpu", "site-packages"), ("0.21.0", "/usr/lib/python3/dist-packages")]})
    assert not any("installed 2 times" in p for p in report["problems"])
    assert sum("shadows the system copy" in w for w in report["warnings"]) == 2
    # The import itself is still checked: here torch really comes from this PC's .venv, which is
    # outside the fake prefix, so the leak check must still fire.
    assert any("outside the virtual environment" in p for p in report["problems"])


def test_half_installed_venv_pair_is_still_a_problem(monkeypatch, tmp_path):
    """Venv torch, but torchvision only from Debian: the nms-error mix."""
    report = shadowed(monkeypatch, tmp_path, {
        "torch": [("2.12.1+cpu", "site-packages"), ("2.6.0+debian", "/usr/lib/python3/dist-packages")],
        "torchvision": [("0.21.0", "/usr/lib/python3/dist-packages")]})
    assert report["problems"]


def test_two_venv_copies_are_still_a_problem(monkeypatch, tmp_path):
    report = shadowed(monkeypatch, tmp_path, {
        "torch": [("2.12.1+cpu", "site-packages"), ("2.11.0+cpu", "site-packages/old")],
        "torchvision": [("0.27.1+cpu", "site-packages")]})
    assert any("installed 2 times" in p for p in report["problems"])


@needs_bash
def test_setup_keeps_system_torch_and_installs_only_missing_packages(pi_sandbox):
    executable(pi_sandbox.fake_bin / "dpkg-query", "#!/usr/bin/env bash\ncase \"$*\" in\n"
               "  *python3-torch*) echo 'python3-torch install ok installed'; "
               "echo 'python3-torchvision install ok installed' ;;\n"
               "  *espeak-ng*) exit 1 ;;\n"
               "  *Status-Abbrev*) printf 'ii ' ;;\nesac\n")
    executable(pi_sandbox.fake_bin / "sudo", f'#!/usr/bin/env bash\necho "sudo $*" >> "{posix(pi_sandbox.log)}"\n')
    fake_apt_simulation(pi_sandbox, CLEAN_SIMULATION)
    done = pi_sandbox.run("--edition", "core", "--keep-system-torch")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Done (basira-core)" in done.stdout
    assert "Keeping python3-torch python3-torchvision" in done.stdout, done.stdout + done.stderr
    calls = pi_sandbox.log.read_text().splitlines()
    install = [c for c in calls if "apt-get install" in c]
    assert install and "--no-upgrade" in install[0] and "--no-remove" in install[0]
    assert install[0].split()[-1] == "espeak-ng" and "picamera2" not in install[0]
    assert not any("remove" in c.replace("--no-remove", "") or "purge" in c for c in calls)
    # The real install happens only after a simulation of exactly the same request.
    simulation = [c for c in calls if c.startswith("apt-get -s install")]
    assert simulation and calls.index(simulation[0]) < calls.index(install[0])
    assert simulation[0].split()[-1] == "espeak-ng"


CLEAN_SIMULATION = ("NOTE: This is only a simulation!\n"
                    "Inst espeak-ng (1.52.0+dfsg-5 Debian:13.7/stable [arm64])\n"
                    "Conf espeak-ng (1.52.0+dfsg-5 Debian:13.7/stable [arm64])\n")


def fake_apt_simulation(sandbox, output):
    """apt-get that answers -s with `output` and records every call (real installs go via sudo)."""
    sim = sandbox.fake_bin.parent / "apt-simulation.txt"
    sim.write_text(output, encoding="utf-8")
    executable(sandbox.fake_bin / "apt-get",
               f'#!/usr/bin/env bash\necho "apt-get $*" >> "{posix(sandbox.log)}"\n'
               f'case " $* " in *" -s "*) cat "{posix(sim)}"; exit 0 ;; esac\nexit 1\n')


def missing_espeak(sandbox):
    executable(sandbox.fake_bin / "dpkg-query", "#!/usr/bin/env bash\ncase \"$*\" in\n"
               "  *espeak-ng*) exit 1 ;;\n  *Status-Abbrev*) printf 'ii ' ;;\nesac\n")
    executable(sandbox.fake_bin / "sudo", f'#!/usr/bin/env bash\necho "sudo $*" >> "{posix(sandbox.log)}"\n')


@pytest.mark.parametrize("line, kind", [
    ("Remv python3-picamera2 [0.3.38]", "remove"),
    ("Purg libcamera0.5 [0.5.0]", "remove"),
    ("Inst libcamera0.5 [0.5.0] (0.5.1 Raspberry Pi:stable [arm64])", "upgrade"),
])
@needs_bash
def test_setup_stops_when_apt_would_remove_or_upgrade(pi_sandbox, line, kind):
    """BUG-006 regression: `apt-get install -y --no-upgrade` still upgrades dependencies and
    removes conflicting packages. The simulation must be clean before anything is installed."""
    missing_espeak(pi_sandbox)
    fake_apt_simulation(pi_sandbox, CLEAN_SIMULATION + line + "\n")
    done = pi_sandbox.run("--edition", "core")
    assert done.returncode != 0
    assert line.split()[1] in done.stderr and kind in done.stderr
    calls = pi_sandbox.log.read_text().splitlines()
    assert not any("apt-get install" in c for c in calls), calls     # nothing was installed


PI_CLEAN_PLAN = """NOTE: This is only a simulation!
      apt-get needs root privileges for real execution.
      Keep also in mind that locking is deactivated,
      so don't depend on the relevance to the real current situation!
Reading package lists...
Building dependency tree...
Reading state information...
The following packages were automatically installed and are no longer required:
  libfuse2t64 libqt5x11extras5
Use 'apt autoremove' to remove them.
The following additional packages will be installed:
  espeak-ng-data libespeak-ng1 libpcaudio0 libsonic0
The following NEW packages will be installed:
  espeak-ng espeak-ng-data libespeak-ng1 libpcaudio0 libsonic0 sqlite3
0 upgraded, 6 newly installed, 0 to remove and 16 not upgraded.
Inst libpcaudio0 (1.3-1 Debian:13.7/stable [arm64])
Inst libsonic0 (0.2.0-13+b1 Debian:13.7/stable [arm64]) []
Inst espeak-ng-data (1.52.0+dfsg-5 Debian:13.7/stable [arm64])
Inst libespeak-ng1 (1.52.0+dfsg-5 Debian:13.7/stable [arm64])
Inst espeak-ng (1.52.0+dfsg-5 Debian:13.7/stable [arm64])
Inst sqlite3 (3.46.1-7+deb13u2 Debian:13.7/stable [arm64])
Conf libpcaudio0 (1.3-1 Debian:13.7/stable [arm64])
Conf espeak-ng (1.52.0+dfsg-5 Debian:13.7/stable [arm64])
Conf sqlite3 (3.46.1-7+deb13u2 Debian:13.7/stable [arm64])
"""

DEPENDENCY_UPGRADE_PLAN = """NOTE: This is only a simulation!
The following additional packages will be installed:
  libcamera0.5 python3-libcamera
The following NEW packages will be installed:
  python3-picamera2
The following packages will be upgraded:
  libcamera0.5 python3-libcamera
2 upgraded, 1 newly installed, 0 to remove and 14 not upgraded.
Inst libcamera0.5 [0.5.0+rpt20250429-1] (0.5.1+rpt20250722-1 Raspberry Pi Foundation:stable [arm64]) []
Inst python3-libcamera [0.5.0+rpt20250429-1] (0.5.1+rpt20250722-1 Raspberry Pi Foundation:stable [arm64])
Inst python3-picamera2 (0.3.30-1 Raspberry Pi Foundation:stable [all])
Conf libcamera0.5 (0.5.1+rpt20250722-1 Raspberry Pi Foundation:stable [arm64])
"""

ARCH_QUALIFIED_UPGRADE_PLAN = """Inst libc6:arm64 [2.41-12] (2.41-12+deb13u1 Debian:13.7/stable [arm64]) [libc-bin:arm64 ]
Inst libc-bin [2.41-12] (2.41-12+deb13u1 Debian:13.7/stable [arm64])
Inst sqlite3 (3.46.1-7+deb13u2 Debian:13.7/stable [arm64])
"""

CONFLICT_REMOVAL_PLAN = """The following packages will be REMOVED:
  pulseaudio
The following NEW packages will be installed:
  pipewire-pulse
0 upgraded, 1 newly installed, 1 to remove and 0 not upgraded.
Remv pulseaudio [16.1+dfsg1-2+rpt1]
Inst pipewire-pulse (1.4.2-1+rpt4 Raspberry Pi Foundation:stable [arm64])
Conf pipewire-pulse (1.4.2-1+rpt4 Raspberry Pi Foundation:stable [arm64])
"""

DOWNGRADE_PLAN = """The following packages will be DOWNGRADED:
  libsdl2-2.0-0
Inst libsdl2-2.0-0 [2.32.4+dfsg-1] (2.30.0+dfsg-1 Raspberry Pi Foundation:stable [arm64])
Inst libsdl2-mixer-2.0-0 (2.8.0+dfsg-1 Debian:13.7/stable [arm64])
"""


@pytest.mark.parametrize("plan, allowed, culprit", [
    (PI_CLEAN_PLAN, True, None),
    (DEPENDENCY_UPGRADE_PLAN, False, "libcamera0.5"),
    (ARCH_QUALIFIED_UPGRADE_PLAN, False, "libc6:arm64"),
    (CONFLICT_REMOVAL_PLAN, False, "pulseaudio"),
    (DOWNGRADE_PLAN, False, "libsdl2-2.0-0"),
], ids=["real-pi-clean", "dependency-upgrade", "arch-qualified", "conflict-removal", "downgrade"])
@needs_bash
def test_apt_gate_on_representative_debian_plans(pi_sandbox, plan, allowed, culprit):
    """Phase 1 review: the gate must pass the plan actually captured on the Pi (2026-11-07,
    pi_preinstall.txt) and stop on every way apt changes an installed package."""
    missing_espeak(pi_sandbox)
    fake_apt_simulation(pi_sandbox, plan)
    done = pi_sandbox.run("--edition", "core")
    installed = [c for c in pi_sandbox.log.read_text().splitlines() if "apt-get install" in c]
    if allowed:
        assert done.returncode == 0, done.stdout + done.stderr
        assert installed and "--no-remove" in installed[0], done.stdout + done.stderr
        assert "The plan only adds packages" in done.stdout
    else:
        assert done.returncode != 0 and not installed
        assert culprit in done.stderr, done.stderr


@needs_bash
def test_apt_simulation_runs_with_untranslated_output(pi_sandbox):
    """The gate reads apt's Inst/Remv tokens; a translated apt must not slip past it."""
    missing_espeak(pi_sandbox)
    seen = pi_sandbox.fake_bin.parent / "apt-locale.txt"
    sim = pi_sandbox.fake_bin.parent / "apt-simulation.txt"
    sim.write_text(CLEAN_SIMULATION, encoding="utf-8")
    executable(pi_sandbox.fake_bin / "apt-get",
               f'#!/usr/bin/env bash\necho "apt-get $*" >> "{posix(pi_sandbox.log)}"\n'
               f'echo "LC_ALL=${{LC_ALL:-}}" > "{posix(seen)}"\ncat "{posix(sim)}"\n')
    done = pi_sandbox.run("--edition", "core")
    assert done.returncode == 0, done.stdout + done.stderr
    assert seen.read_text().strip() == "LC_ALL=C"


# ── the sandbox itself: setup tests can never install, download or escalate for real ──

@needs_bash
def test_sandboxed_setup_records_every_install_step_without_running_one(pi_sandbox):
    """Regression (Pi, 2026-11-21): three setup tests created a real venv and downloaded torch
    with pip until the 60 s timeout. Each step must now reach a recording fake."""
    missing_espeak(pi_sandbox)
    fake_apt_simulation(pi_sandbox, CLEAN_SIMULATION)
    done = pi_sandbox.run("--edition", "core")
    assert done.returncode == 0, done.stdout + done.stderr
    calls = pi_sandbox.calls()
    venv = [c for c in calls if c.startswith("python3 -m venv")]
    assert venv and "--system-site-packages" in venv[0]
    venv_python = pi_sandbox.home / "basira" / "venv" / "bin" / "python"
    assert venv_python.read_text().startswith("#!/usr/bin/env bash")      # the stub, not an interpreter
    pip = [c for c in calls if c.startswith("venv-python -m pip install --no-deps")]
    assert pip and "requirements-pi-trixie-core.lock" in pip[0] and f"numpy=={SANDBOX_NUMPY}" in pip[0]
    assert "--only-binary=:all:" in pip[0]
    assert any("check_torch.py --expect-cpu" in c for c in calls)        # the gate still runs
    assert any(c.startswith("system-python -c") for c in calls)          # BASIRA_SYSTEM_PYTHON honoured
    assert not tripwires(pi_sandbox.log)
    privileged = [c for c in calls if c.startswith("sudo")]
    assert all(c.split()[1] in ("apt-get", "usermod") for c in privileged), privileged


@needs_bash
def test_sandbox_tripwires_fire_and_block_the_network(pi_sandbox, tmp_path):
    """The tripwires are only worth something if they really catch a call."""
    probe = tmp_path / "probe.sh"
    executable(probe, "pip install torch; echo pip=$?\nsystemctl restart basira; echo systemctl=$?\n"
                      "python3 -c 'print(1)'; echo python3=$?\n")
    env = {**os.environ, "HOME": posix(pi_sandbox.home)}
    command = f'export PATH="{posix(pi_sandbox.fake_bin)}:$PATH"; hash -r; bash "{posix(probe)}"'
    done = run_group([BASH, "-c", command], env=env, text=True, timeout=30)
    assert "pip=97" in done.stdout and "systemctl=97" in done.stdout and "python3=97" in done.stdout
    assert len(tripwires(pi_sandbox.log)) == 3
    pi_sandbox.log.unlink()                       # tripped on purpose
    assert NO_NETWORK["PIP_NO_INDEX"] == "1" and "127.0.0.1:9" in NO_NETWORK["HTTPS_PROXY"]


def test_setup_uses_the_real_system_python_unless_a_test_overrides_it(root):
    text = (root / "scripts/deploy/setup_pi.sh").read_text(encoding="utf-8")
    assert 'SYSTEM_PYTHON=${BASIRA_SYSTEM_PYTHON:-/usr/bin/python3}' in text
    assert "/usr/bin/python3 -c" not in text      # no second, un-overridable call


@needs_bash
def test_a_timeout_kills_the_whole_process_group(tmp_path):
    """Regression: subprocess.run's timeout killed only bash; its pip kept running on the Pi."""
    marker = tmp_path / "survivor"
    script = f'( sleep 3; echo leaked > "{posix(marker)}" ) & sleep 30'
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_group([BASH, "-c", script], timeout=1)
    assert time.monotonic() - started < 15        # did not wait for `sleep 30`
    time.sleep(3.5)
    assert not marker.exists(), "a grandchild survived the timeout"


@needs_bash
def test_setup_stops_when_the_apt_simulation_fails(pi_sandbox):
    missing_espeak(pi_sandbox)
    executable(pi_sandbox.fake_bin / "apt-get",
               f'#!/usr/bin/env bash\necho "apt-get $*" >> "{posix(pi_sandbox.log)}"\n'
               'echo "E: Unable to locate package espeak-ng" >&2\nexit 100\n')
    done = pi_sandbox.run("--edition", "core")
    assert done.returncode != 0 and "simulation" in done.stderr
    assert not any("apt-get install" in c for c in pi_sandbox.log.read_text().splitlines())


# ── verify_pi.sh and run_pi_validation.sh must fail when their checks fail ────

WPCTL_DUMMY = ("Audio\n ├─ Devices:\n │      48. Built-in Audio  [alsa]\n │  \n ├─ Sinks:\n"
               " │  *   56. Dummy Output                        [vol: 1.00]\n │  \n ├─ Sources:\n")
WPCTL_SPEAKER = WPCTL_DUMMY.replace("56. Dummy Output", "57. USB Audio Analog Stereo")
CAMERA_LISTED = ("Available cameras\n-----------------\n"
                 "0 : imx708 [4608x2592 10-bit RGGB] (/base/axi/pcie@1000120000/rp1/i2c@80000/imx708@1a)\n")
CAMERA_NONE = ("[0:00:01.123456789] [1234]  INFO Camera camera_manager.cpp:330 libcamera v0.5.2\n"
               "No cameras available!\n")


@pytest.fixture
def pi_tools(tmp_path):
    """A fake Pi home whose venv python and system tools are scripted per test.

    The home deliberately sits under a directory named "pytest-…": paths containing "pytest" are
    normal here (conftest's basetemp is .runtime/pytest-tmp) and must not fool the fake python."""
    home = tmp_path / "pytest-in-every-path" / "home"
    (home / "basira" / "app").mkdir(parents=True)
    (home / "basira" / "venv" / "bin").mkdir(parents=True)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls = tmp_path / "venv-python-calls.log"
    executable(home / "basira" / "venv" / "bin" / "python", FAKE_VENV_PYTHON.format(calls=posix(calls)))
    executable(fake_bin / "systemctl", "#!/usr/bin/env bash\nexit 1\n")

    def run(script, *args, **env):
        environment = {**os.environ, "HOME": posix(home), **env}
        command = f'export PATH="{posix(fake_bin)}:$PATH"; hash -r; bash "{posix(script)}" {" ".join(args)}'
        return run_group([BASH, "-c", command], env=environment, text=True,
                         encoding="utf-8", errors="replace", timeout=120,
                         stdin=subprocess.DEVNULL)      # no terminal, as under ssh -T or CI

    def tool(name, output):
        text_file = tmp_path / f"{name}.out"
        text_file.write_text(output, encoding="utf-8")
        executable(fake_bin / name, f'#!/usr/bin/env bash\ncat "{posix(text_file)}"\n')

    tool("rpicam-hello", CAMERA_LISTED)        # never open the Pi's real camera from a test

    def python_calls():
        return calls.read_text().splitlines() if calls.exists() else []
    return types.SimpleNamespace(run=run, tool=tool, home=home, python_calls=python_calls)


# The venv python of pi_tools. It dispatches on what is run (`-m MODULE` or the script path),
# never on the whole command line: `case "$*" in *pytest*` matched the --out path under
# .runtime/pytest-tmp, so step 1 of run_pi_validation.sh "failed" like the test suite.
FAKE_VENV_PYTHON = """#!/usr/bin/env bash
echo "$*" >> "{calls}"
if [ "$1" = "-m" ]; then target=$2; else target=$1; fi
case "$target" in
  basira.speech.voice) exit "${{FAKE_VOICE_EXIT:-0}}" ;;
  pytest) echo "1 failed, 9 passed"; exit "${{FAKE_PYTEST_EXIT:-0}}" ;;
esac
exit 0
"""


def check_line(output, name):
    return next((l for l in output.splitlines()
                 if l[:4] in ("PASS", "FAIL", "SKIP") and l[6:].startswith(name)), "")


@pytest.mark.parametrize("listing, expected", [(CAMERA_LISTED, "PASS"), (CAMERA_NONE, "FAIL")])
@needs_bash
def test_verify_camera_check_needs_a_listed_camera(root, pi_tools, listing, expected):
    """BUG-008 regression: any ':' (libcamera log lines have plenty) used to pass."""
    pi_tools.tool("rpicam-hello", listing)
    done = pi_tools.run(root / "scripts/deploy/verify_pi.sh", "--no-audio")
    assert check_line(done.stdout, "CSI camera detected by libcamera").startswith(expected), done.stdout


@pytest.mark.parametrize("sinks, expected", [(WPCTL_SPEAKER, "PASS"), (WPCTL_DUMMY, "FAIL")])
@needs_bash
def test_verify_fails_on_a_dummy_audio_sink(root, pi_tools, sinks, expected):
    """BUG-005 regression: the Pi's only sink is PipeWire's "Dummy Output"; playing into it
    succeeds silently, so the speaker check passed with no speaker attached."""
    pi_tools.tool("wpctl", sinks)
    done = pi_tools.run(root / "scripts/deploy/verify_pi.sh")
    assert check_line(done.stdout, "Audio output is a real device").startswith(expected), done.stdout


@needs_bash
def test_verify_fails_when_playback_fails(root, pi_tools):
    pi_tools.tool("wpctl", WPCTL_SPEAKER)
    done = pi_tools.run(root / "scripts/deploy/verify_pi.sh", FAKE_VOICE_EXIT="1")
    assert check_line(done.stdout, "Speaker plays a sentence").startswith("FAIL"), done.stdout
    assert done.returncode != 0


@needs_bash
def test_verify_does_not_claim_a_listener_heard_it(root, pi_tools):
    pi_tools.tool("wpctl", WPCTL_SPEAKER)
    done = pi_tools.run(root / "scripts/deploy/verify_pi.sh")   # no terminal: nobody to ask
    assert check_line(done.stdout, "Sentence heard by a person").startswith("SKIP"), done.stdout


def test_verify_speech_and_sos_checks_can_fail(root):
    """BUG-025 regression: espeak answers 'available' for any language, and the SOS check
    only printed the mode."""
    text = (root / "scripts/deploy/verify_pi.sh").read_text(encoding="utf-8")
    arabic = text[text.index('"Offline speech (Arabic'):]
    assert "PiperEngine().available('ar')" in arabic[:300]
    sos = text[text.index('"SOS is in the intended mode'):]
    assert "assert" in sos[:500] and "EXPECT_SOS" in sos[:500]


@pytest.mark.parametrize("pytest_exit, expected_rc", [("1", 1), ("0", 0)])
@needs_bash
def test_validation_run_reports_test_failures(root, pi_tools, pytest_exit, expected_rc):
    """BUG-007 regression: `pytest ... | tee ... || true` made the run end 'Done' with exit 0."""
    done = pi_tools.run(root / "scripts/deploy/run_pi_validation.sh", FAKE_PYTEST_EXIT=pytest_exit,
                        SOAK_MINUTES="0")
    assert done.returncode == expected_rc, done.stdout + done.stderr
    # Every step ran: the exit status comes from the test suite, not from an early abort.
    for step in ("== 1. Environment", "== 2. Test suite", "== 3. Inference speed",
                 "== 5. Real CSI camera", "== Summary"):
        assert step in done.stdout, step + "\n" + done.stdout + done.stderr
    summary = done.stdout[done.stdout.index("== Summary"):]
    assert ("FAIL  test suite" in summary) == (expected_rc == 1)
    assert ("PASS  test suite" in summary) == (expected_rc == 0)
    calls = pi_tools.python_calls()
    assert calls[0].startswith("scripts/deploy/inspect_raspberry_pi.py --out") and "pytest" in calls[0]
    assert sum(c.startswith("-m pytest tests") for c in calls) == 1


@needs_bash
@pytest.mark.parametrize("command, exit_code", [
    ("-m pytest tests -q", 1),
    ("scripts/deploy/inspect_raspberry_pi.py --out /home/x/.runtime/pytest-tmp/env.json", 0),
    ("-m basira.speech.voice --say hi", 0),
    ("-c 'import pytest'", 0),
])
def test_fake_venv_python_dispatches_on_the_module_not_the_path(pi_tools, command, exit_code):
    """Regression for the validation-summary failure: only `-m pytest` is the test suite."""
    python = posix(pi_tools.home / "basira" / "venv" / "bin" / "python")
    done = run_group([BASH, "-c", f'"{python}" {command}'], text=True, timeout=30,
                     env={**os.environ, "FAKE_PYTEST_EXIT": "1"})
    assert done.returncode == exit_code, command


def test_setup_without_the_flag_names_both_choices(root):
    text = (root / "scripts/deploy/setup_pi.sh").read_text(encoding="utf-8")
    assert "--keep-system-torch" in text and "This script removes nothing" in text
    assert "apt-get remove" not in text and "apt remove" not in text
    assert "--break-system-packages" not in text


def test_preinstall_checks_are_read_only(root):
    path = root / "scripts/deploy/pi_preinstall_checks.sh"
    assert subprocess.run([BASH, "-n", str(path)], capture_output=True).returncode == 0
    text = path.read_text(encoding="utf-8")
    assert b"\r\n" not in path.read_bytes()
    lines = [line.split("#", 1)[0] for line in text.splitlines()]
    code = "\n".join(line for line in lines if not line.lstrip().startswith("echo "))
    for forbidden in ("sudo", "pip install", "rm ", "mv ", "cp ", "mkdir", "tee ", "chmod", "chown",
                      " > ", ">>", "systemctl start", "systemctl stop", "systemctl enable", "set-timezone",
                      "--break-system-packages", "apt install", "apt remove"):
        assert forbidden not in code, forbidden
    for line in code.splitlines():
        if "apt-get " in line:
            assert "apt-get -s " in line, line          # simulations only
    assert "PYTHONDONTWRITEBYTECODE=1" in text


# ── Roadmap 2.3: the phone reaches the Pi; pairing without showing the token ────

def test_pi_editions_serve_the_phone_on_the_lan(root):
    for edition in ("basira-core", "basira-full"):
        assert edition_config(root, edition)["API_HOST"] == "lan"


@needs_bash
def test_pair_phone_wrapper_loads_the_pi_env_file(root):
    path = root / "scripts/deploy/pair_phone.sh"
    assert subprocess.run([BASH, "-n", str(path)], capture_output=True).returncode == 0
    assert b"\r\n" not in path.read_bytes()
    text = path.read_text(encoding="utf-8")
    assert 'BASIRA_ENV_FILE="$BASE/.env"' in text and "basira.tools.pair" in text
    assert "API_TOKEN" not in text                 # the wrapper never reads or prints the token


def test_verify_checks_the_api_on_the_wifi_address(root):
    text = (root / "scripts/deploy/verify_pi.sh").read_text(encoding="utf-8")
    assert "hostname -I" in text and "API answers on the Wi-Fi address" in text


# ── Roadmap 2.7: health gate and automatic rollback ──────────────────────────

# A scripted systemd + API: the service starts when asked, and /health answers unless the
# installed app says BROKEN. NRestarts comes from a file a test can change.
FAKE_SYSTEMCTL = r"""#!/usr/bin/env bash
args=" $* "
case "$args" in
  *" cat "*) [ -f "$HOME/service-installed" ] ;;
  *" show "*) cat "$HOME/service-restarts" 2>/dev/null || echo 0 ;;
  *" start "*) touch "$HOME/service-active"; echo start >> "$HOME/systemctl.log" ;;
  *" stop "*) rm -f "$HOME/service-active"; echo stop >> "$HOME/systemctl.log" ;;
  *" status "*) echo "fake status" ;;
  *" is-active "*) [ -f "$HOME/service-active" ] ;;
  *) exit 0 ;;
esac
"""
FAKE_CURL = r"""#!/usr/bin/env bash
[ -f "$HOME/service-active" ] || exit 7
grep -q BROKEN "$HOME/basira/app/src/basira/app.py" 2>/dev/null && exit 22
[ -f "$HOME/api-down" ] && exit 7
echo '{"ok": true}'
"""
FAST_GATE = {"BASIRA_HEALTH_TIMEOUT": "4", "BASIRA_HEALTH_STABLE": "1"}


def scripted_service(bin_dir, home):
    executable(bin_dir / "systemctl", FAKE_SYSTEMCTL)
    executable(bin_dir / "curl", FAKE_CURL)
    executable(bin_dir / "sudo", '#!/usr/bin/env bash\nexec "$@"\n')
    (home / "service-installed").write_text("", encoding="utf-8")


def run_gate(root, bin_dir, home):
    command = (f'export PATH="{posix(bin_dir)}:$PATH"; hash -r; '
               f'bash "{posix(root / "scripts/deploy/health_gate.sh")}"')
    return run_group([BASH, "-c", command], env={**os.environ, "HOME": posix(home), **FAST_GATE},
                     text=True, encoding="utf-8", errors="replace", timeout=60)


@pytest.fixture
def gate_home(tmp_path):
    home, bin_dir = tmp_path / "h", tmp_path / "gatebin"
    home.mkdir()
    bin_dir.mkdir()
    scripted_service(bin_dir, home)
    return home, bin_dir


@needs_bash
def test_health_gate_passes_a_stable_service(root, gate_home):
    home, bin_dir = gate_home
    (home / "service-active").write_text("", encoding="utf-8")
    done = run_gate(root, bin_dir, home)
    assert done.returncode == 0 and "HEALTHY" in done.stdout, done.stdout


@pytest.mark.parametrize("state", ["inactive", "api-down"])
@needs_bash
def test_health_gate_fails_when_the_service_is_down_or_silent(root, gate_home, state):
    home, bin_dir = gate_home
    if state == "api-down":
        (home / "service-active").write_text("", encoding="utf-8")
        (home / "api-down").write_text("", encoding="utf-8")
    done = run_gate(root, bin_dir, home)
    assert done.returncode == 1 and "UNHEALTHY" in done.stdout, done.stdout


@needs_bash
def test_health_gate_fails_on_a_restart_during_the_check(root, gate_home):
    """A crash loop can look 'active' at every sample; NRestarts gives it away."""
    home, bin_dir = gate_home
    (home / "service-active").write_text("", encoding="utf-8")
    counter = home / "service-restarts"
    counter.write_text("0", encoding="utf-8")
    executable(bin_dir / "curl", f'#!/usr/bin/env bash\necho 1 > "{posix(counter)}"\necho ok\n')
    done = run_gate(root, bin_dir, home)
    assert done.returncode == 1 and "restarted" in done.stdout, done.stdout


@needs_bash
def test_install_release_start_keeps_a_healthy_release(tmp_path, pi_home):
    _, script = extract(tmp_path, build_archive(tmp_path, git_repo(tmp_path))[0])
    assert pi_home.run(script, "--install").returncode == 0
    scripted_service(pi_home.bin, pi_home.home)
    base = pi_home.home / "basira"
    assert (base / "health-gate.sh").is_file()                 # survives a later rollback
    done = pi_home.run(base / "release-tool.sh", "--start", **FAST_GATE)
    assert done.returncode == 0 and "healthy" in done.stdout, done.stdout + done.stderr
    assert (pi_home.home / "service-active").exists()


@needs_bash
def test_install_release_start_rolls_back_an_unhealthy_release(tmp_path, pi_home):
    _, good = extract(tmp_path, build_archive(tmp_path, git_repo(tmp_path, version=b"v1"))[0])
    _, bad = extract(tmp_path, build_archive(
        tmp_path, git_repo(tmp_path, version=b"v2", app_text="raise SystemExit  # BROKEN\n"))[0])
    assert pi_home.run(good, "--install").returncode == 0
    base = pi_home.home / "basira"
    good_release = (base / "app" / "RELEASE").read_text()
    assert pi_home.run(bad, "--install").returncode == 0
    scripted_service(pi_home.bin, pi_home.home)
    done = pi_home.run(base / "release-tool.sh", "--start", **FAST_GATE)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "ROLLED BACK" in done.stdout
    assert (base / "app" / "RELEASE").read_text() == good_release
    assert (pi_home.home / "service-active").exists()            # the good release runs again
    failed = [d for d in (base / "backups").iterdir() if d.name.endswith("-before-rollback")]
    assert failed and "BROKEN" in (failed[0] / "app/src/basira/app.py").read_text()
    log = (base / "install-history.log").read_text()
    assert "start UNHEALTHY" in log and "rollback" in log


@needs_bash
def test_install_release_start_leaves_a_broken_first_install_stopped(tmp_path, pi_home):
    _, bad = extract(tmp_path, build_archive(
        tmp_path, git_repo(tmp_path, app_text="raise SystemExit  # BROKEN\n"))[0])
    assert pi_home.run(bad, "--install").returncode == 0
    scripted_service(pi_home.bin, pi_home.home)
    done = pi_home.run(pi_home.home / "basira" / "release-tool.sh", "--start", **FAST_GATE)
    assert done.returncode == 1 and "no earlier release" in done.stdout, done.stdout
    assert not (pi_home.home / "service-active").exists()


@needs_bash
def test_install_release_start_needs_the_service_installed(tmp_path, pi_home):
    _, script = extract(tmp_path, build_archive(tmp_path, git_repo(tmp_path))[0])
    assert pi_home.run(script, "--install").returncode == 0
    done = pi_home.run(pi_home.home / "basira" / "release-tool.sh", "--start", **FAST_GATE)
    assert done.returncode != 0 and "setup_pi.sh --service" in done.stderr


@needs_bash
def test_deploy_rolls_back_a_release_that_fails_the_health_check(world, monkeypatch):
    """Roadmap 2.7 / BUG-015: deploy_pi.sh restarted the service on the new release and
    reported success whether or not it came up."""
    project, home, _, _, remote_bin = world
    assert deploy(world).returncode == 0                       # v1, service not running yet
    scripted_service(remote_bin, home)
    (home / "service-active").write_text("", encoding="utf-8")
    for key, value in FAST_GATE.items():
        monkeypatch.setenv(key, value)
    (project / "src/basira/app.py").write_text("raise SystemExit  # BROKEN\n", encoding="utf-8")
    done = deploy(world)
    assert done.returncode == 3, done.stdout + done.stderr
    assert "rolled back" in done.stdout
    assert (home / "basira/app/src/basira/app.py").read_text() == "print('v1')\n"
    assert "BROKEN" in (home / "basira/app.failed/src/basira/app.py").read_text()
    assert (home / "service-active").exists()                  # v1 is running again


@needs_bash
def test_deploy_keeps_a_healthy_release(world, monkeypatch):
    project, home, _, _, remote_bin = world
    assert deploy(world).returncode == 0
    scripted_service(remote_bin, home)
    (home / "service-active").write_text("", encoding="utf-8")
    for key, value in FAST_GATE.items():
        monkeypatch.setenv(key, value)
    (project / "src/basira/app.py").write_text("print('v2')\n", encoding="utf-8")
    done = deploy(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "HEALTHY" in done.stdout
    assert (home / "basira/app/src/basira/app.py").read_text() == "print('v2')\n"
    assert (home / "basira/health-gate.sh").is_file()


@needs_bash
def test_deploy_leaves_a_stopped_service_stopped(world):
    _, home, *_ = world
    done = deploy(world)
    assert done.returncode == 0 and "left stopped" in done.stdout, done.stdout
    assert not (home / "service-active").exists()
