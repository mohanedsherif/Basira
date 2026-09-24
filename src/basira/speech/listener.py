"""
speech/listener.py — Push-to-talk voice input: record the mic, transcribe with Whisper.
Optional: needs `sounddevice` and `faster-whisper`. Both are imported lazily so
the rest of Basira runs without them.
"""

import threading

from ..config import Config

SAMPLE_RATE = 16000


class Listener:
    def __init__(self):
        self._model = None
        self._lock  = threading.Lock()

    @staticmethod
    def available():
        import importlib.util
        return all(importlib.util.find_spec(m) for m in ("sounddevice", "faster_whisper"))

    def _load(self):
        if self._model is None:
            from faster_whisper import WhisperModel
            print(f"[Listen] Loading Whisper model '{Config.WHISPER_MODEL}'...")
            self._model = WhisperModel(Config.WHISPER_MODEL, device="auto", compute_type="int8")
        return self._model

    def listen(self, seconds=None):
        """Record for a fixed time and return (text, language) — ("", None) if silent."""
        import sounddevice as sd

        seconds = seconds or Config.LISTEN_SECONDS
        with self._lock:
            model = self._load()
            print(f"[Listen] Recording {seconds}s...")
            audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                           channels=1, dtype="float32")
            sd.wait()
            return self._transcribe(model, audio[:, 0])

    @staticmethod
    def whisper_available():
        import importlib.util
        return importlib.util.find_spec("faster_whisper") is not None

    def transcribe(self, audio, language=None):
        """Transcribe a float32 16 kHz mono array — used by the voice-command module."""
        with self._lock:
            return self._transcribe(self._load(), audio, language)

    @staticmethod
    def _transcribe(model, audio, language=None):
        segments, info = model.transcribe(audio, language=language, vad_filter=True, beam_size=1)
        text = " ".join(s.text.strip() for s in segments).strip()
        print(f"[Listen] Heard ({info.language}): {text}")
        return text, info.language
