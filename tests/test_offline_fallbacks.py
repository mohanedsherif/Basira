"""
Ollama unavailable: describe / who is this / read keep working from offline vision
(YOLO boxes, depth, face recognition, OCR) through the real Assistant worker — and
the vision LLM path is unchanged when Ollama answers. Camera, YOLO, faces and the LLM are fakes.
"""

import json
from collections import namedtuple

import numpy as np
import pytest
import requests

from basira.config import Config
from basira.speech.phrases import ASSISTANT_PHRASES

Match = namedtuple("Match", "name score box dir_en dir_ar")


class Voice:
    def __init__(self):
        self.said = []       # (en, ar)

    def say(self, en, ar=None, priority="medium"):
        self.said.append((en, ar))

    say_text = say

    def say_raw(self, text, voice, priority="high"):
        self.said.append((text, None))

    def speak(self, text, voice, slow=False, local_only=False, priority="high"):
        from basira.speech.tts import Utterance
        self.said.append((text, None))
        utt = Utterance(text, voice, slow, local_only)
        utt.finish("played")
        return utt

    @staticmethod
    def local_tts_available():
        return True

    def wait_until_idle(self, timeout=10):
        return True

    def cancel(self, utt):
        pass

    def en(self):
        return [en for en, _ar in self.said]


class OfflineLLM:
    calls = 0

    def chat(self, prompt, frame=None, json_out=True):
        OfflineLLM.calls += 1
        raise requests.ConnectionError("connection refused")


class OnlineLLM:
    def __init__(self, en="A kitchen with a table.", ar="مطبخ فيه ترابيزة."):
        self.reply, self.prompts = json.dumps({"en": en, "ar": ar}), []

    def chat(self, prompt, frame=None, json_out=True):
        self.prompts.append(prompt)
        return self.reply if json_out else "EXIT"


class Detector:
    def __init__(self, boxes=(), obstacles=None):
        self.boxes, self.obstacles = list(boxes), obstacles

    def get_boxes(self):
        return list(self.boxes)

    def get_obstacles(self):
        return self.obstacles


class Faces:
    def __init__(self, matches):
        self.matches = matches

    def identify(self, frame):
        return self.matches


class Stream:
    def get_frame(self):
        return np.zeros((480, 640, 3), np.uint8)


def box(label, direction="ahead", dist=None):
    return {"label": label, "direction": direction, "dist": dist, "coords": (0, 0, 10, 10)}


@pytest.fixture
def make(monkeypatch):
    from basira.assistant.assistant import Assistant
    monkeypatch.setattr(Config, "MEMORY_ENABLED", False)

    def build(llm=None, detector=None, faces=None):
        a = Assistant(Stream(), detector, Voice())
        a.llm = llm or OfflineLLM()
        a.faces = faces
        return a
    return build


def phrase(key):
    return ASSISTANT_PHRASES[key][0]


# ── Describe ──────────────────────────────────────────

def test_describe_offline_uses_yolo_with_directions_and_hazards(make):
    det = Detector([box("car", "on your left", 4.0), box("chair"), box("chair")], obstacles=(5.0, 9.0, 9.0))
    a = make(detector=det)
    a._do_describe()
    assert a.voice.en() == [
        phrase("offline_basic"),
        "I can see a car on your left and two chairs ahead. Careful: car on your left, about 4 meters.",
    ]
    assert a.voice.said[1][1] == "شايف عربية على يسارك وكرسيين قدامك. خلي بالك: عربية على يسارك، حوالي 4 متر."
    assert phrase("offline") not in a.voice.en()               # not the dead-end "not available"


def test_describe_offline_with_nothing_recognised_is_honest(make):
    a = make(detector=Detector([]))
    a._do_describe()
    assert "doesn't mean the way is clear" in a.voice.en()[1]


def test_describe_offline_without_a_detector(make):
    a = make(detector=None)
    a._do_describe()
    assert a.voice.en()[0] == phrase("offline_basic") and "don't recognise" in a.voice.en()[1]


def test_describe_online_is_unchanged(make):
    llm = OnlineLLM()
    a = make(llm=llm, detector=Detector([box("car")]))
    a._do_describe()
    assert a.voice.said == [("A kitchen with a table.", "مطبخ فيه ترابيزة.")] and len(llm.prompts) == 1


# ── Who is this ───────────────────────────────────────

def test_identify_offline_names_known_and_counts_unknown(make):
    matches = [Match("Ahmed", 0.8, None, "ahead", "قدامك"),
               Match(None, 0.1, None, "on your left", "على يسارك"),
               Match(None, 0.2, None, "on your right", "على يمينك")]
    a = make(faces=Faces(matches))
    a._do_identify()
    assert a.voice.en() == [
        "Ahmed ahead",
        "Two people I don't recognise: one on your left and one on your right.",
        phrase("face_hint"),
    ]
    assert a.voice.said[1][1] == "شخصين مش عارفهم: واحد على يسارك وواحد على يمينك."


def test_identify_offline_never_invents_a_name(make):
    a = make(faces=Faces([Match(None, 0.3, None, "ahead", "قدامك")]))
    a._do_identify()
    assert a.voice.en()[0] == "One person I don't recognise, ahead."
    assert a.voice.said[0][1] == "في شخص مش عارفه قدامك."


def test_identify_offline_no_face_but_yolo_sees_people(make):
    a = make(faces=Faces([]), detector=Detector([box("person"), box("person", "on your left")]))
    a._do_identify()
    assert a.voice.en() == ["I can see two people, but I can't see their faces clearly."]


def test_identify_offline_nobody_there(make):
    a = make(faces=Faces([]), detector=Detector([box("chair")]))
    a._do_identify()
    assert a.voice.en() == [phrase("no_face")]


def test_identify_offline_without_face_recognition_installed(make):
    a = make(faces=None, detector=Detector([box("person")]))
    a._do_identify()
    assert a.voice.en() == ["Face recognition is not installed",
                            "I can see a person, but I can't see their face clearly."]


def test_identify_known_only_never_calls_the_llm(make):
    OfflineLLM.calls = 0
    a = make(faces=Faces([Match("Sara", 0.9, None, "ahead", "قدامك")]))
    a._do_identify()
    assert a.voice.en() == ["Sara ahead"] and OfflineLLM.calls == 0


def test_identify_online_still_describes_unknown_people(make):
    llm = OnlineLLM("A man in a blue shirt.", "راجل لابس قميص أزرق.")
    a = make(llm=llm, faces=Faces([Match(None, 0.1, None, "ahead", "قدامك")]))
    a._do_identify()
    assert a.voice.en() == ["A man in a blue shirt.", phrase("face_hint")]


# ── Read ──────────────────────────────────────────────

def test_read_without_ocr_and_offline_says_unavailable_never_guesses(make):
    a = make()
    assert a.ocr is None
    a._do_read()
    assert a.voice.en() == [phrase("ocr_unavailable")]


def test_read_prefers_the_offline_ocr_engine_over_the_llm(make):
    from basira.vision.ocr_engines import EngineOutput
    from basira.vision.ocr_service import OcrService
    from basira.vision.text_layout import Word

    class Engine:
        name = "fake"

        def recognize(self, image, psm=3, cancel=None, timeout=None):
            return EngineOutput([Word("EXIT", (100, 100, 300, 80), 95.0, 1, 1, 1)], ["eng"], [], 0.01)

    OfflineLLM.calls = 0
    a = make()
    a.ocr = OcrService(Engine(), sleep=lambda s: None)
    img = np.full((900, 1200, 3), 255, np.uint8)
    import cv2
    cv2.putText(img, "EXIT", (100, 300), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    a.streamer = type("S", (), {"get_frame": lambda s: img,
                                "get_frame_with_time": lambda s: (img.copy(), __import__("time").monotonic())})()
    a._do_read()
    assert a.reading.result is not None and a.reading.result.text == "EXIT"
    assert a.reading.finished.wait(3) and ("EXIT", None) in a.voice.said      # spoken from OCR
    assert OfflineLLM.calls == 0


def test_read_with_llm_online_is_unchanged(make):
    a = make(llm=OnlineLLM())
    a._do_read()
    assert a.voice.en() == ["EXIT"]


# ── Ask still says the assistant is offline ───────────

def test_ask_offline_still_reports_unavailable(make):
    a = make()
    a.start()
    try:
        a.ask("what time is it")
        import time
        deadline = time.monotonic() + 3
        while phrase("offline") not in a.voice.en() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert phrase("offline") in a.voice.en()
    finally:
        a.stop()
