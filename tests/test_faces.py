import numpy as np
import pytest

from basira.assistant import assistant as A
from basira.assistant.commands import match_face_command, route_command
from basira.speech.phrases import ASSISTANT_PHRASES
from basira.vision.faces import FaceWatcher, Match
from basira.voice_command.module import parse_utterance

# ── Command parsing ──

@pytest.mark.parametrize("text, expected", [
    ("remember this is Ahmed", ("remember", "Ahmed")),
    ("Please save this person as Mona Ali.", ("remember", "Mona Ali")),
    ("remember Sara's face", ("remember", "Sara")),
    ("احفظ ده أحمد", ("remember", "أحمد")),
    ("افتكر إن دي اسمها منى", ("remember", "منى")),
    ("forget Ahmed", ("forget", "Ahmed")),
    ("انسى أحمد", ("forget", "أحمد")),
    ("who do you know?", ("known", None)),
    ("what's in front of me", (None, None)),
    ("remember this is a very long sentence that is not a name", (None, None)),
])
def test_match_face_command(text, expected):
    assert match_face_command(text) == expected


def test_route_command_keeps_existing_commands():
    assert route_command("who is this") == "identify"
    assert route_command("read this") == "read"
    assert route_command("remember this is Ahmed") == "remember"
    assert route_command("what time did I leave") == "ask"


def test_face_commands_need_wake_word():
    assert parse_utterance("remember this is Ahmed")[0] is None
    assert parse_utterance("forget Ahmed")[0] is None
    assert parse_utterance("Basira, remember this is Ahmed") == ("remember", "remember this is Ahmed")
    assert match_face_command(parse_utterance("Hey Basira, save this person as Mona")[1]) == ("remember", "Mona")
    assert parse_utterance("who do you know")[0] == "known"      # harmless, no wake word needed


# ── Assistant flow with a fake face engine ──

class FakeFaces:
    def __init__(self, matches, enroll_result="ok"):
        self.matches, self.enroll_result, self.enrolled = matches, enroll_result, []

    def identify(self, frame):
        return self.matches

    def enroll(self, frame, name):
        self.enrolled.append(name)
        return self.enroll_result

    def names(self):
        return ["Ahmed"]


class FakeVoice:
    def __init__(self):
        self.text, self.phrases = [], []

    def say_text(self, en, ar=None, priority="high"):
        self.text.append((en, ar))

    def say(self, en, ar=None, priority="medium"):
        self.phrases.append(en)


class FakeStream:
    def get_frame(self):
        return np.zeros((480, 640, 3), np.uint8)


def make_assistant(faces):
    a = A.Assistant.__new__(A.Assistant)          # skip Ollama / mic / DB setup
    a.streamer, a.voice, a.memory, a.faces = FakeStream(), FakeVoice(), None, faces
    a.snapshot_provider = None
    return a


AHMED = Match("Ahmed", 0.8, (100, 100, 80, 80), "on your left", "على يسارك")
STRANGER = Match(None, 0.1, (400, 100, 80, 80), "on your right", "على يمينك")


def test_identify_known_person_skips_llm():
    a = make_assistant(FakeFaces([AHMED]))
    a._chat = lambda *args, **kw: pytest.fail("LLM should not be called")
    a._do_identify()
    assert a.voice.text == [("Ahmed on your left", "Ahmed على يسارك")]


def test_identify_stranger_uses_llm_and_gives_hint():
    a = make_assistant(FakeFaces([AHMED, STRANGER]))
    a._chat = lambda *args, **kw: '{"en": "A man in a blue shirt", "ar": "راجل لابس قميص أزرق"}'
    a._do_identify()
    assert a.voice.text[0][0] == "Ahmed on your left"
    assert a.voice.text[1][0] == "A man in a blue shirt"
    assert a.voice.phrases == [ASSISTANT_PHRASES["face_hint"][0]]


def test_remember_face_reports_problems():
    a = make_assistant(FakeFaces([], enroll_result="many"))
    a._do_remember_face("Ahmed")
    assert a.voice.phrases == [ASSISTANT_PHRASES["many_faces"][0]]
    a = make_assistant(FakeFaces([]))
    a._do_remember_face("Ahmed")
    assert a.voice.text == [("Saved. I will remember Ahmed", "تمام، هفتكر Ahmed")]


@pytest.mark.parametrize("heard", ["Basira, remember this is Ahmed", "remember this is Ahmed",
                                   "بصيرة افتكر ده Ahmed"])
def test_push_to_talk_strips_the_wake_word(heard):
    class FakeListener:
        def listen(self):
            return heard, "en"

    a = make_assistant(FakeFaces([]))
    a.listener, a.sos = FakeListener(), None
    a.voice.wait_until_idle = lambda timeout=None: True
    a._chat = lambda *args, **kw: pytest.fail("a face command must not become an LLM question")
    a._do_listen_and_answer()
    assert a.faces.enrolled == ["Ahmed"]


# ── Watcher ──

class FakeDetector:
    def __init__(self, labels):
        self.labels = labels

    def get_boxes(self):
        return [{"label": l} for l in self.labels]


def test_watcher_announces_once_per_cooldown():
    voice = FakeVoice()
    w = FaceWatcher(FakeFaces([AHMED, STRANGER]), FakeStream(), FakeDetector(["person"]), voice)
    assert w.check_once() == ["Ahmed"]
    assert w.check_once() == []                       # cooldown
    assert voice.phrases == ["Ahmed on your left"]


def test_watcher_idle_without_people():
    faces = FakeFaces([AHMED])
    faces.identify = lambda frame: pytest.fail("should not run without a person box")
    w = FaceWatcher(faces, FakeStream(), FakeDetector(["chair"]), FakeVoice())
    assert w.check_once() == []
