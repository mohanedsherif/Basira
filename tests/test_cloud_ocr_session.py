"""The real Cloud OCR session script (scripts/evaluation/cloud_ocr_session.py) against a fake
glasses API: no network, no paid call. Checks its safety rules and what it records."""

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "evaluation"))
import cloud_ocr_session as S  # noqa: E402

if not S.MANIFEST.exists():   # the Pi release ships without the printed corpus; the session runs on the PC
    pytest.skip("OCR corpus not present", allow_module_level=True)
REFERENCE = json.loads(S.MANIFEST.read_text(encoding="utf-8"))
EN = next(e["text"] for e in REFERENCE if e["category"] == "printed_en")


class FakeGlasses:
    def __init__(self, mode="mobile_cloud", allow=True, online=True, text=EN, state="completed"):
        self.mode, self.allow, self.online, self.text, self.state = mode, allow, online, text, state
        self.requests = 0
        self.polls = 0
        self.pressed = None

    def get(self, path, timeout=5):
        if path == "/ocr/capabilities":
            return {"mode": self.mode, "allow_cloud": self.allow, "worker_online": self.online}
        if path.startswith("/ocr/jobs/"):
            self.polls += 1
            state = self.state if self.polls >= 2 else "processing"
            return {"id": "j1", "state": state, "text": self.text if state == "completed" else "",
                    "lines": [{"text": self.text, "language": "en"}], "error_code": None, "uncertain": False,
                    "timings_ms": {"capture": 900, "download": 300, "cloud": 2100, "model": 1500, "total": 3600}}
        if path == "/status":
            return {"voice": {"last_reading_start": {"at": self.pressed + 4.0, "queued_at": self.pressed + 3.7,
                                                     "latency_ms": 300}}}
        if path == "/preview":
            return {"enabled": True, "paused": "ocr" if self.polls < 2 else None}
        raise AssertionError(path)

    def post(self, path, body=None, timeout=10):
        assert path == "/ocr/request"
        self.requests += 1
        self.pressed = time.time()
        return {"accepted": True, "job": {"id": "j1", "state": "capturing"}}


def answers(*values):
    it = iter(values)
    return lambda prompt="": next(it)


def test_refuses_to_start_unless_the_glasses_are_in_cloud_mode(tmp_path):
    with pytest.raises(SystemExit, match="cloud reading mode"):
        S.main(["--base", "x", "--out", str(tmp_path / "o.jsonl")], ask=answers(), api=FakeGlasses(mode="pi_easyocr"))
    with pytest.raises(SystemExit, match="no phone"):
        S.main(["--base", "x", "--out", str(tmp_path / "o.jsonl")], ask=answers(), api=FakeGlasses(online=False))


def test_nothing_is_requested_without_enter_and_skips_are_not_paid(tmp_path):
    glasses = FakeGlasses()
    S.main(["--base", "x", "--out", str(tmp_path / "o.jsonl"), "--no-preview"],
           ask=answers(*["s"] * 10), api=glasses)
    assert glasses.requests == 0


def test_stop_rule_after_the_first_reading_and_what_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(S.time, "sleep", lambda s: None)
    glasses = FakeGlasses()
    out = tmp_path / "o.jsonl"
    done = S.main(["--base", "x", "--out", str(out), "--no-preview"],
                  ask=answers("", "c", "", "n"), api=glasses)
    assert done == 1 and glasses.requests == 1                 # stopped: no second paid call
    record = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    assert record["cer"] == 0.0 and record["wer"] == 0.0
    assert record["timings_ms"]["model"] == 1500
    assert record["speech"]["queued_to_audio_ms"] == 300 and 3500 <= record["speech"]["press_to_audio_ms"] <= 4500
    assert record["pronunciation"] == "c"
    assert "BASIRA_API_TOKEN" not in out.read_text(encoding="utf-8")


def test_a_blank_sheet_is_scored_on_saying_nothing():
    assert S.score("", {"state": "no_text", "text": ""}) == {"cer": None, "wer": None, "expected_no_text": True,
                                                            "said_nothing": True}
    assert S.score("", {"state": "completed", "text": "ghost"})["said_nothing"] is False


def test_preview_pause_and_recovery_are_measured():
    watch = S.PreviewWatch(api=None)
    watch.events = [(10.0, "ocr", True), (11.0, "ocr", True), (14.0, None, True)]
    summary = watch.summary(job_end=12.5)
    assert summary["paused_for_ocr"] and summary["resumed_after_job_s"] == 1.5
    assert S.PreviewWatch(api=None).summary(1.0)["measured"] is False


def test_the_plan_is_ten_readings_with_references():
    assert len(S.PLAN) == S.MAX_READINGS == 10
    for category, _ in S.PLAN:
        S.reference_for(category, REFERENCE)
