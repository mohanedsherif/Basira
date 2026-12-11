"""Face recognition with the real YuNet/SFace models, and OCR line handling and real reading."""

import cv2
import numpy as np
import pytest

from basira.config import Config
from basira.perception.face_recognizer import FaceRecognizer
from basira.perception.ocr_reader import OCR_MODEL_FILES, OcrLine, OcrReader


@pytest.fixture(scope="module")
def zidane():
    from ultralytics.utils import ASSETS
    return cv2.imread(str(ASSETS / "zidane.jpg"))


@pytest.fixture
def recognizer(tmp_path):
    r = FaceRecognizer(database_dir=tmp_path)
    if not r.available:
        pytest.skip(r.unavailable_reason)
    return r


def people(recognizer, image):
    """The photo twice, each with the other person's face painted out."""
    recognizer._detector.setInputSize((image.shape[1], image.shape[0]))
    _, faces = recognizer._detector.detect(image)
    first, second = sorted(faces, key=lambda f: -f[2] * f[3])[:2]
    views = []
    for hidden in (second, first):
        view = image.copy()
        x, y, w, h = hidden[:4].astype(int)
        view[max(0, y - 20):y + h + 20, max(0, x - 20):x + w + 20] = 0
        views.append(view)
    return views


def test_missing_models_are_reported_not_fatal(tmp_path):
    r = FaceRecognizer(detector_path=tmp_path / "a", recognizer_path=tmp_path / "b", database_dir=tmp_path)
    assert not r.available and "Missing model" in r.unavailable_reason
    assert r.recognise(np.zeros((50, 50, 3), np.uint8)) == (None, None)


def test_face_found_in_a_photo(recognizer, zidane):
    assert recognizer.find_largest_face(zidane) is not None


def test_no_face_in_a_blank_image(recognizer):
    assert recognizer.find_largest_face(np.full((200, 200, 3), 128, np.uint8)) is None


def test_enrolled_person_is_recognised(recognizer, zidane):
    first, _ = people(recognizer, zidane)
    recognizer.save_enrollment("Ahmed", "أحمد", [recognizer.embedding(first)])
    match, aligned = recognizer.recognise(first)
    assert match.name_en == "Ahmed" and match.name_ar == "أحمد" and aligned.shape[:2] == (112, 112)


def test_recognised_after_lighting_change(recognizer, zidane):
    first, _ = people(recognizer, zidane)
    recognizer.save_enrollment("Ahmed", "أحمد", [recognizer.embedding(first)])
    assert recognizer.recognise(cv2.convertScaleAbs(first, alpha=0.7, beta=10))[0] is not None


def test_a_different_person_is_not_named(recognizer, zidane):
    first, second = people(recognizer, zidane)
    recognizer.save_enrollment("Ahmed", "أحمد", [recognizer.embedding(first)])
    match, aligned = recognizer.recognise(second)
    assert aligned is not None and match is None, "unknown faces must stay anonymous"


def test_nobody_enrolled_means_no_match(recognizer, zidane):
    assert recognizer.recognise(zidane)[0] is None


def test_only_embeddings_are_stored(recognizer, zidane, tmp_path):
    first, _ = people(recognizer, zidane)
    path = recognizer.save_enrollment("Ahmed", "أحمد", [recognizer.embedding(first)])
    with np.load(path, allow_pickle=False) as data:
        assert set(data.files) == {"name_en", "name_ar", "embedding"}
        assert data["embedding"].shape == (1, 128)


def test_enrollment_survives_a_restart(recognizer, zidane, tmp_path):
    first, _ = people(recognizer, zidane)
    recognizer.save_enrollment("Ahmed", "أحمد", [recognizer.embedding(first)])
    fresh = FaceRecognizer(database_dir=tmp_path)
    assert fresh.recognise(first)[0].name_en == "Ahmed"


def test_two_names_reducing_to_one_filename_stay_separate(recognizer, zidane):
    """Regression: 'Ali A' would overwrite 'Ali_A', and every Arabic-only name was 'person'."""
    first, second = people(recognizer, zidane)
    a = recognizer.save_enrollment("Ali A", "علي", [recognizer.embedding(first)])
    b = recognizer.save_enrollment("Ali_A", "علي", [recognizer.embedding(second)])
    assert a != b and a.exists() and b.exists()


def test_re_enrolling_the_same_person_replaces_them(recognizer, zidane):
    first, _ = people(recognizer, zidane)
    a = recognizer.save_enrollment("Ahmed", "أحمد", [recognizer.embedding(first)])
    b = recognizer.save_enrollment("Ahmed", "أحمد", [recognizer.embedding(first)])
    assert a == b


def test_corrupt_enrollment_is_skipped(recognizer, tmp_path):
    (tmp_path / "bad.npz").write_bytes(b"not a zip")
    recognizer.reload_database()
    assert recognizer._people == []


def test_wrong_embedding_size_is_refused(recognizer):
    with pytest.raises(ValueError):
        recognizer.save_enrollment("X", "X", [np.zeros(64)])


def test_upper_body_crop():
    frame = np.zeros((100, 100, 3), np.uint8)
    assert FaceRecognizer.upper_person_region(frame, 10, 0, 50, 100).shape[0] == 65
    assert FaceRecognizer.upper_person_region(frame, 50, 50, 50, 50) is None


def box(x, y, w=40, h=20):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def test_lines_are_grouped_top_to_bottom():
    words = [(box(10, 100), "second", 0.9), (box(10, 10), "first", 0.9)]
    assert [l.text for l in OcrReader._lines(words)] == ["first", "second"]


def test_english_reads_left_to_right():
    words = [(box(100, 10), "world", 0.9), (box(10, 12), "hello", 0.9)]
    assert OcrReader._lines(words) == [OcrLine("hello world", "en")]


def test_arabic_reads_right_to_left():
    words = [(box(10, 10), "بك", 0.9), (box(100, 12), "مرحبا", 0.9)]
    assert OcrReader._lines(words) == [OcrLine("مرحبا بك", "ar")]


def test_no_words_no_lines():
    assert OcrReader._lines([]) == []


class FakeEasyOcr:
    def readtext(self, image, detail=1, paragraph=False):
        return [(box(10, 10), "EXIT", 0.9), (box(10, 60), "blurry", 0.1), (box(10, 90), "  ", 0.9)]


def test_low_confidence_and_empty_words_are_dropped():
    reader = OcrReader()
    reader._reader = FakeEasyOcr()
    assert reader.read(np.zeros((100, 100, 3), np.uint8)) == [OcrLine("EXIT", "en")]


def test_preprocessing_handles_blank_images():
    assert OcrReader._prepare(np.zeros((60, 60, 3), np.uint8)).shape == (60, 60)


def render(text, size=(220, 900)):
    image = np.full((*size, 3), 255, np.uint8)
    cv2.putText(image, text, (20, 130), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (0, 0, 0), 5, cv2.LINE_AA)
    return image


class FakeEasyOcrPackage:
    """Stands in for the easyocr package: records how Reader is built, never touches the network."""
    def __init__(self, error=None):
        self.calls, self.error = [], error
        fake = self

        class Reader:
            def __init__(self, *args, **kwargs):
                fake.calls.append(kwargs)
                if fake.error:
                    raise fake.error
        self.Reader = Reader


def test_ocr_never_downloads_missing_weights(monkeypatch, tmp_path):
    """Offline-first: with no deployed weights OCR fails with a clear message, before EasyOCR
    (which would download them) is even constructed."""
    import sys
    fake = FakeEasyOcrPackage()
    monkeypatch.setitem(sys.modules, "easyocr", fake)
    monkeypatch.setattr(Config, "MODELS_DIR", tmp_path)
    with pytest.raises(RuntimeError, match=r"OCR models missing .*craft_mlt_25k\.pth, arabic\.pth.*never downloads"):
        OcrReader()._load()
    assert fake.calls == []
    assert not (tmp_path / "easyocr").exists()           # no empty download folder created


def test_ocr_with_one_weight_missing_names_it(monkeypatch, tmp_path):
    import sys
    fake = FakeEasyOcrPackage()
    monkeypatch.setitem(sys.modules, "easyocr", fake)
    monkeypatch.setattr(Config, "MODELS_DIR", tmp_path)
    (tmp_path / "easyocr").mkdir()
    (tmp_path / "easyocr" / "craft_mlt_25k.pth").write_bytes(b"x")
    with pytest.raises(RuntimeError, match=r"missing .*: arabic\.pth\."):
        OcrReader()._load()
    assert fake.calls == []


def test_ocr_loads_deployed_weights_with_downloads_disabled(monkeypatch, tmp_path):
    import sys
    fake = FakeEasyOcrPackage()
    monkeypatch.setitem(sys.modules, "easyocr", fake)
    monkeypatch.setattr(Config, "MODELS_DIR", tmp_path)
    (tmp_path / "easyocr").mkdir()
    for name in OCR_MODEL_FILES:
        (tmp_path / "easyocr" / name).write_bytes(b"x")
    OcrReader()._load()
    assert fake.calls == [{"gpu": False, "verbose": False, "download_enabled": False,
                           "model_storage_directory": str(tmp_path / "easyocr")}]


def test_ocr_rejected_weights_are_a_clear_error(monkeypatch, tmp_path):
    """EasyOCR refuses a damaged file with downloads disabled (FileNotFoundError: MD5 mismatch)."""
    import sys
    fake = FakeEasyOcrPackage(FileNotFoundError("MD5 mismatch for arabic.pth and downloads disabled"))
    monkeypatch.setitem(sys.modules, "easyocr", fake)
    monkeypatch.setattr(Config, "MODELS_DIR", tmp_path)
    (tmp_path / "easyocr").mkdir()
    for name in OCR_MODEL_FILES:
        (tmp_path / "easyocr" / name).write_bytes(b"x")
    reader = OcrReader()
    with pytest.raises(RuntimeError, match="unusable: MD5 mismatch"):
        reader._load()
    assert reader._reader is None


@pytest.fixture(scope="module")
def easyocr_reader():
    pytest.importorskip("easyocr")
    # The deployed weights (build_release.py ships them in the full edition). Without them
    # easyocr.Reader downloads from the internet, which an offline test run must never do.
    model_dir = Config.MODELS_DIR / "easyocr"
    missing = [n for n in OCR_MODEL_FILES if not (model_dir / n).is_file()]
    if missing:
        pytest.skip(f"EasyOCR models not deployed in {model_dir} ({', '.join(missing)}); not downloading")
    reader = OcrReader()
    try:
        reader._load()
    except Exception as e:
        pytest.skip(f"EasyOCR models unavailable: {e}")
    return reader


def test_easyocr_reads_english_for_real(easyocr_reader):
    text = " ".join(l.text for l in easyocr_reader.read(render("EMERGENCY EXIT")))
    assert "EXIT" in text.upper()


def test_easyocr_blank_page_has_no_text(easyocr_reader):
    assert easyocr_reader.read(np.full((300, 600, 3), 255, np.uint8)) == []
