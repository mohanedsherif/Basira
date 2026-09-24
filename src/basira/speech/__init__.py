"""
Speech in and out.

  tts       VoiceEngine — bilingual priority voice queue (Edge TTS / gTTS / Piper)
  piper     offline Piper TTS fallback for Linux / the Pi
  phrases   fixed assistant phrases (pre-warmed)
  listener  push-to-talk mic + Whisper speech-to-text
"""

from .tts import VoiceEngine

__all__ = ["VoiceEngine"]
