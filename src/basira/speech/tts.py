"""
speech/tts.py — Offline speech synthesis engines and audio output.

Engines write a WAV file and return True, or return False so the next one is tried:

    piper    neural voices for Arabic and English, runs on the Pi CPU (needs models/piper/)
    espeak   espeak-ng: robotic but tiny, has Arabic; the fallback on Linux
    sapi     Windows System.Speech; only the languages installed on that machine

Everything here works with no network. Cloud voices stay in voice.py as an optional upgrade.
"""

import os
import re
import shutil
import subprocess
import time
import wave
from pathlib import Path

from ..config import Config


def rate_factor(rate=None):
    """'+10%' -> 1.1, '-20%' -> 0.8. Anything unparsable means normal speed."""
    match = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*%\s*", str(rate if rate is not None else Config.VOICE_RATE))
    if not match:
        return 1.0
    return min(max(1.0 + float(match.group(1)) / 100.0, 0.5), 2.0)


class PiperEngine:
    name = "piper"

    def __init__(self):
        self._voices = {}

    def _model_path(self, lang):
        voice = Config.PIPER_VOICE_AR if lang == "ar" else Config.PIPER_VOICE_EN
        return Path(Config.PIPER_VOICE_DIR) / f"{voice}.onnx"

    def available(self, lang):
        try:
            import piper  # noqa: F401
        except ImportError:
            return False
        return self._model_path(lang).is_file()

    def _voice(self, lang):
        if lang not in self._voices:
            from piper import PiperVoice
            self._voices[lang] = PiperVoice.load(str(self._model_path(lang)))
        return self._voices[lang]

    def warm(self):
        """Load the voices now: a cold load takes seconds, too long for a first warning."""
        for lang in ("en", "ar"):
            if self.available(lang):
                self._voice(lang)

    def synthesize(self, text, lang, path):
        if not self.available(lang):
            return False
        from piper import SynthesisConfig
        options = SynthesisConfig(length_scale=1.0 / rate_factor())
        with wave.open(str(path), "wb") as wav:
            self._voice(lang).synthesize_wav(text, wav, syn_config=options)
        return True


class EspeakEngine:
    name = "espeak"
    BASE_WPM = 165

    def __init__(self):
        self._binary = shutil.which("espeak-ng") or shutil.which("espeak")

    def available(self, lang):
        return self._binary is not None

    def synthesize(self, text, lang, path):
        if self._binary is None:
            return False
        wpm = str(int(self.BASE_WPM * rate_factor()))
        subprocess.run([self._binary, "-v", lang, "-s", wpm, "-w", str(path), "--stdin"],
                       input=text.encode("utf-8"), timeout=15, check=True, capture_output=True)
        return True


class SapiEngine:
    """Text arrives on stdin, so OCR output can never be interpreted by PowerShell."""

    name = "sapi"
    _SCRIPT = (
        "Add-Type -AssemblyName System.Speech;"
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$v=$s.GetInstalledVoices()|Where-Object{$_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq $env:BASIRA_SAPI_LANG}"
        "|Select-Object -First 1;"
        "if(-not $v){exit 3};"
        "$s.SelectVoice($v.VoiceInfo.Name);$s.Rate=[int]$env:BASIRA_SAPI_RATE;"
        "$s.SetOutputToWaveFile($env:BASIRA_SAPI_OUT);"
        "$s.Speak([Console]::In.ReadToEnd());$s.Dispose()"
    )

    def available(self, lang):
        return os.name == "nt"

    def synthesize(self, text, lang, path):
        if os.name != "nt":
            return False
        env = {**os.environ, "BASIRA_SAPI_LANG": lang, "BASIRA_SAPI_OUT": str(path),
               "BASIRA_SAPI_RATE": str(int((rate_factor() - 1.0) * 10))}
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", self._SCRIPT],
                              input=text.encode("utf-8"), env=env, timeout=20, capture_output=True)
        return done.returncode == 0


def build_engines(choice=None):
    """Offline engines to try in order. 'auto' is all of them; 'null' is none."""
    choice = (choice or Config.TTS_ENGINE).strip().lower()
    known = {"piper": PiperEngine, "espeak": EspeakEngine, "sapi": SapiEngine}
    if choice == "null":
        return []
    if choice == "auto":
        return [cls() for cls in known.values()]
    if choice not in known:
        raise ValueError(f"Unknown BASIRA_TTS_ENGINE {choice!r}")
    return [known[choice]()]


class NullPlayer:
    """No audio device: remembers what would have been played (simulation and tests)."""

    def __init__(self):
        self.played = []
        self.ok = True

    def play(self, path, should_stop):
        self.played.append(path)
        return "done"

    def close(self):
        pass


class PygamePlayer:
    """Blocking playback that can be interrupted. Reports what happened instead of raising:
    'done', 'interrupted', 'no_device' (the audio is fine, the output is not) or 'corrupt'."""

    def __init__(self):
        self.ok = False
        self._next_init = 0.0

    def _ensure_mixer(self):
        import pygame
        if pygame.mixer.get_init():
            return True
        now = time.monotonic()
        if now < self._next_init:
            return False
        self._next_init = now + Config.AUDIO_RETRY_SECONDS
        try:
            pygame.mixer.init()
            print("[Voice] Audio output ready")
            return True
        except pygame.error as e:
            print(f"[Voice] No audio output, retrying every {Config.AUDIO_RETRY_SECONDS:g}s: {e}")
            return False

    def play(self, path, should_stop):
        try:
            import pygame
        except ImportError:
            self.ok = False
            return "no_device"
        self.ok = self._ensure_mixer()
        if not self.ok:
            return "no_device"
        try:
            pygame.mixer.music.load(path)
        except pygame.error as e:
            print(f"[Voice] Cannot decode {path}: {e}")
            return "corrupt"
        try:
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                if should_stop():
                    pygame.mixer.music.stop()
                    return "interrupted"
                time.sleep(0.02)
            return "done"
        except pygame.error as e:
            # A USB speaker or Bluetooth link dropped mid-sentence.
            print(f"[Voice] Playback lost: {e}")
            pygame.mixer.quit()
            self.ok = False
            return "no_device"
        finally:
            try:
                pygame.mixer.music.unload()     # releases the file so a temp WAV can be deleted
            except pygame.error:
                pass

    def close(self):
        try:
            import pygame
            if pygame.mixer.get_init():
                pygame.mixer.quit()
        except (ImportError, pygame.error):
            pass


def build_player(choice=None):
    choice = (choice or Config.AUDIO_OUTPUT).strip().lower()
    return NullPlayer() if choice == "null" else PygamePlayer()
