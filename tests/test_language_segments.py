"""Recognised text is split into Arabic and English spans, each read by its own Piper voice
(speech/language_segments.py; audit GAP-OCR-01). Nothing is dropped, reordered or translated."""

import re

import pytest

from basira.speech.language_segments import cut_at_word, segment_by_script


def joined(spans):
    return re.sub(r"\s+", " ", " ".join(t for t, _ in spans)).strip()


@pytest.mark.parametrize("text", [
    "صيدلية النور", "مخرج الطوارئ ٢٤ ساعة", "السعر: ٥٠ جنيهاً.",
])
def test_arabic_only_is_one_arabic_span(text):
    assert segment_by_script(text) == [(text, "ar")]


@pytest.mark.parametrize("text", [
    "EXIT", "Open 9:00 - 17:00, Mon-Fri.", "Room 12 (second floor)", "Café Müller",
])
def test_english_only_is_one_english_span(text):
    assert segment_by_script(text) == [(text, "en")]


def test_mixed_line_is_split_in_reading_order():
    assert segment_by_script("مخرج Exit") == [("مخرج", "ar"), ("Exit", "en")]
    assert segment_by_script("Exit مخرج") == [("Exit", "en"), ("مخرج", "ar")]
    assert segment_by_script("صيدلية Pharmacy النور") == [("صيدلية", "ar"), ("Pharmacy", "en"), ("النور", "ar")]


def test_numbers_stay_with_the_words_before_them():
    assert segment_by_script("Room 12 غرفة") == [("Room 12", "en"), ("غرفة", "ar")]
    assert segment_by_script("السعر 50 EGP") == [("السعر 50", "ar"), ("EGP", "en")]


def test_arabic_indic_digits_are_never_given_to_the_english_voice():
    spans = segment_by_script("Floor ٣")
    assert ("٣", "ar") in spans or any("٣" in t and lang == "ar" for t, lang in spans)


def test_punctuation_is_kept_and_attached():
    spans = segment_by_script("Exit (مخرج)!")
    assert spans == [("Exit", "en"), ("(مخرج)!", "ar")]
    assert joined(spans) == "Exit (مخرج)!"


def test_nothing_is_lost():
    for text in ["Tel: 0100 123 4567 للحجز", "«مرحبا» Welcome!", "50% خصم Sale", "A-1 / ب-٢",
                 "Dr. Ahmed د. أحمد", "مكتب [?] Office", "Wi-Fi: Basira_2026 كلمة المرور"]:
        spans = segment_by_script(text)
        assert joined(spans).replace(" ", "") == text.replace(" ", ""), text
        assert all(lang in ("ar", "en") for _, lang in spans)


def test_unreadable_mark_stays_in_place():
    spans = segment_by_script("مكتب [?] Office")
    assert joined(spans) == "مكتب [?] Office"


def test_no_letters_uses_the_fallback_language():
    assert segment_by_script("12:30", fallback="ar") == [("12:30", "ar")]
    assert segment_by_script("50%") == [("50%", "en")]


def test_empty_and_blank():
    assert segment_by_script("") == [] and segment_by_script("   ") == []


def test_harakat_stay_with_their_letters():
    text = "مُسْتَشْفَى Hospital"
    assert segment_by_script(text) == [("مُسْتَشْفَى", "ar"), ("Hospital", "en")]


def test_cut_at_word_never_speaks_a_fragment():
    assert cut_at_word("Line number 0", 100) == ("Line number 0", False)
    assert cut_at_word("Line number 0 of a long page", 15) == ("Line number 0", True)   # mid-word "o|f"
    assert cut_at_word("Line number 0 of a long page", 16) == ("Line number 0 of", True)  # at a space
    assert cut_at_word("Line number 0", 2) == ("", True)
    assert cut_at_word("https://example.com/very/long", 10, allow_partial_word=True) == ("https://ex", True)
    assert cut_at_word("one two", 3) == ("one", True), "the budget ends exactly at a space"


def test_cloud_reading_refuses_more_photos_than_the_backend_takes(monkeypatch):
    """GAP-OCR-05: the backend refuses more than 3 images; the Pi now refuses to start that way."""
    from basira.config import Config
    monkeypatch.setattr(Config, "OCR_PROVIDER", "mobile_cloud")
    monkeypatch.setattr(Config, "OCR_CAPTURE_COUNT", 4)
    monkeypatch.setattr(Config, "OCR_CAPTURE_INTERVAL_MS", 300)
    assert any("OCR_CAPTURE_COUNT must be 1..3" in p for p in Config.validate())
    monkeypatch.setattr(Config, "OCR_CAPTURE_COUNT", 3)
    assert not any("OCR_CAPTURE_COUNT" in p for p in Config.validate())
