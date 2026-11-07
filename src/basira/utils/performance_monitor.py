"""
utils/performance_monitor.py — Lightweight runtime health metrics for the Pi.

Reads Raspberry Pi temperature / throttling where available and keeps rolling
latency statistics. Every reader returns None on platforms that do not expose the
value, so nothing here is ever estimated.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

from ..inference.metrics import latency_summary

try:
    import psutil
except ImportError:          # optional dependency
    psutil = None

_THERMAL_ZONE = Path("/sys/class/thermal/thermal_zone0/temp")
_DT_MODEL = Path("/proc/device-tree/model")

# vcgencmd get_throttled bit meanings (Raspberry Pi firmware documentation)
THROTTLE_BITS = {
    0: "under_voltage_now",
    1: "arm_freq_capped_now",
    2: "throttled_now",
    3: "soft_temp_limit_now",
    16: "under_voltage_occurred",
    17: "arm_freq_capped_occurred",
    18: "throttled_occurred",
    19: "soft_temp_limit_occurred",
}


def raspberry_pi_model() -> str | None:
    try:
        return _DT_MODEL.read_text(errors="ignore").strip("\x00").strip() or None
    except OSError:
        return None


def is_raspberry_pi() -> bool:
    model = raspberry_pi_model()
    return bool(model and "raspberry pi" in model.lower())


def read_cpu_temperature() -> float | None:
    try:
        return int(_THERMAL_ZONE.read_text().strip()) / 1000.0
    except (OSError, ValueError):
        return None


def decode_throttled(value: int) -> dict:
    flags = {name: bool(value & (1 << bit)) for bit, name in THROTTLE_BITS.items()}
    flags["raw"] = hex(value)
    return flags


def read_throttled() -> dict | None:
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True,
                             text=True, timeout=1.0).stdout
        return decode_throttled(int(out.strip().split("=")[1], 16))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def read_arm_clock_mhz() -> float | None:
    try:
        out = subprocess.run(["vcgencmd", "measure_clock", "arm"], capture_output=True,
                             text=True, timeout=1.0).stdout
        return int(out.strip().split("=")[1]) / 1e6
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def process_rss_mb() -> float | None:
    if psutil is None:
        return None
    return psutil.Process().memory_info().rss / 2**20


def process_peak_rss_mb() -> float | None:
    """Peak resident memory of this process since start."""
    if sys.platform != "win32":
        try:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return peak / 2**20 if sys.platform == "darwin" else peak / 1024
        except (ImportError, OSError):
            return None
    if psutil is None:
        return None
    return getattr(psutil.Process().memory_info(), "peak_wset", 0) / 2**20 or None


def environment_label() -> str:
    model = raspberry_pi_model()
    if model and "raspberry pi" in model.lower():
        return model
    return f"NOT A RASPBERRY PI ({platform.system()} {platform.machine()})"


def _read(path) -> str | None:
    try:
        return Path(path).read_text(errors="ignore").strip()
    except OSError:
        return None


def collect_environment() -> dict:
    """Hardware / OS / library facts recorded next to every benchmark result."""
    import importlib

    versions = {}
    for mod in ("ultralytics", "torch", "torchvision", "cv2", "numpy", "onnx", "onnxruntime",
                "ncnn", "ai_edge_litert", "tflite_runtime", "tensorflow", "psutil"):
        try:
            versions[mod] = getattr(importlib.import_module(mod), "__version__", "installed")
        except Exception:
            versions[mod] = None
    os_release = {}
    for line in (_read("/etc/os-release") or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            os_release[k] = v.strip('"')
    mem_total = psutil.virtual_memory().total / 2**30 if psutil else None
    return {
        "host_label": environment_label(),
        "is_raspberry_pi": is_raspberry_pi(),
        "raspberry_pi_model": raspberry_pi_model(),
        "platform": platform.platform(),
        "os_pretty_name": os_release.get("PRETTY_NAME"),
        "kernel": platform.release(),
        "machine": platform.machine(),
        "processor": platform.processor() or None,
        "cpu_count_logical": os.cpu_count(),
        "ram_total_gb": round(mem_total, 2) if mem_total else None,
        "python": sys.version.split()[0],
        "cpu_governor": _read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
        "cpu_max_freq_mhz": (int(_read("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq") or 0) / 1000) or None,
        "arm_clock_mhz": read_arm_clock_mhz(),
        "temperature_c": read_cpu_temperature(),
        "throttled": read_throttled(),
        "versions": versions,
    }


class PerformanceMonitor:
    """Rolling metrics for the live detector. Cheap enough to leave on; logging is opt-in."""

    def __init__(self, enabled=False, log_interval=10.0, window=300, thermal_soft_limit=80.0):
        self.enabled = enabled
        self.log_interval = log_interval
        self.thermal_soft_limit = thermal_soft_limit
        self._lock = threading.Lock()
        self._latency = deque(maxlen=window)        # total predict wall time (ms)
        self._e2e = deque(maxlen=window)            # frame capture -> detections ready (ms)
        self._inference_times = deque(maxlen=window)
        self.frames_processed = 0
        self.frames_dropped = 0                     # camera frames never sent to the model
        self.stale_results = 0
        self.failures = 0
        self._last_frame_id = None
        self._last_log = time.monotonic()
        self._last_system_sample = 0.0
        self._system = {"temperature_c": None, "throttled": None,
                        "cpu_percent": None, "rss_mb": None}
        if psutil is not None:
            psutil.Process().cpu_percent(None)       # prime the CPU counter

    def record_inference(self, frame_id, latency_ms, e2e_ms=None, stale=False):
        now = time.monotonic()
        with self._lock:
            if self._last_frame_id is not None and frame_id > self._last_frame_id + 1:
                self.frames_dropped += frame_id - self._last_frame_id - 1
            self._last_frame_id = frame_id
            self.frames_processed += 1
            self._latency.append(latency_ms)
            if e2e_ms is not None:
                self._e2e.append(e2e_ms)
            self._inference_times.append(now)
            if stale:
                self.stale_results += 1

    def record_failure(self):
        with self._lock:
            self.failures += 1

    def inference_fps(self) -> float:
        with self._lock:
            t = list(self._inference_times)
        if len(t) < 2 or t[-1] <= t[0]:
            return 0.0
        return (len(t) - 1) / (t[-1] - t[0])

    def sample_system(self, max_age=2.0) -> dict:
        now = time.monotonic()
        if now - self._last_system_sample >= max_age:
            self._last_system_sample = now
            self._system = {
                "temperature_c": read_cpu_temperature(),
                "throttled": read_throttled() if os.name == "posix" else None,
                "cpu_percent": psutil.Process().cpu_percent(None) if psutil else None,
                "rss_mb": process_rss_mb(),
            }
        return self._system

    def thermal_state(self) -> str:
        """'ok', 'hot' (above the soft limit or firmware throttling now) or 'unknown'."""
        s = self.sample_system()
        throttled = s["throttled"] or {}
        if throttled.get("throttled_now") or throttled.get("soft_temp_limit_now"):
            return "hot"
        temp = s["temperature_c"]
        if temp is None:
            return "unknown"
        return "hot" if temp >= self.thermal_soft_limit else "ok"

    def snapshot(self, **extra) -> dict:
        with self._lock:
            lat = latency_summary(self._latency)
            e2e = latency_summary(self._e2e)
            counters = {
                "frames_processed": self.frames_processed,
                "frames_dropped": self.frames_dropped,
                "stale_results": self.stale_results,
                "failures": self.failures,
            }
        snap = {
            "inference_fps": self.inference_fps(),
            "latency_median_ms": lat["median_ms"],
            "latency_p95_ms": lat["p95_ms"],
            "e2e_median_ms": e2e["median_ms"],
            "e2e_p95_ms": e2e["p95_ms"],
            **counters,
            **self.sample_system(),
            "environment": environment_label(),
        }
        snap.update(extra)
        return snap

    def log_due(self) -> bool:
        """True at most once per log_interval while logging is enabled (cheap to call per frame)."""
        if not self.enabled:
            return False
        now = time.monotonic()
        if now - self._last_log < self.log_interval:
            return False
        self._last_log = now
        return True


def _fmt(value, unit="", digits=1):
    if value is None or (isinstance(value, float) and value != value):
        return "n/a"
    return f"{value:.{digits}f}{unit}"


def format_status(s: dict) -> str:
    throttled = s.get("throttled")
    throttle_txt = "n/a" if throttled is None else (
        "THROTTLED" if throttled.get("throttled_now") else
        "under-voltage" if throttled.get("under_voltage_now") else "no"
    )
    lines = [
        "──── BASIRA EDGE STATUS ────",
        f"Host: {s.get('environment')}",
        f"Model: {s.get('model', 'n/a')}  Backend: {s.get('backend', 'n/a')}  Input: {s.get('input_size', 'n/a')}",
        f"Camera: {s.get('camera', 'n/a')}  Capture FPS: {_fmt(s.get('capture_fps'))}",
        f"Inference FPS: {_fmt(s.get('inference_fps'))}  "
        f"median {_fmt(s.get('latency_median_ms'), ' ms')}  p95 {_fmt(s.get('latency_p95_ms'), ' ms')}",
        f"End-to-end: median {_fmt(s.get('e2e_median_ms'), ' ms')}  p95 {_fmt(s.get('e2e_p95_ms'), ' ms')}",
        f"CPU: {_fmt(s.get('cpu_percent'), '%')}  RSS: {_fmt(s.get('rss_mb'), ' MB')}  "
        f"Temp: {_fmt(s.get('temperature_c'), ' C')}  Throttled: {throttle_txt}",
        f"Frames processed {s.get('frames_processed')}  dropped {s.get('frames_dropped')}  "
        f"stale {s.get('stale_results')}  failures {s.get('failures')} "
        f"(consecutive {s.get('consecutive_failures', 0)})",
        f"Danger alert pipeline: {s.get('detection_state', 'n/a')}  Voice: {s.get('voice_state', 'n/a')}",
    ]
    return "\n".join(lines)
