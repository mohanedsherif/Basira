"""
speech/piper.py — Offline neural TTS (Piper) for the Raspberry Pi.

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


def available(arabic=None):
    try:
        import piper  # noqa: F401
    except ImportError:
        return False
    paths = ((Config.PIPER_VOICE_AR,) if arabic is True else
             (Config.PIPER_VOICE_EN,) if arabic is False else
             (Config.PIPER_VOICE_EN, Config.PIPER_VOICE_AR))
    return any(os.path.exists(path) and os.path.exists(path + ".json") for path in paths)


def _voice(arabic):
    path = Config.PIPER_VOICE_AR if arabic else Config.PIPER_VOICE_EN
    # Never read Arabic with an English model (or vice versa): that creates
    # unintelligible speech while falsely reporting local TTS as available.
    if not os.path.exists(path) or not os.path.exists(path + ".json"):
        return None
    with _lock:
        if path not in _voices:
            from piper import PiperVoice
            _voices[path] = PiperVoice.load(path)
        return _voices[path]


def synthesize(text, out_path, arabic=False, length_scale=None):
    """Write text as a WAV file. Returns True on success. length_scale > 1 speaks slower."""
    try:
        voice = _voice(arabic)
        if voice is None:
            return False
        with wave.open(out_path, "wb") as wf:
            if hasattr(voice, "synthesize_wav"):   # piper-tts >= 1.3
                if length_scale:
                    from piper import SynthesisConfig
                    voice.synthesize_wav(text, wf, syn_config=SynthesisConfig(length_scale=length_scale))
                else:
                    voice.synthesize_wav(text, wf)
            elif length_scale:                     # piper-tts 1.2
                voice.synthesize(text, wf, length_scale=length_scale)
            else:
                voice.synthesize(text, wf)
        return os.path.getsize(out_path) > 500
    except Exception as e:
        print(f"[Voice] Piper failed: {e}")
        return False
