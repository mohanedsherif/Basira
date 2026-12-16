import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import usage_cost  # noqa: E402

LOG = [
    "2026-12-16 10:00:00 INFO basira_cloud_ocr.app ocr ok: status=text images=3 model_ms=2100 total_ms=2300 tokens_in=9000 tokens_out=400",
    "2026-12-16 10:01:00 INFO basira_cloud_ocr.app ocr ok: status=no_text images=3 model_ms=1500 total_ms=1600 tokens_in=8800 tokens_out=40",
    "2026-12-16 10:02:00 WARNING basira_cloud_ocr.app ocr failed: code=model_invalid images=3 bytes=900000 ms=2000",
    "2026-12-16 10:03:00 INFO uvicorn GET /health 200",
]


def test_tokens_are_added_and_priced():
    s = usage_cost.summarise(LOG, 0.10, 0.50)
    assert s["readings"] == 2 and s["by_status"] == {"no_text": 1, "text": 1}
    assert s["input_tokens"] == 17800 and s["output_tokens"] == 440
    assert abs(s["cost_usd"] - (17800 * 0.10 + 440 * 0.50) / 1e6) < 1e-12
    assert s["failed"] == ["model_invalid"]


def test_empty_log_costs_nothing():
    s = usage_cost.summarise([], 0.10, 0.50)
    assert s["readings"] == 0 and s["cost_usd"] == 0 and s["cost_per_reading_usd"] is None
