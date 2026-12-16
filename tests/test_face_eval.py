"""Face evaluation scoring (scripts/evaluation/face_eval.py) on hand-made event logs. These check
the arithmetic only; no face recognition result exists yet."""

import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "evaluation"))
import face_eval as F  # noqa: E402


def trial(n, start, end, scenario, present):
    return {"trial": str(n), "start": start, "end": end, "scenario": scenario, "condition": "",
            "present": set(present)}


def ev(wall, event, name=None, status=None):
    return {"wall": wall, "event": event, "name": name, "status": status, "track": 1}


def test_naming_an_unknown_person_is_a_false_acceptance():
    result = F.score([ev(5, "confirmed", "Mona")], [trial(1, 0, 10, "unknown", ["unknown"])])
    assert result["false_acceptance_per_trial"] == 1.0
    assert result["trials"][0]["false_acceptances"] == ["Mona"]


def test_a_present_person_never_named_is_a_false_rejection_and_latency_is_measured():
    events = [ev(2.5, "confirmed", "Mona"), ev(1.0, "observation", "Mona", "match")]
    trials = [trial(1, 0, 10, "single", ["Mona"]), trial(2, 20, 30, "single", ["Omar"])]
    result = F.score(events, trials)
    assert result["false_rejection"] == 0.5
    assert result["time_to_name_s"]["median"] == 2.5
    assert result["false_acceptance_per_trial"] == 0.0


def test_a_name_that_moves_to_the_other_person_after_crossing_counts():
    # Both present, but the log shows a confirmation for someone who was not there.
    events = [ev(1, "confirmed", "Mona"), ev(4, "confirmed", "Sara")]
    result = F.score(events, [trial(1, 0, 10, "crossing", ["Mona", "Omar"])])
    assert result["trials"][0]["false_acceptances"] == ["Sara"]
    assert result["trials"][0]["not_named"] == ["Omar"]


def test_single_wrong_matches_are_counted_before_voting():
    events = [ev(1, "observation", "Omar", "match"), ev(2, "observation", "Mona", "match")]
    result = F.score(events, [trial(1, 0, 10, "single", ["Mona"])])
    assert result["single_match_error"] == 0.5


def test_files_round_trip_and_performance_is_split_by_baseline(tmp_path):
    events = tmp_path / "faces-1.jsonl"
    events.write_text("\n".join(json.dumps(e) for e in [ev(15, "confirmed", "Mona")]), encoding="utf-8")
    trials = tmp_path / "trials.csv"
    with open(trials, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["trial", "start", "end", "scenario", "condition", "present"])
        w.writerow([1, 0, 10, "baseline", "", ""])
        w.writerow([2, 10, 20, "single", "LED", "Mona"])
    perf = tmp_path / "perf.csv"
    perf.write_text("wall,inference_fps,latency_median_ms,latency_p95_ms,cpu_system_percent,temperature_c\n"
                    "5,7.5,120,150,50,60\n15,6.0,140,170,70,65\n", encoding="utf-8")
    result = F.main(["score", "--events", str(tmp_path / "faces-*.jsonl"), "--trials", str(trials), "--perf", str(perf)])
    assert result["false_rejection"] == 0.0
    assert result["performance"]["baseline"]["inference_fps_median"] == 7.5
    assert result["performance"]["face_trials"]["inference_fps_median"] == 6.0


def test_recording_refuses_when_face_recognition_is_off(tmp_path):
    import pytest
    api = lambda path: {"detector": {}} if path == "/status" else {"faces": {"enabled": False}}  # noqa: E731
    args = type("A", (), {"out": tmp_path / "t.csv", "base": "x"})
    with pytest.raises(SystemExit, match="off"):
        F.record(args, ask=lambda p="": "", api=api)
