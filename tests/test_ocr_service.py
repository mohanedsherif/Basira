"""
OCR pipeline without a camera or a real OCR install: reading order (Arabic RTL, English
LTR, mixed lines, columns), Tesseract TSV parsing, the Tesseract subprocess adapter (run
against a fake `tesseract` program: real pipes, timeout and kill), image quality checks,
preprocessing, and OcrService retries / cancellation / warnings. One test runs the real
Tesseract when it is installed.
"""

import os
import sys
import threading
import time

import cv2
import numpy as np
import pytest

from basira.config import Config
from basira.vision import text_preprocessing as tp
from basira.vision.ocr_engines import (
    EngineOutput,
    OcrCancelled,
    OcrEngineError,
    OcrTimeout,
    TesseractEngine,
    parse_tsv,
)
from basira.vision.ocr_service import (
    CAMERA,
    CANCELLED,
    ENGINE,
    TIMEOUT,
    OcrService,
    capture_still,
    is_important,
)
from basira.vision.text_layout import (
    LTR,
    RTL,
    Paragraph,
    Word,
    build_paragraphs,
    logical_word_order,
    order_regions,
    script_of,
)

HERE = os.path.dirname(__file__)


def W(text, x, y=10, w=None, h=20, conf=90.0, block=1, par=1, line=1):
    return Word(text, (x, y, w or 10 * len(text), h), conf, block, par, line)


def words_text(words):
    return " ".join(w.text for w in words)


# ── Reading order ─────────────────────────────────────


def test_arabic_line_reads_right_to_left_by_word_not_by_letter():
    # Visual, left to right on the sign: "جنيه 20 السعر"; logical: "السعر 20 جنيه"
    line = [W("السعر", 200), W("جنيه", 10), W("20", 100)]
    assert words_text(logical_word_order(line, RTL)) == "السعر 20 جنيه"


def test_english_and_numbers_inside_arabic_keep_their_order():
    # "اتصل على 010 1234 5678": a sign prints the number to be read left to right
    line = [W("010", 10), W("1234", 70), W("5678", 130), W("على", 190), W("اتصل", 250)]
    assert words_text(logical_word_order(line, RTL)) == "اتصل على 010 1234 5678"
    line = [W("Basira", 10), W("Smart", 90), W("Glasses", 170), W("نظارة", 260)]
    # The English phrase sits to the left of the Arabic word in an Arabic line
    assert words_text(logical_word_order(line, RTL)) == "نظارة Basira Smart Glasses"


def test_arabic_run_inside_english_line_is_reversed_as_a_run():
    # "Pharmacy صيدلية النور": visually "Pharmacy النور صيدلية"
    line = [W("Pharmacy", 10), W("النور", 120), W("صيدلية", 200)]
    assert words_text(logical_word_order(line, LTR)) == "Pharmacy صيدلية النور"


def test_punctuation_between_arabic_and_numbers_stays_in_place():
    # "السعر : 20" — visually "20 : السعر"
    line = [W("20", 10), W(":", 60), W("السعر", 100)]
    assert words_text(logical_word_order(line, RTL)) == "السعر : 20"


def test_letters_inside_words_are_never_reversed():
    para = build_paragraphs([W("مرحبا", 100), W("بك", 10)])
    assert para[0].text == "مرحبا بك"
    assert "ابحرم" not in para[0].text


def test_two_column_arabic_page_reads_right_column_first():
    # Each column reads "العمود الأول / سطر": the first word is the rightmost one
    right = [W("العمود", 400, y=10, block=1, line=1), W("الأول", 330, y=10, block=1, line=1),
             W("سطر", 400, y=40, block=1, line=2)]
    left = [W("العمود", 100, y=10, block=2, line=1), W("الثاني", 30, y=10, block=2, line=1),
            W("سطر", 100, y=40, block=2, line=2)]
    paras = build_paragraphs(left + right)
    assert [p.text for p in paras] == ["العمود الأول سطر", "العمود الثاني سطر"]


def test_two_column_english_page_reads_left_column_first_and_header_first():
    header = [W("Daily", 10, y=0, w=300, block=1)]
    col_l = [W("Left", 10, y=50, block=2), W("column", 10, y=80, block=2, line=2)]
    col_r = [W("Right", 300, y=50, block=3), W("column", 300, y=80, block=3, line=2)]
    paras = build_paragraphs(col_r + col_l + header)
    assert [p.text for p in paras] == ["Daily", "Left column", "Right column"]


def test_order_regions_top_to_bottom_without_columns():
    items = [Paragraph([], LTR, "b", (0, 100, 200, 20)), Paragraph([], LTR, "a", (0, 0, 200, 20))]
    assert [p.text for p in order_regions(items)] == ["a", "b"]


def test_hyphenated_english_word_is_rejoined_across_lines():
    paras = build_paragraphs([W("infor-", 10, y=0, line=1), W("mation", 10, y=30, line=2)])
    assert paras[0].text == "information"


def test_script_detection():
    assert script_of("صيدلية") == "arabic"
    assert script_of("Exit") == "latin"
    assert script_of("Exitخروج") == "mixed"
    assert script_of("2024/10/05") == "number"
    assert script_of("Привет") == "other"
    assert script_of("٣٠") == "number"          # Arabic-Indic digits are numbers, not letters


# ── Tesseract TSV and subprocess adapter ──────────────

TSV = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    "1\t1\t0\t0\t0\t0\t0\t0\t640\t480\t-1\t\n"
    "4\t1\t1\t1\t1\t0\t10\t10\t300\t30\t-1\t\n"
    "5\t1\t1\t1\t1\t1\t200\t10\t100\t30\t91.5\tالسعر\n"
    "5\t1\t1\t1\t1\t2\t100\t10\t60\t30\t88\t20\n"
    "5\t1\t1\t1\t1\t3\t10\t10\t80\t30\t95\tجنيه\n"
    "5\t1\t2\t1\t1\t1\t10\t100\t120\t30\t-1\tEXIT\n"
)


def test_parse_tsv_keeps_engine_confidence_and_never_invents_one():
    words = parse_tsv(TSV)
    assert [w.text for w in words] == ["السعر", "20", "جنيه", "EXIT"]
    assert words[0].confidence == 91.5
    assert words[3].confidence is None                 # Tesseract said -1: no value, not 0 or 100
    assert words[0].bbox == (200, 10, 100, 30)
    assert parse_tsv("") == [] and parse_tsv("garbage\n1\t2") == []


@pytest.fixture
def fake_tess(tmp_path, monkeypatch):
    tsv = tmp_path / "out.tsv"
    tsv.write_text(TSV, encoding="utf-8")
    args = tmp_path / "args.txt"
    monkeypatch.setenv("FAKE_TESS_TSV", str(tsv))
    monkeypatch.setenv("FAKE_TESS_ARGS", str(args))
    monkeypatch.delenv("FAKE_TESS_SLEEP", raising=False)
    monkeypatch.delenv("FAKE_TESS_LANGS", raising=False)
    engine = TesseractEngine(cmd="fake")
    monkeypatch.setattr(engine, "_exe", lambda: [sys.executable, os.path.join(HERE, "fake_tesseract.py")])
    return engine, args


def _img():
    return np.full((60, 200), 255, np.uint8)


def test_tesseract_adapter_runs_over_pipes_with_languages_and_psm(fake_tess):
    engine, args = fake_tess
    assert engine.available()
    assert engine.version() == "tesseract 5.3.0 (fake)"
    out = engine.recognize(_img(), psm=11)
    assert [w.text for w in out.words] == ["السعر", "20", "جنيه", "EXIT"]
    assert out.languages == ["ara", "eng"] and out.warnings == []
    used = args.read_text(encoding="utf-8")
    assert "stdin stdout -l ara+eng --psm 11" in used and used.strip().endswith("tsv")


def test_tesseract_missing_arabic_pack_is_reported(fake_tess, monkeypatch):
    engine, _ = fake_tess
    monkeypatch.setenv("FAKE_TESS_LANGS", "eng osd")
    out = engine.recognize(_img())
    assert out.languages == ["eng"] and out.warnings == ["missing_language:ara"]


def test_tesseract_without_language_data_is_unavailable(fake_tess, monkeypatch):
    engine, _ = fake_tess
    monkeypatch.setenv("FAKE_TESS_LANGS", "osd")
    assert not engine.available()
    with pytest.raises(OcrEngineError):
        engine.recognize(_img())


def test_tesseract_timeout_kills_the_process(fake_tess, monkeypatch):
    engine, _ = fake_tess
    engine.installed_languages()                        # cached before the slow mode is on
    monkeypatch.setenv("FAKE_TESS_SLEEP", "30")
    t0 = time.monotonic()
    with pytest.raises(OcrTimeout):
        engine.recognize(_img(), timeout=0.8)
    assert time.monotonic() - t0 < 6


def test_tesseract_cancel_kills_the_process_quickly(fake_tess, monkeypatch):
    engine, _ = fake_tess
    engine.installed_languages()
    monkeypatch.setenv("FAKE_TESS_SLEEP", "30")
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    t0 = time.monotonic()
    with pytest.raises(OcrCancelled):
        engine.recognize(_img(), cancel=cancel, timeout=20)
    assert time.monotonic() - t0 < 6


def test_tesseract_not_installed():
    engine = TesseractEngine(cmd=None)
    engine.cmd = None
    assert not engine.available()


# ── Image quality and preprocessing ───────────────────


def text_image(lines=("The quick brown fox jumps", "Pharmacy open until 10 pm"), size=(900, 1200), scale=1.6):
    img = np.full(size, 255, np.uint8)
    for i, line in enumerate(lines):
        cv2.putText(img, line, (60, 150 + i * 120), cv2.FONT_HERSHEY_SIMPLEX, scale, 0, 3)
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)


def test_quality_flags_dark_blurry_and_empty_frames():
    assert tp.assess_quality(text_image()).issues == []
    assert tp.assess_quality(text_image() // 4 + 160).issues == []      # faded but sharp: not "blurry"
    blank = np.full((480, 640, 3), 128, np.uint8)
    assert "no_text_visible" in tp.assess_quality(blank).issues
    assert "dark" in tp.assess_quality(text_image() // 8).issues
    assert "blurry" in tp.assess_quality(cv2.GaussianBlur(text_image(), (31, 31), 0)).issues


@pytest.mark.parametrize("angle", [-12, -5, 5, 12])
def test_skew_is_measured_and_corrected(angle):
    rotated = tp.rotate(cv2.cvtColor(text_image(), cv2.COLOR_BGR2GRAY), angle)
    q = tp.assess_quality(rotated)
    assert abs(q.skew_deg - angle) <= 1.0
    prepared = tp.prepare(rotated, "text", q)
    assert any(s.startswith("deskew") for s in prepared.steps) and prepared.geometric
    assert abs(tp.assess_quality(prepared.image).skew_deg) <= 1.0


def test_strong_tilt_is_reported_not_guessed():
    rotated = tp.rotate(cv2.cvtColor(text_image(), cv2.COLOR_BGR2GRAY), 40)
    q = tp.assess_quality(rotated)
    assert "tilted" in q.issues
    assert not any(s.startswith("deskew") for s in tp.prepare(rotated, "text", q).steps)


def test_small_text_is_upscaled_and_crop_maps_boxes_back():
    small = text_image(size=(900, 1200), scale=0.35)
    q = tp.assess_quality(small)
    prepared = tp.prepare(small, "text", q)
    assert "crop" in prepared.steps and any(s.startswith("upscale") for s in prepared.steps)
    x, y, w, h = prepared.to_original((0, 0, 100, 50))
    assert (x, y) == prepared.offset and w < 100        # scaled back down


def test_document_mode_flattens_a_page_photographed_at_an_angle():
    canvas = np.full((800, 1000), 40, np.uint8)
    page = np.array([[150, 120], [850, 80], [900, 720], [120, 700]], np.int32)
    cv2.fillPoly(canvas, [page], 235)
    cv2.putText(canvas, "Take one tablet", (260, 400), cv2.FONT_HERSHEY_SIMPLEX, 1.5, 0, 3)
    prepared = tp.prepare(canvas, "document")
    assert "perspective" in prepared.steps and prepared.to_original((0, 0, 1, 1)) is None


def test_alternatives_are_bounded():
    prepared = tp.prepare(text_image(), "text")
    q = tp.assess_quality(text_image())
    tried, names = set(), []
    while (alt := tp.alternative(prepared, q, tried)) is not None:
        names.append(alt[1]); tried.add(alt[1])
    assert sorted(names) == ["binarize", "rotate180"]


# ── OcrService (fake engine) ──────────────────────────


class FakeEngine:
    name = "fake"

    def __init__(self, outputs):
        self.outputs = list(outputs)      # one entry per recognize(): list of Words, or an exception
        self.calls = []

    def recognize(self, image, psm=3, cancel=None, timeout=None):
        self.calls.append(psm)
        out = self.outputs.pop(0) if self.outputs else []
        if isinstance(out, Exception):
            raise out
        return EngineOutput(out, ["ara", "eng"], [], 0.01)


def clear_frame():
    return text_image()


def sign_words(conf=92.0):
    return [W("صيدلية", 300, conf=conf), W("النور", 200, conf=conf), W("Pharmacy", 10, y=60, line=2, conf=conf)]


def test_result_is_structured_with_engine_confidence_and_timings():
    svc = OcrService(FakeEngine([sign_words()]))
    r = svc.read(clear_frame, "sign")
    assert r.has_text and r.error is None
    assert r.text == "صيدلية النور\nPharmacy" or r.paragraphs == ["صيدلية النور Pharmacy"]
    assert r.confidence == 92.0 and r.word_count == 3
    assert set(r.languages) == {"ar", "en"} and set(r.scripts) == {"arabic", "latin"}
    assert r.engine == "fake" and r.mode == "sign" and r.attempts == 1 and r.passes == 1
    for key in ("capture", "quality", "preprocess", "ocr", "layout", "total"):
        assert key in r.durations
    assert all(b.confidence == 92.0 and b.direction in ("rtl", "ltr") for b in r.blocks)
    assert svc.engine.calls == [11]                       # sign mode: sparse-text layout


def test_confidence_is_none_when_the_engine_gives_none():
    r = OcrService(FakeEngine([[W("EXIT", 10, conf=None), W("NOW", 60, conf=None)]])).read(clear_frame)
    assert r.has_text and r.confidence is None and "low_confidence" not in r.warnings


def test_no_text_asks_once_then_recaptures_once():
    hints, captures = [], []

    def capture():
        captures.append(1)
        return np.full((480, 640, 3), 128, np.uint8)

    svc = OcrService(FakeEngine([[], [], [], []]), sleep=lambda s: None)
    r = svc.read(capture, on_hint=hints.append)
    assert not r.has_text and r.error is None
    assert len(captures) == Config.OCR_MAX_CAPTURES == 2 and r.attempts == 2
    assert hints == ["closer"]                            # one short hint, no loop
    assert len(svc.engine.calls) <= Config.OCR_MAX_CAPTURES * Config.OCR_MAX_PASSES


def test_dark_frame_hint_is_specific():
    hints = []
    svc = OcrService(FakeEngine([[], [], [], []]), sleep=lambda s: None)
    r = svc.read(lambda: text_image() // 8, on_hint=hints.append)
    assert hints == ["dark"] and "dark" in r.quality["issues"]


def test_weak_first_pass_tries_one_alternative_and_keeps_the_better():
    weak = [W("Ph4rm", 10, conf=35.0), W("acy", 80, conf=30.0)]
    good = sign_words(conf=90.0)
    svc = OcrService(FakeEngine([weak, good]))
    r = svc.read(clear_frame, "text")
    assert r.passes == 2 and r.confidence == 90.0 and r.steps[-1] in ("rotate180", "binarize")


def test_low_confidence_text_is_flagged_not_presented_as_certain():
    words = [W(t, 10 + 90 * i, conf=c) for i, (t, c) in
             enumerate([("Take", 55), ("two", 45), ("tablets", 50), ("daily", 58), ("after", 52)])]
    svc = OcrService(FakeEngine([words, words]))
    r = svc.read(clear_frame, on_hint=lambda k: None)
    assert r.has_text and r.uncertain and r.important
    assert "low_confidence" in r.warnings and "important_content" in r.warnings


def test_a_few_unreliable_words_are_dropped_instead_of_read_out():
    junk = [W("lI1", 10, conf=33.0), W("~=", 60, conf=25.0)]
    svc = OcrService(FakeEngine([junk, junk, junk, junk]), sleep=lambda s: None)
    r = svc.read(clear_frame, on_hint=lambda k: None)
    assert not r.has_text


def test_noise_words_below_min_confidence_are_dropped():
    words = sign_words() + [W("|", 500, conf=10.0), W("—", 520, conf=40.0)]
    r = OcrService(FakeEngine([words])).read(clear_frame)
    assert "|" not in r.text and "—" not in r.text


def test_camera_failure_and_cancellation():
    r = OcrService(FakeEngine([])).read(lambda: None)
    assert r.error == CAMERA and not r.has_text
    cancel = threading.Event(); cancel.set()
    r = OcrService(FakeEngine([sign_words()])).read(clear_frame, cancel=cancel)
    assert r.error == CANCELLED


def test_engine_cancel_timeout_and_error_are_reported_safely():
    assert OcrService(FakeEngine([OcrCancelled()])).read(clear_frame).error == CANCELLED
    assert OcrService(FakeEngine([OcrTimeout()])).read(clear_frame).error == TIMEOUT
    assert OcrService(FakeEngine([OcrEngineError("boom")])).read(clear_frame).error == ENGINE


def test_log_form_never_contains_the_text():
    r = OcrService(FakeEngine([sign_words()])).read(clear_frame)
    assert "صيدلية" not in r.log_summary()
    d = r.to_dict(include_text=False)
    assert "صيدلية" not in str(d) and "Pharmacy" not in str(d)


def test_important_content_detection():
    assert is_important("Paracetamol 500 mg, take twice daily")
    assert is_important("الجرعة: قرص مرتين يوميا")
    assert is_important("تحذير: خطر")
    assert not is_important("Welcome to Cairo")


# ── Capture adapter ───────────────────────────────────


class Source:
    def __init__(self, still=None, frames=()):
        self.still, self.frames, self.still_calls = still, list(frames), 0

    def get_frame_with_time(self):
        if self.frames:
            return self.frames.pop(0)
        return np.zeros((10, 10, 3), np.uint8), time.monotonic()


def test_capture_prefers_snapshot_then_still():
    snap = np.ones((5, 5, 3), np.uint8)
    assert capture_still(Source(), snapshot_provider=lambda: snap) is snap
    still = np.full((1296, 2304, 3), 7, np.uint8)
    src = Source()
    src.capture_still = lambda timeout, max_side: still
    assert capture_still(src) is still


def test_capture_never_returns_a_stale_buffered_frame():
    stale = (np.full((10, 10, 3), 1, np.uint8), time.monotonic() - 5)
    frame = capture_still(Source(frames=[stale]), timeout=1)
    assert frame is not None and frame[0, 0, 0] == 0      # the next, fresh frame
    old_only = type("S", (), {"get_frame_with_time": lambda self: stale})()
    assert capture_still(old_only, timeout=0.2) is None


# ── Real Tesseract (only where installed) ─────────────


@pytest.mark.skipif(not TesseractEngine().available(), reason="Tesseract with eng data not installed")
def test_real_tesseract_reads_clear_english():
    r = OcrService(TesseractEngine()).read(lambda: text_image(("PHARMACY", "OPEN UNTIL 10 PM")), "sign")
    assert r.has_text and "PHARMACY" in r.text.upper()
    assert r.confidence is not None and 0 <= r.confidence <= 100


# ── Evaluation metrics (tools/ocr_bench.py) ───────────


def test_cer_and_wer():
    from basira.tools.ocr_bench import edit_distance, error_rates, language_of
    assert edit_distance("kitten", "sitting") == 3
    assert error_rates("Exit here", "Exit here") == (0.0, 0.0)
    cer, wer = error_rates("Exit here", "Exlt here")
    assert round(cer, 3) == round(1 / 9, 3) and wer == 0.5
    assert error_rates("صيدلية النور", "صيدليه النور")[0] > 0                      # strict by default
    assert error_rates("صيدلية النور", "صيدليه النور", arabic_letters=True) == (0.0, 0.0)
    assert error_rates("مَرحبا", "مرحبا") == (0.0, 0.0)                            # diacritics ignored
    assert language_of("data/ar_sign_01.jpg") == "ar" and language_of("en_x.png") == "en"
    assert language_of("mixed_menu.jpg") == "mixed" and language_of("photo.jpg") == "other"
