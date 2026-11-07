"""Configuration parsing/validation and the performance monitor."""

import importlib

import pytest

from basira.utils import performance_monitor as pm


def reload_config(monkeypatch, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    import basira.config as cfg
    return importlib.reload(cfg).Config


@pytest.fixture(autouse=True)
def _restore_config():
    # Other modules hold a reference to the original Config class; put it back.
    import basira.config as cfg
    original = cfg.Config
    yield
    cfg.Config = original


def test_defaults_are_valid(monkeypatch):
    Config = reload_config(monkeypatch)
    assert Config.validate() == []
    assert Config.MODEL_BACKEND == "auto"
    assert Config.MODEL_PATH.endswith("yolo11n.pt")   # default unchanged until Pi regression passes
    assert Config.ENABLE_MODEL_FALLBACK is True
    assert Config.INFERENCE_INTERVAL == pytest.approx(Config.YOLO_EVERY_N * 0.033)


def test_env_overrides_and_relative_model_path(monkeypatch, root):
    Config = reload_config(monkeypatch,
                           BASIRA_MODEL_PATH="models/exported/yolo11n/yolo11n_224_ncnn_model",
                           BASIRA_MODEL_BACKEND="ncnn", BASIRA_INFERENCE_THREADS="2",
                           BASIRA_INFERENCE_INTERVAL="0", BASIRA_ENABLE_MODEL_FALLBACK="false")
    assert Config.MODEL_BACKEND == "ncnn" and Config.INFERENCE_THREADS == 2
    assert Config.INFERENCE_INTERVAL == 0 and Config.ENABLE_MODEL_FALLBACK is False
    assert Config.MODEL_PATH.replace("\\", "/").endswith("models/exported/yolo11n/yolo11n_224_ncnn_model")


@pytest.mark.parametrize("env, fragment", [
    ({"BASIRA_MODEL_BACKEND": "tensorrt"}, "BASIRA_MODEL_BACKEND"),
    ({"BASIRA_INPUT_SIZE": "250"}, "BASIRA_INPUT_SIZE"),
    ({"BASIRA_CONFIDENCE": "1.5"}, "BASIRA_CONFIDENCE"),
    ({"BASIRA_INFERENCE_THREADS": "-1"}, "BASIRA_INFERENCE_THREADS"),
    ({"BASIRA_INFERENCE_INTERVAL": "-0.1"}, "BASIRA_INFERENCE_INTERVAL"),
    ({"BASIRA_MAX_FRAME_AGE": "0"}, "BASIRA_MAX_FRAME_AGE"),
])
def test_invalid_values_are_reported(monkeypatch, env, fragment):
    Config = reload_config(monkeypatch, **env)
    problems = Config.validate()
    assert any(fragment in p for p in problems), problems


def test_decode_throttled_bits():
    flags = pm.decode_throttled(0x50005)
    assert flags["under_voltage_now"] and flags["throttled_now"]
    assert flags["under_voltage_occurred"] and flags["throttled_occurred"]
    assert not flags["arm_freq_capped_now"] and flags["raw"] == "0x50005"


def test_thermal_state(monkeypatch):
    mon = pm.PerformanceMonitor(thermal_soft_limit=80)
    monkeypatch.setattr(pm, "read_throttled", lambda: None)
    for temp, expected in ((None, "unknown"), (55.0, "ok"), (82.5, "hot")):
        monkeypatch.setattr(pm, "read_cpu_temperature", lambda t=temp: t)
        mon._last_system_sample = -1e9
        assert mon.thermal_state() == expected
    monkeypatch.setattr(pm, "read_cpu_temperature", lambda: 60.0)
    monkeypatch.setattr(pm, "read_throttled", lambda: pm.decode_throttled(0x4))
    monkeypatch.setattr(pm.os, "name", "posix")
    mon._last_system_sample = -1e9
    assert mon.thermal_state() == "hot"


def test_monitor_counts_skipped_frames_and_staleness():
    mon = pm.PerformanceMonitor()
    for fid, stale in ((1, False), (2, False), (6, True), (7, False)):
        mon.record_inference(fid, 20.0, 30.0, stale)
    snap = mon.snapshot(model="m")
    assert snap["frames_processed"] == 4 and snap["frames_dropped"] == 3
    assert snap["stale_results"] == 1 and snap["latency_median_ms"] == 20.0
    assert "BASIRA EDGE STATUS" in pm.format_status(snap)


def test_non_pi_host_is_labelled():
    if not pm.is_raspberry_pi():
        assert pm.environment_label().startswith("NOT A RASPBERRY PI")
