"""deployment/health_probe.sh with stand-ins for systemctl, curl and pgrep: what the root-run probe
does in each state of basira.service. Needs bash (skipped where there is none)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")


def run_probe(tmp_path, *, failed=False, active=True, uptime_s=1000, active_since_s=100, healthy=True,
              installing=False, runs=1):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "systemctl.log"
    (bin_dir / "systemctl").write_text(f"""#!/bin/bash
echo "$*" >> "{log.as_posix()}"
case "$1" in
  is-failed) exit {0 if failed else 1} ;;
  is-active) exit {0 if active else 3} ;;
  show) echo {active_since_s * 1000000} ;;
esac
exit 0
""", newline="\n")
    (bin_dir / "curl").write_text(f"#!/bin/bash\nexit {0 if healthy else 7}\n", newline="\n")
    (bin_dir / "pgrep").write_text(f"#!/bin/bash\nexit {0 if installing else 1}\n", newline="\n")
    (bin_dir / "awk").write_text(f"#!/bin/bash\nprintf '%d' {uptime_s * 1000000}\n", newline="\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    script = (ROOT / "deployment/health_probe.sh").as_posix()
    env = {**os.environ, "BASIRA_PROBE_STATE_DIR": (tmp_path / "state").as_posix(),
           "PATH": f"{bin_dir.as_posix()}{os.pathsep}{os.environ.get('PATH', '')}"}
    outputs = []
    for _ in range(runs):
        result = subprocess.run([BASH, script], env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        outputs.append(result.stdout)
    calls = log.read_text().splitlines() if log.exists() else []
    return outputs, calls


def actions(calls):
    return [c for c in calls if c.split()[0] in ("restart", "start", "reset-failed")]


def test_healthy_service_is_left_alone(tmp_path):
    _, calls = run_probe(tmp_path, runs=3)
    assert actions(calls) == []


def test_silent_api_is_restarted_after_three_probes_not_before(tmp_path):
    outputs, calls = run_probe(tmp_path, healthy=False, runs=2)
    assert actions(calls) == [] and "(2/3)" in outputs[1]
    outputs, calls = run_probe(tmp_path, healthy=False, runs=1)
    assert actions(calls) == ["restart --no-block basira.service"]


def test_a_failed_unit_is_reset_and_started(tmp_path):
    _, calls = run_probe(tmp_path, failed=True)
    assert actions(calls) == ["reset-failed basira.service", "start --no-block basira.service"]


def test_a_deliberately_stopped_service_stays_stopped(tmp_path):
    _, calls = run_probe(tmp_path, active=False, healthy=False, runs=4)
    assert actions(calls) == []


def test_no_restart_while_models_load_after_a_start(tmp_path):
    _, calls = run_probe(tmp_path, healthy=False, uptime_s=1000, active_since_s=950, runs=4)
    assert actions(calls) == []


def test_no_action_while_a_release_is_installed(tmp_path):
    _, calls = run_probe(tmp_path, failed=True, healthy=False, installing=True, runs=4)
    assert actions(calls) == []
