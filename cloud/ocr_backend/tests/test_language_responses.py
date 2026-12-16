"""Model answers for Arabic, English, mixed and handwritten text, and the cases that must never be
spoken as a confident reading. All answers here are hand-written stand-ins for the model: no
real OpenAI request is made (no key, no network)."""

import json

import pytest

from basira_cloud_ocr.vision import INSTRUCTIONS, MAX_TEXT_CHARS, VisionError, validate_output


def answer(status="completed", lines=(), uncertain=False):
    return json.dumps({"status": status, "uncertain": uncertain,
                       "lines": [{"text": t, "language": l} for t, l in lines]})


def test_arabic_only():
    out = validate_output(answer(lines=(("صيدلية النور", "ar"), ("مفتوح ٢٤ ساعة", "ar"))))
    assert out["language"] == "ar" and [l["language"] for l in out["lines"]] == ["ar", "ar"]
    assert out["text"] == "صيدلية النور\nمفتوح ٢٤ ساعة" and out["uncertain"] is False


def test_english_only_keeps_numbers_and_punctuation():
    out = validate_output(answer(lines=(("Open 9:00-17:00, Mon.-Fri.", "en"), ("Tel: +20 100 123 4567", "en"))))
    assert out["text"] == "Open 9:00-17:00, Mon.-Fri.\nTel: +20 100 123 4567" and out["language"] == "en"


def test_mixed_line_is_kept_whole_and_marked_for_splitting_on_the_glasses():
    out = validate_output(answer(lines=(("مخرج Exit", "ar"),)))
    assert out["lines"] == [{"text": "مخرج Exit", "language": "unknown"}]     # the Pi splits by script
    assert out["language"] == "mixed"


def test_the_models_language_label_is_not_trusted():
    out = validate_output(answer(lines=(("مرحبا", "en"), ("Hello", "ar"))))
    assert [l["language"] for l in out["lines"]] == ["ar", "en"]


@pytest.mark.parametrize("lines,status,uncertain", [
    ((("Dear Sara, the meeting is at 5", "en"),), "completed", False),             # neat handwriting
    ((("Buy milk, [?] and bread", "en"),), "partial", True),                       # one word unreadable
    ((("اشتري خبز و [?]", "ar"),), "partial", True),                               # Arabic handwriting
    ((("[?] [?] [?]", "unknown"),), "partial", True),                              # nearly nothing legible
])
def test_handwritten_answers(lines, status, uncertain):
    out = validate_output(answer(status, lines, uncertain=False))
    assert out["status"] == status and out["uncertain"] is uncertain
    assert out["text"] == "\n".join(t for t, _ in lines), "the text is never corrected or completed"


def test_handwriting_that_cannot_be_read_is_not_spoken():
    out = validate_output(answer("unreadable", (("scribble", "en"),)))
    assert out["status"] == "unreadable" and out["lines"] == [] and out["uncertain"] is True


def test_no_text():
    out = validate_output(answer("no_text"))
    assert out == {"status": "no_text", "text": "", "language": "unknown", "lines": [], "uncertain": False}


def test_whitespace_only_lines_mean_no_text():
    out = validate_output(answer("completed", (("   ", "en"), ("​", "en"))))
    assert out["status"] == "no_text" and out["lines"] == []


def test_overlong_text_is_cut_and_marked_uncertain():
    line = "word " * 200
    out = validate_output(answer(lines=tuple((line, "en") for _ in range(20))))
    assert len(out["text"]) <= MAX_TEXT_CHARS + len(out["lines"]) and out["uncertain"] is True


@pytest.mark.parametrize("raw", [None, "", "{", '{"status": "completed", "lines": null, "uncertain": false}',
                                 '{"status": "completed", "lines": ["text"], "uncertain": false}',
                                 '{"status": 1, "lines": [], "uncertain": false}'])
def test_more_malformed_answers_are_refused(raw):
    with pytest.raises(VisionError) as err:
        validate_output(raw)
    assert err.value.http_status == 502 and err.value.code == "malformed_model_output"


def test_instructions_cover_handwriting_and_mixed_text():
    assert "handwritten" in INSTRUCTIONS and "mixed-language" in INSTRUCTIONS
    assert "never a guess" in INSTRUCTIONS
