"""Where the pre-upgrade detector comes from (scripts/evaluation/legacy_pipeline.py).

The historical comparison must run on the authentic c44a260 detector whether the code is a git
checkout (development PC) or a release archive without .git (the Raspberry Pi), skip explicitly
when no authentic copy exists, and fail loudly on a damaged copy. None of this touches the
network; temporary git repositories are built locally.
"""

import shutil
import subprocess
import sys

import pytest

from test_detection_sequences import (BrightMeansCar, FakeModels, _legacy_pipeline, _sequence_tool,
                                      check_replay, legacy_detector_or_skip, make_bright_car_video)

lp = _legacy_pipeline()
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git executable not installed")

TINY = b"from .alerts import TemporalConfirmer  # noqa\nMARK = 'tiny legacy'\n"


@pytest.fixture(autouse=True)
def fresh_module():
    """Each test loads the legacy module from scratch and leaves the cache as it found it."""
    saved = sys.modules.pop(lp._NAME, None)
    yield
    sys.modules.pop(lp._NAME, None)
    if saved is not None:
        sys.modules[lp._NAME] = saved


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """A directory git must not search above (pytest's temp dir can sit inside the checkout)."""
    root = tmp_path / "release"
    root.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    return root


def no_git(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("git")
    monkeypatch.setattr(lp.subprocess, "run", missing)


def make_repo(root, content):
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false"]
    target = root / lp.LEGACY_PATH
    target.parent.mkdir(parents=True)
    target.write_bytes(content)
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "legacy"]):
        subprocess.run(git + args, cwd=root, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()


# 1. Git repository with a valid historical commit.

@needs_git
def test_loads_from_git_history_when_the_commit_exists(isolated):
    rev = make_repo(isolated, TINY)
    module = lp.load_legacy_detector_module(rev=rev, root=isolated, fixture=isolated / "absent.txt",
                                            expected_blob=lp.git_blob_id(TINY))
    assert module.MARK == "tiny legacy"
    assert module.__legacy_origin__ == f"{rev}:{lp.LEGACY_PATH}"           # git, not a fixture


def test_real_checkout_uses_git_history_for_c44a260():
    """In the development checkout the real commit is read from git (the fixture is hidden)."""
    try:
        source, origin = lp.legacy_source(fixture=lp.FIXTURE.with_name("absent.txt"))
    except lp.LegacyDetectorUnavailable as e:
        pytest.skip(f"not a git checkout with {lp.LEGACY_REV} (a release install): {e}")
    assert origin == f"{lp.LEGACY_REV}:{lp.LEGACY_PATH}"
    assert lp.git_blob_id(source) == lp.LEGACY_BLOB


# 2. Release archive without .git (the Raspberry Pi install).

@needs_git
def test_release_without_git_dir_uses_the_verified_fixture(isolated):
    module = lp.load_legacy_detector_module(root=isolated)
    assert "fixture" in module.__legacy_origin__
    assert module.__file__.startswith(lp.LEGACY_REV)
    assert hasattr(module, "TemporalConfirmer") and not hasattr(module, "ObjectTracker")


@needs_git
def test_release_without_git_dir_or_fixture_is_unavailable(isolated):
    with pytest.raises(lp.LegacyDetectorUnavailable, match="not a git repository"):
        lp.legacy_source(root=isolated, fixture=isolated / "absent.txt")


# 3. Git installed, but the expected revision is not in this history.

@needs_git
def test_missing_revision_falls_back_to_the_fixture(isolated):
    make_repo(isolated, TINY)
    source, origin = lp.legacy_source(rev="c44a260", root=isolated)
    assert "fixture" in origin and lp.git_blob_id(source) == lp.LEGACY_BLOB


@needs_git
def test_missing_revision_without_fixture_is_unavailable(isolated):
    make_repo(isolated, TINY)
    with pytest.raises(lp.LegacyDetectorUnavailable, match="git could not read c44a260"):
        lp.legacy_source(rev="c44a260", root=isolated, fixture=isolated / "absent.txt")


# 4. Git executable not installed.

def test_no_git_executable_uses_the_fixture(monkeypatch):
    no_git(monkeypatch)
    source, origin = lp.legacy_source()
    assert "fixture" in origin and lp.git_blob_id(source) == lp.LEGACY_BLOB


def test_no_git_executable_and_no_fixture_is_unavailable(monkeypatch, tmp_path):
    no_git(monkeypatch)
    with pytest.raises(lp.LegacyDetectorUnavailable, match="git is not installed"):
        lp.legacy_source(fixture=tmp_path / "absent.txt")


# 5. Authentic legacy source available as a fixture.

def test_shipped_fixture_is_the_authentic_c44a260_blob():
    data = lp.FIXTURE.read_bytes()
    assert b"\r\n" not in data, "line endings were converted: see .gitattributes"
    assert lp.git_blob_id(data) == lp.LEGACY_BLOB


def test_fixture_is_inside_the_release_allow_list():
    """build_release.py ships scripts/evaluation, so the fixture reaches the Pi with the tests."""
    sys.path.insert(0, str(lp.ROOT / "scripts" / "deploy"))
    try:
        import build_release
    finally:
        sys.path.pop(0)
    relative = lp.FIXTURE.relative_to(lp.ROOT).as_posix()
    assert any(relative.startswith(entry + "/") for entry in build_release.APP_INCLUDE)
    assert lp.FIXTURE.suffix not in build_release.SKIP_SUFFIXES
    assert build_release.scan_for_secrets(lp.FIXTURE) == []


# 6. Invalid or corrupted legacy source: a hard failure, never a skip.

def test_altered_fixture_is_rejected(monkeypatch, tmp_path):
    no_git(monkeypatch)
    bad = tmp_path / "detector.py.txt"
    bad.write_bytes(lp.FIXTURE.read_bytes().replace(b"\n", b"\r\n"))            # e.g. a CRLF checkout
    with pytest.raises(lp.LegacyDetectorCorrupt, match="not the authentic"):
        lp.load_legacy_detector_module(fixture=bad)
    assert lp._NAME not in sys.modules


def test_source_that_does_not_compile_is_rejected_and_not_cached(monkeypatch, tmp_path):
    no_git(monkeypatch)
    broken = b"def detector(:\n"
    path = tmp_path / "detector.py.txt"
    path.write_bytes(broken)
    with pytest.raises(lp.LegacyDetectorCorrupt, match="failed to load"):
        lp.load_legacy_detector_module(fixture=path, expected_blob=lp.git_blob_id(broken))
    assert lp._NAME not in sys.modules


def test_corruption_is_not_turned_into_a_skip(monkeypatch, tmp_path):
    bad = tmp_path / "detector.py.txt"
    bad.write_bytes(b"x = 1\n")
    no_git(monkeypatch)
    monkeypatch.setattr(lp, "FIXTURE", bad)
    with pytest.raises(lp.LegacyDetectorCorrupt):
        legacy_detector_or_skip()


# 7. The current detector is verified on its own, with no legacy source at all.

def test_current_pipeline_needs_no_legacy_source(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError("the current pipeline must not look up history")
    monkeypatch.setattr(lp.subprocess, "run", forbidden)
    monkeypatch.setattr(lp, "legacy_source", forbidden)
    from basira.perception import detector
    assert lp.detector_module("new") is detector
    check_replay(_sequence_tool(), make_bright_car_video(tmp_path / "walk.avi"), BrightMeansCar(), "new")


# 8. A genuine regression still fails, in either pipeline.

class Blind(FakeModels):
    def predict(self, image, conf=0.25, classes=None, max_det=100, **_):
        self.detections = []
        return super().predict(image, conf, classes, max_det)


@pytest.mark.parametrize("pipeline", ["new", "legacy"])
def test_a_missed_car_still_fails_the_replay(tmp_path, pipeline):
    if pipeline == "legacy":
        legacy_detector_or_skip()
    video = make_bright_car_video(tmp_path / "walk.avi")
    with pytest.raises(AssertionError):
        check_replay(_sequence_tool(), video, Blind(), pipeline)


# 9. A missing historical dependency is an explicit skip with the reason, not a pass.

def test_unavailable_history_is_an_explicit_skip(monkeypatch, tmp_path):
    no_git(monkeypatch)
    monkeypatch.setattr(lp, "FIXTURE", tmp_path / "absent.txt")
    with pytest.raises(pytest.skip.Exception, match="historical comparison needs the c44a260 detector"):
        legacy_detector_or_skip()
