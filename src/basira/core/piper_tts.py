"""
core/piper_tts.py — Offline neural TTS (Piper) for the Raspberry Pi.

Used when edge-tts / gTTS can't reach the internet, and as the local
fallback on Linux instead of Windows SAPI. Voices (.onnx + .onnx.json) go in
models/piper/ — see docs/pi5_setup.md.
"""

import os
import threading
import wave

from ..config import Config

_voices = {}
_lock   = threading.Lock()


def available():
    try:
        import piper  # noqa: F401
    except ImportError:
        return False
    return os.path.exists(Config.PIPER_VOICE_EN) or os.path.exists(Config.PIPER_VOICE_AR)


def _voice(arabic):
    path = Config.PIPER_VOICE_AR if arabic else Config.PIPER_VOICE_EN
    if not os.path.exists(path):
        path = Config.PIPER_VOICE_EN if arabic else Config.PIPER_VOICE_AR
        if not os.path.exists(path):
            return None
    with _lock:
        if path not in _voices:
            from piper import PiperVoice
            _voices[path] = PiperVoice.load(path)
        return _voices[path]


def synthesize(text, out_path, arabic=False):
    """Write text as a WAV file. Returns True on success."""
    try:
        voice = _voice(arabic)
        if voice is None:
            return False
        with wave.open(out_path, "wb") as wf:
            if hasattr(voice, "synthesize_wav"):   # piper-tts >= 1.3
                voice.synthesize_wav(text, wf)
            else:                                  # piper-tts 1.2
                voice.synthesize(text, wf)
        return os.path.getsize(out_path) > 500
    except Exception as e:
        print(f"[Voice] Piper failed: {e}")
        return False
