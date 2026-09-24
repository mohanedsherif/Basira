"""
voice_command/stt.py — Speech-to-text for one short utterance.

Two interchangeable backends, chosen with Config.VOICE_COMMAND_STT:
  "whisper"  — local faster-whisper (offline, English + Arabic). Original Basira
               code; shares the model already loaded by speech/listener.py.
  "deepgram" — Deepgram Nova-3 cloud STT (needs DEEPGRAM_API_KEY).

-------------------------------------------------------------------------------
DeepgramSTT is ADAPTED from Omi by Based Hardware — backend/utils/stt/streaming.py
(https://github.com/BasedHardware/omi, commit 29b3c32; MIT, Copyright (c) 2024
Based Hardware Contributors, licenses/OMI-MIT.txt): model choice (nova-3),
transcription options (punctuate, smart_format, linear16 encoding) and the
language support rule (Arabic is Nova-3 mono-lingual, not part of "multi").
Changed for Basira: Omi streams over a live websocket via the Deepgram SDK;
Basira sends one finished utterance to Deepgram's pre-recorded REST endpoint
with `requests`, so no SDK, socket lifecycle, retries or diarization is needed.
-------------------------------------------------------------------------------
"""

import io
import os
import wave

import numpy as np
import requests

from ..config import Config

DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"


def pcm16_to_float(pcm):
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def _wav_bytes(pcm, sample_rate):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


class WhisperSTT:
    name = "whisper"

    def __init__(self, listener):
        self.listener = listener

    @staticmethod
    def available():
        from ..speech.listener import Listener
        return Listener.whisper_available()

    def transcribe(self, pcm, sample_rate=16000, auto_detect=False):
        """auto_detect: ignore Config.LANGUAGE (live translation needs the real language)."""
        lang = Config.LANGUAGE if Config.LANGUAGE in ("en", "ar") and not auto_detect else None
        return self.listener.transcribe(pcm16_to_float(pcm), language=lang)


class DeepgramSTT:
    name = "deepgram"

    def __init__(self):
        self.api_key = os.getenv("DEEPGRAM_API_KEY", "")

    @staticmethod
    def available():
        return bool(os.getenv("DEEPGRAM_API_KEY"))

    def transcribe(self, pcm, sample_rate=16000, auto_detect=False):
        # Options mirror Omi's LiveOptions (streaming.py), minus streaming-only ones.
        # Omi streams bare linear16; a finished utterance is sent as WAV instead.
        params = {
            "model":        Config.DEEPGRAM_MODEL,
            "language":     Config.DEEPGRAM_LANGUAGE,
            "punctuate":    "true",
            "smart_format": "true",
        }
        r = requests.post(DEEPGRAM_URL, params=params, data=_wav_bytes(pcm, sample_rate), timeout=15,
                          headers={"Authorization": f"Token {self.api_key}",
                                   "Content-Type": "audio/wav"})
        r.raise_for_status()
        channel = r.json()["results"]["channels"][0]
        text = channel["alternatives"][0]["transcript"].strip()
        lang = channel.get("detected_language") or Config.DEEPGRAM_LANGUAGE
        print(f"[VoiceCmd] Deepgram heard ({lang}): {text}")
        return text, lang


def make_stt(listener):
    """Return the configured backend, falling back to the other one if unavailable."""
    preferred, fallback = ((WhisperSTT, DeepgramSTT) if Config.VOICE_COMMAND_STT == "whisper"
                           else (DeepgramSTT, WhisperSTT))
    for cls in (preferred, fallback):
        if cls.available():
            if cls is not preferred:
                print(f"[VoiceCmd] STT '{preferred.name}' unavailable, using '{cls.name}'")
            return cls(listener) if cls is WhisperSTT else cls()
    return None
