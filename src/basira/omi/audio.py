"""
omi/audio.py — Omi device microphone as a voice-command audio source.

Plugs into voice_command/ (VOICE_COMMAND_SOURCE = "omi_ble"): the Omi mic
streams Opus over BLE, device.py decodes it to PCM16 16 kHz, and this source
queues it exactly like the WiFi glasses mic.
"""

from ..voice_command.audio_source import _QueuedSource
from .device import get_device


class OmiBleAudioSource(_QueuedSource):
    def __init__(self, device=None):
        super().__init__()
        self.device = device or get_device()

    def start(self):
        self._running = True
        self.device.on_audio(self._push)
        self.device.start()
        print("[Audio] Using Omi device microphone over BLE")

    def stop(self):
        super().stop()
        self.device.remove_audio(self._push)
