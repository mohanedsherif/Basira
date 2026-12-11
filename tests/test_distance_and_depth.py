"""Calibration gating, and the MiDaS pipeline on real model weights where available."""

import json

import cv2
import numpy as np
import pytest

from basira.config import Config
from basira.perception import depth_estimator as depth
from basira.perception import distance as dist


@pytest.fixture(autouse=True)
def isolated_calibration(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "CALIBRATION_FILE", str(tmp_path / "cal.json"))
    monkeypatch.setattr(Config, "DISTANCE_MODE", "auto")
    dist._cache["key"] = None
    yield
    dist._cache["key"] = None


GOOD = [(1.5, 0.80, 1.7), (2.5, 0.48, 1.7), (4.0, 0.30, 1.7)]
BAD = [(1.5, 0.80, 1.7), (2.5, 0.20, 1.7), (4.0, 0.60, 1.7)]


def test_consistent_measurements_validate():
    c = dist.fit_calibration(GOOD)
    assert c.validated and c.holdout_error < 0.05


def test_inconsistent_measurements_are_rejected():
    assert not dist.fit_calibration(BAD).validated


def test_two_distances_cannot_validate():
    assert not dist.fit_calibration(GOOD[:2]).validated


def test_one_measurement_is_refused():
    with pytest.raises(ValueError):
        dist.fit_calibration(GOOD[:1])


def test_no_calibration_file_means_no_distance():
    assert dist.load_calibration() is None


def test_round_trip():
    dist.save_calibration(dist.fit_calibration(GOOD, "imx708", (640, 480)))
    loaded = dist.load_calibration()
    assert loaded.camera == "imx708" and tuple(loaded.frame_size) == (640, 480)


def test_unvalidated_file_is_ignored():
    dist.save_calibration(dist.fit_calibration(BAD))
    assert dist.load_calibration() is None


def test_corrupt_file_is_ignored():
    with open(Config.CALIBRATION_FILE, "w") as fh:
        fh.write("{not json")
    assert dist.load_calibration() is None


def test_tampered_validated_flag_does_not_help():
    dist.save_calibration(dist.fit_calibration(BAD))
    data = json.load(open(Config.CALIBRATION_FILE))
    data["validated"] = True
    json.dump(data, open(Config.CALIBRATION_FILE, "w"))
    assert dist.load_calibration() is None


def test_mode_off_disables_even_a_good_calibration(monkeypatch):
    dist.save_calibration(dist.fit_calibration(GOOD))
    monkeypatch.setattr(Config, "DISTANCE_MODE", "off")
    assert dist.load_calibration() is None


def test_estimate_recovers_the_measured_distance():
    c = dist.fit_calibration(GOOD)
    assert dist.estimate_distance("person", 0.48, False, c) == 2.5


def test_estimate_is_independent_of_resolution():
    """Regression: a fixed pixel focal length gave 1 m to 6 m for the same 2 m scene."""
    c = dist.fit_calibration(GOOD)
    results = {dist.estimate_distance("person", box_px / height, False, c)
               for height, box_px in ((176, 106), (240, 144), (480, 288), (864, 518))}
    assert results == {2.0}


@pytest.mark.parametrize("label", ["dog", "chair", "dining table", "bottle", "door"])
def test_variable_height_objects_get_no_metres(label):
    assert dist.estimate_distance(label, 0.3, False, dist.fit_calibration(GOOD)) is None


def test_no_calibration_no_estimate():
    assert dist.estimate_distance("person", 0.5, False, None) is None


def test_estimate_is_clamped():
    c = dist.fit_calibration(GOOD)
    assert dist.estimate_distance("person", 0.001, False, c) == dist.MAX_DISTANCE_M
    assert dist.estimate_distance("person", 50.0, False, c) == dist.MIN_DISTANCE_M


def floor_map():
    """Flat floor seen from eye level: nearer towards the bottom of the image."""
    return np.tile(np.linspace(0.2, 1.0, 256, dtype=np.float32)[:, None], (1, 256))


def test_flat_floor_is_not_an_obstacle():
    assert depth.find_path_obstacle(floor_map(), 0.25) is None


def test_wall_across_the_path_is_found():
    wall = np.full((256, 256), 0.9, np.float32)
    assert depth.find_path_obstacle(wall, 0.25) is not None


def test_pole_is_found_in_the_right_column():
    scene = floor_map()
    scene[100:240, 190:204] = 2.5        # right third of the walking path
    found = depth.find_path_obstacle(scene, 0.25)
    assert found is not None and found[0] == 2


def test_no_map_no_obstacle():
    assert depth.find_path_obstacle(None, 0.25) is None


def test_box_depth_is_robust_to_background_at_the_edges():
    scene = np.full((100, 100), 0.2, np.float32)
    scene[30:70, 30:70] = 0.9
    assert depth.box_depth(scene, 0.2, 0.2, 0.8, 0.8) == pytest.approx(0.9)


@pytest.fixture(scope="module")
def onnx_depth():
    path = Config.MODELS_DIR / "midas_v21_small_256.onnx"
    if not path.is_file():
        pytest.skip("MiDaS ONNX model not present")
    from basira.perception import depth_estimator as d
    saved = Config.DEPTH_MODEL_PATH
    Config.DEPTH_MODEL_PATH = str(path)
    d._backend = None
    d._model_missing = False
    yield d
    Config.DEPTH_MODEL_PATH = saved


def test_midas_output_shape_and_normalisation(onnx_depth, bus_image):
    result = onnx_depth.estimate_depth(bus_image)
    assert result.shape == (256, 256) and result.dtype == np.float32
    assert np.isfinite(result).all()
    assert np.percentile(result, 95) == pytest.approx(1.0, abs=1e-3)


def test_midas_nearer_things_score_higher(onnx_depth, bus_image):
    result = onnx_depth.estimate_depth(bus_image)
    h = result.shape[0]
    assert np.median(result[int(h * 0.85):]) > np.median(result[: int(h * 0.15)]), \
        "road in front of the camera must read closer than the sky"


def test_midas_is_deterministic(onnx_depth, bus_image):
    assert np.array_equal(onnx_depth.estimate_depth(bus_image), onnx_depth.estimate_depth(bus_image))


def test_midas_is_stable_under_brightness_change(onnx_depth, bus_image):
    base = onnx_depth.estimate_depth(bus_image)
    darker = onnx_depth.estimate_depth(cv2.convertScaleAbs(bus_image, alpha=0.5))
    assert np.corrcoef(base.ravel(), darker.ravel())[0, 1] > 0.9


def test_onnx_and_tflite_give_the_same_map(bus_image):
    """Regression: the ONNX model normalises internally, and normalising again in Python
    bent its output away from the TFLite model that has the same weights."""
    # The interpreter, not just the package: depth_estimator loads ai_edge_litert.interpreter,
    # whose native DLL can be present yet blocked (Windows App Control) -> ImportError.
    pytest.importorskip("ai_edge_litert.interpreter", exc_type=ImportError)
    onnx_path = Config.MODELS_DIR / "midas_v21_small_256.onnx"
    tflite_path = Config.MODELS_DIR / "midas_v21_small_256.tflite"
    if not (onnx_path.is_file() and tflite_path.is_file()):
        pytest.skip("MiDaS models not present")
    saved = Config.DEPTH_MODEL_PATH
    maps = {}
    try:
        for path in (onnx_path, tflite_path):
            Config.DEPTH_MODEL_PATH = str(path)
            depth._backend, depth._model_missing = None, False
            maps[path.suffix] = depth.estimate_depth(bus_image)
            assert depth._backend == ("opencv" if path.suffix == ".onnx" else "tflite")
    finally:
        Config.DEPTH_MODEL_PATH = saved
        depth._backend, depth._model_missing = None, False
    assert np.corrcoef(maps[".onnx"].ravel(), maps[".tflite"].ravel())[0, 1] > 0.99


def test_blank_frame_does_not_crash(onnx_depth):
    result = onnx_depth.estimate_depth(np.zeros((240, 320, 3), np.uint8))
    assert result is None or np.isfinite(result).all()


def test_empty_frame_returns_none():
    assert depth.estimate_depth(np.zeros((0, 0, 3), np.uint8)) is None
