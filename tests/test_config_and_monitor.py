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
        mon.sample_system(max_age=-1)            # what the background probe does
        assert mon.thermal_state() == expected
    monkeypatch.setattr(pm, "read_cpu_temperature", lambda: 60.0)
    monkeypatch.setattr(pm, "read_throttled", lambda: pm.decode_throttled(0x4))
    monkeypatch.setattr(pm.os, "name", "posix")
    mon.sample_system(max_age=-1)
    assert mon.thermal_state() == "hot"


def test_monitor_counts_skipped_frames_and_staleness():
    mon = pm.PerformanceMonitor()
    for fid, stale in ((1, False), (2, False), (6, True), (7, False)):
        mon.record_inference(fid, 20.0, 30.0, stale)
    snap = mon.snapshot(model="m")
    assert snap["frames_processed"] == 4 and snap["frames_skipped"] == 3
    assert snap["frames_skipped_percent"] == 42.9
    assert snap["stale_results"] == 1 and snap["latency_median_ms"] == 20.0
    assert "frames_dropped" not in snap                   # the misleading name is gone
    assert "BASIRA EDGE STATUS" in pm.format_status(snap)


def test_paced_inference_is_reported_as_skipping_not_loss():
    """Regression (Pi, 2026-11-21): a 30 FPS camera with the default 0.132 s interval processes
    about one frame in four. The other three are skipped on purpose, not lost."""
    mon = pm.PerformanceMonitor()
    for fid in range(1, 401, 4):
        mon.record_inference(fid, 30.0, 40.0)
    snap = mon.snapshot(capture_failures=0, camera_reconnects=0, camera_stalls=0)
    assert snap["frames_processed"] == 100 and snap["frames_skipped"] == 297
    assert 74 < snap["frames_skipped_percent"] < 76
    text = pm.format_status(snap)
    assert "skipped by design 297" in text and "capture failures 0" in text
    assert "dropped" not in text


# ── CPU: one primed psutil.Process, three defined figures ─────────────────────

CpuTimes = __import__("collections").namedtuple("scputimes", "user nice system idle iowait guest guest_nice")


class FakePsutil:
    """Mirrors psutil where it matters: each Process instance remembers its own previous
    reading, so the first cpu_percent(None) of every new instance is 0.0."""

    def __init__(self, times, process_percent=150.0, cores=4):
        self._times = iter(times)
        self.cores = cores
        self.processes = []
        fake = self

        class Process:
            def __init__(self):
                self._primed = False
                fake.processes.append(self)

            def cpu_percent(self, interval=None):
                first, self._primed = not self._primed, True
                return 0.0 if first else process_percent

            def memory_info(self):
                return __import__("types").SimpleNamespace(rss=100 * 2**20)
        self.Process = Process

    def cpu_count(self):
        return self.cores

    def cpu_times(self):
        return next(self._times)


T0 = CpuTimes(user=100, nice=0, system=50, idle=800, iowait=50, guest=10, guest_nice=0)
# +60 user (10 of it guest, already inside user), +20 system, +100 idle, +20 iowait:
# total 200 s, busy 80 s -> 40 % of the device.
T1 = CpuTimes(user=160, nice=0, system=70, idle=900, iowait=70, guest=20, guest_nice=0)


def test_cpu_sampler_reuses_one_primed_process_and_defines_each_figure():
    fake = FakePsutil([T0, T1, T1])
    sampler = pm.CpuSampler(fake)
    first = sampler.sample()
    assert first == {"cpu_process_percent": 150.0, "cpu_process_normalized_percent": 37.5,
                     "cpu_system_percent": 40.0}
    sampler.sample()
    assert len(fake.processes) == 1                     # never a fresh, unprimed instance


def test_monitor_cpu_is_not_stuck_at_zero(monkeypatch):
    """Regression: a new psutil.Process() per sample made every reading 0.0."""
    fake = FakePsutil([T0, T1, T1, T1])
    monkeypatch.setattr(pm, "psutil", fake)
    mon = pm.PerformanceMonitor()
    mon._last_system_sample = -1e9
    snap = mon.snapshot()
    assert snap["cpu_process_percent"] == 150.0
    assert snap["cpu_process_normalized_percent"] == 37.5 and snap["cpu_count_logical"] == 4
    assert snap["cpu_system_percent"] == 40.0
    assert "cpu_percent" not in snap
    text = pm.format_status(snap)
    assert "process 150.0% of one core (37.5% of 4 cores)" in text and "device 40.0%" in text


def test_real_cpu_sampler_sees_a_busy_loop():
    if pm.psutil is None:
        pytest.skip("psutil is not installed")
    import time
    sampler = pm.CpuSampler()
    end = time.perf_counter() + 0.5
    while time.perf_counter() < end:
        pass
    s = sampler.sample()
    assert s["cpu_process_percent"] > 30, s           # one thread spinning is ~100 % of one core
    assert s["cpu_process_normalized_percent"] == round(s["cpu_process_percent"] / sampler.cores, 1)
    assert 0 < s["cpu_system_percent"] <= 100


def test_cpu_without_psutil_is_unknown_not_zero(monkeypatch):
    monkeypatch.setattr(pm, "psutil", None)
    snap = pm.PerformanceMonitor().snapshot()
    assert snap["cpu_process_percent"] is None and snap["cpu_system_percent"] is None
    assert "process n/a" in pm.format_status(snap)


def test_non_pi_host_is_labelled():
    if not pm.is_raspberry_pi():
        assert pm.environment_label().startswith("NOT A RASPBERRY PI")
