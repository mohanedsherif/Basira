"""
Print and save the edge environment BASIRA runs on: Pi model, RAM, OS, CPU
governor, temperature, throttling and the inference runtimes that are installed.

    python scripts/deploy/inspect_raspberry_pi.py [--out benchmarks/results/<name>/environment.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from basira.inference.model_manager import RUNTIME_INSTALL_HINTS, RUNTIME_MODULES  # noqa: E402
from basira.utils.performance_monitor import collect_environment  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", help="write environment.json here")
    args = ap.parse_args()

    env = collect_environment()
    print(json.dumps(env, indent=2, default=str))

    problems = []
    if not env["is_raspberry_pi"]:
        problems.append("Not a Raspberry Pi: any benchmark here is a development-machine measurement.")
    if env["machine"] not in ("aarch64", "arm64") and env["is_raspberry_pi"]:
        problems.append(f"32-bit userland ({env['machine']}): use 64-bit Raspberry Pi OS; "
                        "PyTorch, ONNX Runtime and LiteRT wheels are aarch64-only.")
    if env["cpu_governor"] and env["cpu_governor"] != "performance" and env["is_raspberry_pi"]:
        problems.append(f"CPU governor is '{env['cpu_governor']}'; for benchmarks set 'performance' "
                        "(sudo cpufreq-set -g performance) and record it.")
    throttled = env.get("throttled") or {}
    if throttled.get("under_voltage_occurred"):
        problems.append("Under-voltage has occurred since boot: use the official PSU (Pi 5: 5V/5A).")
    if throttled.get("throttled_occurred"):
        problems.append("Thermal/firmware throttling has occurred since boot: add a heatsink/active cooler.")
    for fmt, mods in RUNTIME_MODULES.items():
        if not all(env["versions"].get(m) for m in mods):
            problems.append(f"{fmt} runtime not installed ({RUNTIME_INSTALL_HINTS[fmt]})")

    print("\nFindings:")
    for p in problems or ["none"]:
        print(f"  - {p}")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({**env, "findings": problems}, indent=2, default=str))


if __name__ == "__main__":
    main()
