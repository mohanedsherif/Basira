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


def _cpu_total_and_busy(times):
    """(total, busy) seconds from psutil.cpu_times(), counted the way psutil.cpu_percent does:
    guest time is already inside user/nice on Linux, and iowait is idle."""
    total = sum(times)
    for name in ("guest", "guest_nice"):
        total -= getattr(times, name, 0.0)
    idle = getattr(times, "idle", 0.0) + getattr(times, "iowait", 0.0)
    return total, total - idle


class CpuSampler:
    """CPU use since the previous sample, three clearly separate figures:

    cpu_process_percent              this process, all threads, as psutil reports it: 100 = one
                                     logical core fully busy, so the maximum is 100 x cores
                                     (400 on a Raspberry Pi 5)
    cpu_process_normalized_percent   cpu_process_percent / logical cores: this process's share of
                                     the whole device's CPU capacity, 0-100
    cpu_system_percent               the whole device, every process, 0-100, from system CPU times

    One psutil.Process instance is kept and primed: psutil stores the previous reading on the
    instance, so a new Process() per sample always reported 0.0. The system figure keeps its
    own previous cpu_times() instead of psutil.cpu_percent(None), whose baseline is module-wide
    and reset by any other caller.
    """

    KEYS = ("cpu_process_percent", "cpu_process_normalized_percent", "cpu_system_percent")

    def __init__(self, ps=None):
        self._ps = psutil if ps is None else ps
        self._lock = threading.Lock()
        self.cores = os.cpu_count() or 1
        self._proc = None
        self._last_system = None
        if self._ps is None:
            return
        self.cores = self._ps.cpu_count() or self.cores
        self._proc = self._ps.Process()
        self._proc.cpu_percent(None)                 # prime: the first reading is always 0.0
        self._last_system = _cpu_total_and_busy(self._ps.cpu_times())

    def sample(self) -> dict:
        if self._proc is None:
            return {key: None for key in self.KEYS}
        with self._lock:
            process = self._proc.cpu_percent(None)
            now = _cpu_total_and_busy(self._ps.cpu_times())
            (total0, busy0), (total1, busy1) = self._last_system, now
            self._last_system = now
        elapsed = total1 - total0
        system = None if elapsed <= 0 else max(0.0, min(100.0, 100.0 * (busy1 - busy0) / elapsed))
        return {
            "cpu_process_percent": round(process, 1),
            "cpu_process_normalized_percent": round(process / self.cores, 1),
            "cpu_system_percent": None if system is None else round(system, 1),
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
        # Camera frames the detector never ran on BY DESIGN: the one-frame slot keeps only the
        # newest frame and INFERENCE_INTERVAL paces inference (30 FPS camera, 0.132 s interval:
        # about 3 of 4 frames). Not a loss. Real capture problems are counted by the camera
        # (capture_failures, camera_reconnects) and the detector (camera_stalls).
        self.frames_skipped = 0
        self.stale_results = 0
        self.failures = 0
        self._last_frame_id = None
        self._last_log = time.monotonic()
        self._last_system_sample = float("-inf")
        self._sampling = threading.Lock()           # one probe at a time
        self._cpu = CpuSampler()
        self._system = {"temperature_c": None, "throttled": None, "rss_mb": None,
                        "cpu_count_logical": self._cpu.cores, **{k: None for k in CpuSampler.KEYS}}

    def record_inference(self, frame_id, latency_ms, e2e_ms=None, stale=False):
        now = time.monotonic()
        with self._lock:
            if self._last_frame_id is not None and frame_id > self._last_frame_id + 1:
                self.frames_skipped += frame_id - self._last_frame_id - 1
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
        """Temperature, throttling, memory and CPU, at most max_age old. May start a process
        (vcgencmd, up to 1 s when the Pi is busy): never call it on the detector thread with a
        finite max_age."""
        if time.monotonic() - self._last_system_sample > max_age:
            with self._sampling:
                if time.monotonic() - self._last_system_sample > max_age:     # not done meanwhile
                    self._system = {
                        "temperature_c": read_cpu_temperature(),
                        "throttled": read_throttled() if os.name == "posix" else None,
                        "rss_mb": process_rss_mb(),
                        "cpu_count_logical": self._cpu.cores,
                        **self._cpu.sample(),
                    }
                    self._last_system_sample = time.monotonic()
        return self._system

    def refresh_in_background(self, max_age=2.0):
        """Probe on another thread when the figures are older than max_age and no probe is running.
        Returns at once; readers get the previous figures until it finishes."""
        if time.monotonic() - self._last_system_sample > max_age and not self._sampling.locked():
            threading.Thread(target=self._background_probe, args=(max_age,), daemon=True,
                             name="system-probe").start()

    def _background_probe(self, max_age):
        try:
            self.sample_system(max_age)
        except Exception as e:                      # a probe must never matter to detection
            print(f"[Monitor] System probe failed: {type(e).__name__}: {e}")

    def thermal_state(self) -> str:
        """'ok', 'hot' (above the soft limit or firmware throttling now) or 'unknown'. Called on
        every detector tick: answers from the last probe and renews it in the background."""
        self.refresh_in_background()
        s = self._system
        throttled = s["throttled"] or {}
        if throttled.get("throttled_now") or throttled.get("soft_temp_limit_now"):
            return "hot"
        temp = s["temperature_c"]
        if temp is None:
            return "unknown"
        return "hot" if temp >= self.thermal_soft_limit else "ok"

    def snapshot(self, system_max_age=2.0, **extra) -> dict:
        with self._lock:
            lat = latency_summary(self._latency)
            e2e = latency_summary(self._e2e)
            seen = self.frames_processed + self.frames_skipped
            counters = {
                "frames_processed": self.frames_processed,
                "frames_skipped": self.frames_skipped,
                "frames_skipped_percent": round(100.0 * self.frames_skipped / seen, 1) if seen else None,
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
            **self.sample_system(system_max_age),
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
        f"CPU: process {_fmt(s.get('cpu_process_percent'), '%')} of one core "
        f"({_fmt(s.get('cpu_process_normalized_percent'), '%')} of {s.get('cpu_count_logical', 'n/a')} cores)  "
        f"device {_fmt(s.get('cpu_system_percent'), '%')}",
        f"RSS: {_fmt(s.get('rss_mb'), ' MB')}  "
        f"Temp: {_fmt(s.get('temperature_c'), ' C')}  Throttled: {throttle_txt}",
        f"Frames processed {s.get('frames_processed')}  skipped by design {s.get('frames_skipped')} "
        f"({_fmt(s.get('frames_skipped_percent'), '%')}, newest-frame slot + inference interval)  "
        f"stale {s.get('stale_results')}",
        f"Camera problems: capture failures {s.get('capture_failures', 'n/a')}  "
        f"reconnects {s.get('camera_reconnects', 'n/a')}  stalls {s.get('camera_stalls', 'n/a')}  "
        f"| inference failures {s.get('failures')} (consecutive {s.get('consecutive_failures', 0)})",
        f"Danger alert pipeline: {s.get('detection_state', 'n/a')}  Voice: {s.get('voice_state', 'n/a')}",
    ]
    return "\n".join(lines)
