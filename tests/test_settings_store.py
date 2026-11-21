"""Roadmap 2.2: user settings changed at runtime survive a restart, and nothing unsafe is restored."""

import json
import os
import stat

import pytest

from basira import settings_store
from basira.config import Config
from basira.control.controller import Controller


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(Config, "SETTINGS_FILE", str(path))
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    monkeypatch.setattr(Config, "CONFIDENCE", 0.40)
    monkeypatch.setattr(Config, "VOICE_RATE", "+10%")
    return path


def test_round_trip(settings_file, monkeypatch):
    monkeypatch.setattr(Config, "LANGUAGE", "ar")
    monkeypatch.setattr(Config, "CONFIDENCE", 0.5)
    monkeypatch.setattr(Config, "VOICE_RATE", "-10%")
    settings_store.save()
    monkeypatch.setattr(Config, "LANGUAGE", "en")
    monkeypatch.setattr(Config, "CONFIDENCE", 0.4)
    restored = settings_store.restore()
    assert restored == {"language": "ar", "confidence": 0.5, "voice_rate": "-10%"}
    assert (Config.LANGUAGE, Config.CONFIDENCE, Config.VOICE_RATE) == ("ar", 0.5, "-10%")


def test_missing_file_changes_nothing(settings_file):
    assert settings_store.restore() == {}
    assert Config.LANGUAGE == "en"


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"language": 5}'])
def test_unreadable_or_invalid_file_is_ignored(settings_file, content):
    settings_file.write_text(content, encoding="utf-8")
    assert settings_store.restore() == {}
    assert (Config.LANGUAGE, Config.CONFIDENCE) == ("en", 0.40)


def test_values_outside_the_safe_range_are_not_restored_as_is(settings_file):
    """A file edited by hand (or by an older version) must not bring back 0.95."""
    settings_file.write_text(json.dumps({"language": "klingon", "confidence": 0.95,
                                         "voice_rate": "fast; rm -rf /", "muted": True}),
                             encoding="utf-8")
    restored = settings_store.restore()
    assert restored == {"confidence": 0.6}
    assert Config.LANGUAGE == "en" and Config.VOICE_RATE == "+10%"


def test_mute_is_never_persisted(settings_file):
    settings_store.save()
    assert set(json.loads(settings_file.read_text())) == {"language", "confidence", "voice_rate"}


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_file_is_private(settings_file):
    settings_store.save()
    assert stat.S_IMODE(settings_file.stat().st_mode) == 0o600


def test_save_failure_does_not_break_the_caller(settings_file, monkeypatch):
    monkeypatch.setattr(Config, "SETTINGS_FILE", str(settings_file.parent / "missing" / "x" / "s.json"))
    monkeypatch.setattr(settings_store.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert settings_store.save() is False


class RecordingVoice:
    muted = False

    def __init__(self):
        self.said, self.language_changes = [], 0

    def say(self, en, ar=None, priority="medium"):
        self.said.append((en, priority))

    def language_changed(self):
        self.language_changes += 1


def controller():
    return Controller(camera=None, detector=None, voice=RecordingVoice(), sos=None,
                      ocr_reader=object(), describer=object())


def test_controller_changes_are_saved(settings_file):
    c = controller()
    c.set_language("ar")
    c.set_confidence(0.5)
    c.set_voice_rate("+20%")
    saved = json.loads(settings_file.read_text())
    assert saved == {"language": "ar", "confidence": 0.5, "voice_rate": "+20%"}
    c.close()


def test_language_change_tells_the_voice_engine(settings_file):
    c = controller()
    c.set_language("both")
    assert c.voice.language_changes == 1
    c.set_language("both")                              # no change, no new prewarm
    assert c.voice.language_changes == 1
    c.close()
