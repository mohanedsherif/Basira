"""Scoring of scripts/evaluation/ocr_benchmark.py (no OCR engine runs here)."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "evaluation"))

import ocr_benchmark as B  # noqa: E402


def test_cer_wer_and_arabic_normalisation():
    assert B.cer("WELCOME TO BASIRA", "WELCOME T0 BASIRA") == 1 / 17
    assert B.wer("play good", "plag") == 1.0
    assert B.cer("مرحبا", "مَرْحَبًا") == 0.0          # diacritics do not count against a reader
    assert B.cer("الغرفة ٢٠٤", "الغرفه 204") == 0.0     # teh marbuta and Arabic-Indic digits folded
    assert B.cer("EXIT", "exit.") == 0.0


def test_summary_marks_unmeasured_values_pending_and_scores_no_text():
    entries = [{"file": "a.jpg", "text": "EXIT", "category": "printed_en"},
               {"file": "b.jpg", "text": "", "category": "no_text"},
               {"file": "c.jpg", "text": "never run", "category": "printed_en"}]
    rows, summary = B.score(entries, {"a.jpg": {"text": "EXIT"}, "b.jpg": {"text": "~ |"}})
    assert len(rows) == 2                                     # c.jpg was not run: not scored as a miss
    assert summary["printed_en"]["exact_match"] == 1.0
    assert summary["printed_en"]["latency_median_ms"] == B.PENDING
    assert summary["no_text"]["no_text_false_positive_rate"] == 0.0   # punctuation only is not text
    assert summary["no_text"]["cer"] == B.PENDING


def test_results_file_round_trip(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "manifest.json").write_text(json.dumps([{"file": "a.jpg", "text": "play good", "category": "hand"}]),
                                          encoding="utf-8")
    results = tmp_path / "phone.json"
    results.write_text(json.dumps({"provider": "mlkit_latin", "device": "test",
                                   "results": {"a.jpg": {"text": "play good", "ms": 400}}}), encoding="utf-8")
    B.main(["--corpus", str(corpus), "--provider", f"results:{results}", "--out", str(tmp_path / "out")])
    report = json.loads((tmp_path / "out" / "ocr_benchmark.json").read_text(encoding="utf-8"))
    assert report["summary"]["ALL"]["cer"] == 0.0 and report["meta"]["device"] == "test"
    assert report["summary"]["ALL"]["latency_median_ms"] == 400
