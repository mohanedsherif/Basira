"""Regression tests for Phase 06 startup, camera-loss and TTS stability fixes."""

import asyncio
import sys
import types
from pathlib import Path

import pytest

from basira.config import Config


def test_display_can_quit_before_first_camera_frame(monkeypatch):
    from basira.ui.display import DisplayLoop

    class Camera:
        def get_frame_with_id(self):
            return None, -1

        def connection_status(self):
            return {"status": "retrying", "error": "offline"}

    voice = types.SimpleNamespace(say=lambda *args: None, muted=False)
    loop = DisplayLoop(Camera(), types.SimpleNamespace(), voice)
    shown = []
    monkeypatch.setattr("cv2.imshow", lambda name, frame: shown.append(frame.shape))
    monkeypatch.setattr("cv2.waitKey", lambda delay: ord("q"))
    monkeypatch.setattr("cv2.destroyAllWindows", lambda: None)
    loop.run()
    assert shown == [(360, 640, 3)]


def test_cleanup_continues_after_one_component_fails():
    from basira.app import _cleanup_runtime

    calls = []

    class Component:
        def __init__(self, name, fail=False):
            self.name, self.fail = name, fail

        def stop(self):
            calls.append(self.name)
            if self.fail:
                raise RuntimeError("boom")

    parts = {name: Component(name, name == "detect") for name in
             ("commands", "omi_sync", "omi_app", "faces", "mobile", "sos",
              "stream", "detect", "voice", "omi")}
    _cleanup_runtime(assistant=None, omi_controls=None, **parts)
    assert calls[-3:] == ["detect", "voice", "omi"]
    assert set(calls) == set(parts)


def test_default_yolo_labels_are_real_coco_classes():
    assert "motorcycle" in Config.OBJECTS
    assert not ({"motorbike", "door", "stairs"} & set(Config.OBJECTS))


@pytest.mark.parametrize(("words", "command"), [
    ("mute", "mute"), ("sound on", "unmute"), ("volume up", "volume_up"),
    ("speak Arabic", "language_ar"), ("battery level", "battery"),
])
def test_accessibility_voice_commands(words, command):
    from basira.assistant.commands import route_command

    assert route_command(words) == command


def test_bashira_wake_word_variant():
    from basira.assistant.commands import split_wake_word

    assert split_wake_word("Bashira, what is ahead") == (True, "what is ahead")


def test_doctor_reports_hardware_as_not_tested_without_probe():
    from basira.tools.doctor import checks

    rows = checks(probe=False)
    hardware = [row for row in rows if "hardware" in row["name"].lower()]
    assert hardware and all("NOT TESTED" in row["detail"] for row in hardware)
    assert not any(row["level"] == "ERROR" for row in rows)


def test_tts_concurrent_generation_uses_unique_temp_files(tmp_path, monkeypatch):
    from basira.speech.tts import VoiceEngine

    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(Config, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(Config, "TTS_ALLOW_NETWORK", True)
    monkeypatch.setattr("basira.speech.tts.piper_tts.available", lambda arabic=None: False)
    temp_paths = []

    class Communicate:
        def __init__(self, *args, **kwargs):
            pass

        async def save(self, path):
            temp_paths.append(path)
            Path(path).write_bytes(b"x" * 600)
            await asyncio.sleep(0)

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Communicate))
    engine = VoiceEngine()
    target = str(tmp_path / "same.mp3")

    async def generate_both():
        return await asyncio.gather(
            engine._generate("hello", Config.VOICE_EN, target),
            engine._generate("hello", Config.VOICE_EN, target),
        )

    assert asyncio.run(generate_both()) == [True, True]
    assert len(set(temp_paths)) == 2 and Path(target).stat().st_size == 600


@pytest.mark.parametrize("limit", [1, 5])
def test_prewarm_obeys_configured_limit(tmp_path, monkeypatch, limit):
    from basira.speech.tts import VoiceEngine

    monkeypatch.setattr(Config, "AUDIO_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(Config, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(Config, "TTS_PREWARM_ENABLED", True)
    monkeypatch.setattr(Config, "TTS_PREWARM_LIMIT", limit)
    engine = VoiceEngine()
    calls = []
    engine._running = True
    engine._generate_sync = lambda *args: calls.append(args) or False
    engine._prewarm()
    assert len(calls) == limit
