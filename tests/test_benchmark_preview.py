"""scripts/benchmarks/benchmark_preview.py: argument checks and the preview poller's accounting."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "benchmarks" / "benchmark_preview.py"
spec = importlib.util.spec_from_file_location("benchmark_preview", SCRIPT)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


@pytest.mark.parametrize("argv", [
    ["--seconds", "1"], ["--seconds", "4000"], ["--fps", "0.5"], ["--fps", "5", "12"],
    ["--warmup", "-1"], ["--repeat", "0"], ["--repeat", "11"], ["--settle", "700"],
    ["--base", "127.0.0.1:8765"], ["--base", "ftp://pi:8765"],
])
def test_out_of_range_arguments_are_refused(argv):
    with pytest.raises(SystemExit) as e:
        bench.main(["--token", "t", *argv])
    assert e.value.code == 2


def test_a_missing_token_is_refused(monkeypatch):
    monkeypatch.delenv("BASIRA_API_TOKEN", raising=False)
    with pytest.raises(SystemExit) as e:
        bench.main(["--token", ""])
    assert e.value.code == 2


def test_rates_exclude_paused_time_and_count_three_byte_sizes():
    poller = bench.PreviewPoller("t", "http://x", 5)
    poller.frames, poller.jpeg, poller.b64, poller.body = 10, [1000] * 10, [1336] * 10, 20000
    poller.paused_s = 5.0
    out = poller.summary(10.0)                  # 10 s elapsed, 5 s of them paused for OCR
    assert out["preview_frames_per_live_s"] == 2.0
    assert out["jpeg_kbit_per_live_s"] == 16.0
    assert out["base64_kbit_per_live_s"] == pytest.approx(21.4, abs=0.1)
    assert out["http_body_kbit_per_live_s"] == 32.0
