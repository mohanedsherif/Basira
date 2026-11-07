"""Colour naming, the banknote heuristic, and modules that must import without hardware."""

import importlib

import cv2
import numpy as np
import pytest

from basira.perception.color_detector import get_dominant_color
from basira.perception.currency_detector import detect_currency, estimate_denomination


@pytest.mark.parametrize("bgr,name", [
    ((0, 0, 255), "red"), ((0, 255, 0), "green"), ((255, 0, 0), "blue"),
    ((0, 255, 255), "yellow"), ((255, 255, 255), "white"), ((0, 0, 0), "black"), ((128, 128, 128), "gray"),
])
def test_dominant_color(bgr, name):
    frame = np.full((100, 100, 3), bgr, np.uint8)
    assert get_dominant_color(frame, 10, 10, 90, 90)[0] == name


def test_color_of_empty_box():
    assert get_dominant_color(np.zeros((10, 10, 3), np.uint8), 5, 5, 5, 5) == (None, None)


def banknote_like():
    frame = np.full((400, 600, 3), 30, np.uint8)
    note = np.full((120, 260, 3), (60, 170, 60), np.uint8)
    rng = np.random.default_rng(0)
    for _ in range(300):
        x, y = rng.integers(0, 250), rng.integers(0, 110)
        cv2.line(note, (int(x), int(y)), (int(x) + 6, int(y) + 3), (30, 90, 30), 1)
    frame[140:260, 170:430] = note
    return frame


def test_currency_heuristic_on_a_note_shaped_patch():
    assert detect_currency(banknote_like(), 170, 140, 430, 260)


def test_currency_rejects_wrong_shape():
    assert not detect_currency(banknote_like(), 170, 0, 300, 400)


def test_currency_never_claims_a_value():
    en, ar = estimate_denomination(banknote_like(), 170, 140, 430, 260)
    assert "Banknote" in en and not any(c.isdigit() for c in en)


@pytest.mark.parametrize("module", [
    "basira.app", "basira.tools.calibrate", "basira.tools.register_face", "basira.control.display", "basira.control.headless",
    "basira.camera.sources", "basira.control.buttons", "basira.api.server", "basira.services.sos",
])
def test_modules_import_without_hardware(module):
    importlib.import_module(module)


def test_emotion_model_absent_is_quiet(monkeypatch, tmp_path):
    from basira.config import Config
    from basira.perception import emotion_detector
    monkeypatch.setattr(Config, "EMOTION_MODEL_PATH", str(tmp_path / "none.tflite"))
    monkeypatch.setattr(emotion_detector, "_interpreter", None)
    monkeypatch.setattr(emotion_detector, "_model_missing", False)
    assert emotion_detector.detect_emotion_from_face(np.zeros((48, 48, 3), np.uint8)) == (None, None)
