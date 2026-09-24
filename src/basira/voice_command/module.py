"""
voice_command/module.py — Hands-free voice commands. Original Basira code.

Pipeline (one background thread):
    glasses mic ──► UtteranceSegmenter (Silero VAD, adapted from Omi)
                ──► STT (Whisper local / Deepgram)
                ──► parse_utterance(): wake word + core.assistant.route_command()
                ──► Assistant action

    "what's in front of me" → describe     "read this"      → read text
    "who is this"           → identify     "recap my day"   → recap
    "Basira, <question>"    → ask (only with the wake word, so ordinary
                              conversation near the wearer never triggers the LLM)
    "Basira, remember this is Ahmed" / "Basira, forget Ahmed" → save / delete a face
                              (wake word required too)
    "who do you know"       → list saved faces
"""

import re
import threading

import requests

from ..config import Config
from ..core.assistant import route_command
from .audio_source import SAMPLE_RATE, make_source
from .stt import make_stt
from .vad import UtteranceSegmenter

WAKE_WORD_ONLY = {"ask", "remember", "forget"}

_WAKE = re.compile(
    r"^(?:(?:hey|ok|okay|يا)\s*)?(?:%s)\b[\s,،.!?؟]*" % "|".join(map(re.escape, Config.WAKE_WORDS)))


def parse_utterance(text):
    """Return (command, remaining_text); command is None when nothing should run."""
    original = text.strip().strip(".!?؟ ")
    t = original.lower()
    m = _WAKE.match(t)
    woke = m is not None
    if woke:
        # keep the original case of the rest, so saved names stay "Ahmed"
        t = original[m.end():].strip()
    if not t or (Config.REQUIRE_WAKE_WORD and not woke):
        return None, t
    command = route_command(t)
    # Free questions and face enrolment/deletion need the wake word
    if command in WAKE_WORD_ONLY and not woke:
        return None, t
    return command, t


class VoiceCommandModule:
    def __init__(self, assistant, voice):
        self.assistant = assistant
        self.voice     = voice
        self.source    = make_source()
        self.stt       = make_stt(assistant.listener)
        self._running  = False

    @staticmethod
    def missing_requirements():
        """Human-readable list of what's missing; empty if the module can run."""
        import importlib.util
        from pathlib import Path
        from .stt import DeepgramSTT, WhisperSTT
        missing = []
        if importlib.util.find_spec("onnxruntime") is None:
            missing.append("pip install onnxruntime")
        if not Path(Config.VAD_MODEL_PATH).exists():
            missing.append(f"VAD model at {Config.VAD_MODEL_PATH}")
        if not (WhisperSTT.available() or DeepgramSTT.available()):
            missing.append("pip install faster-whisper (or set DEEPGRAM_API_KEY)")
        if Config.VOICE_COMMAND_SOURCE == "mic" and importlib.util.find_spec("sounddevice") is None:
            missing.append("pip install sounddevice")
        if Config.VOICE_COMMAND_SOURCE == "omi_ble":
            missing += [f"pip install {m}" for m in ("bleak", "opuslib")
                        if importlib.util.find_spec(m) is None]
        return missing

    def start(self):
        self._running = True
        self.source.start()
        threading.Thread(target=self._run, daemon=True, name="voice-command").start()
        print(f"[VoiceCmd] Started — source: {Config.VOICE_COMMAND_SOURCE}, STT: {self.stt.name}")

    def stop(self):
        self._running = False
        self.source.stop()

    def _run(self):
        segmenter = UtteranceSegmenter(SAMPLE_RATE)
        while self._running:
            chunk = self.source.read()
            if chunk is None:
                continue
            # Echo guard: don't transcribe Basira's own speech picked up by the mic
            if Config.VOICE_COMMAND_ECHO_GUARD and self.voice.is_busy():
                segmenter.reset()
                continue
            utterance = segmenter.process(chunk)
            if utterance:
                try:
                    self._handle(utterance)
                except requests.RequestException as e:
                    print(f"[VoiceCmd] STT request failed: {e}")
                except Exception as e:
                    print(f"[VoiceCmd] Error: {e}")
                self.source.drain()   # skip audio that queued up during STT
                segmenter.reset()

    def _handle(self, utterance):
        text, _lang = self.stt.transcribe(utterance, SAMPLE_RATE)
        if not text:
            return
        command, rest = parse_utterance(text)
        if command is None:
            return
        print(f"[VoiceCmd] '{text}' -> {command}")
        self.assistant.run_command(command, rest)
