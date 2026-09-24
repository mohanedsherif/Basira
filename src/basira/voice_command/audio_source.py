"""
voice_command/audio_source.py — Where voice-command audio comes from.
Original Basira code.

  GlassesAudioStream  — raw PCM16 16 kHz mono from the Basira Glass firmware
                        (hardware/basira_glass, GET http://<glasses>:82/audio).
                        Reconnects on failure, like core/streamer.py.
  MicrophoneAudioStream — the laptop microphone via sounddevice, for testing
                        without the glasses.

Both push byte chunks into a bounded queue; read() blocks for the next chunk.
"""

import queue
import threading
import time

import requests

from ..config import Config

SAMPLE_RATE = 16000
_QUEUE_CHUNKS = 100   # ~10 s of 100 ms chunks; oldest dropped if STT falls behind


class _QueuedSource:
    def __init__(self):
        self._queue   = queue.Queue(maxsize=_QUEUE_CHUNKS)
        self._running = False

    def _push(self, chunk):
        try:
            self._queue.put_nowait(chunk)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            self._queue.put_nowait(chunk)

    def read(self, timeout=1.0):
        """Next PCM16 chunk (bytes), or None on timeout."""
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def drain(self):
        """Discard buffered audio (e.g. anything captured while Basira was speaking)."""
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def stop(self):
        self._running = False


class GlassesAudioStream(_QueuedSource):
    def __init__(self, url):
        super().__init__()
        self.url = url

    def start(self):
        self._running = True
        threading.Thread(target=self._run, daemon=True, name="glasses-audio").start()

    def _run(self):
        while self._running:
            try:
                print(f"[Audio] Connecting to {self.url}")
                with requests.get(self.url, stream=True, timeout=(5, Config.STREAM_TIMEOUT)) as r:
                    r.raise_for_status()
                    rate = int(r.headers.get("X-Audio-Sample-Rate", SAMPLE_RATE))
                    if rate != SAMPLE_RATE:
                        raise ValueError(f"glasses send {rate} Hz, expected {SAMPLE_RATE} Hz")
                    print("[Audio] Glasses microphone connected")
                    for chunk in r.iter_content(chunk_size=3200):   # 100 ms
                        if not self._running:
                            return
                        if chunk:
                            self._push(chunk)
            except Exception as e:
                print(f"[Audio] Error: {e} — reconnecting in 2s...")
                time.sleep(2)


class MicrophoneAudioStream(_QueuedSource):
    def start(self):
        import sounddevice as sd
        self._running = True
        self._stream = sd.RawInputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=1600,
            callback=lambda data, frames, t, status: self._push(bytes(data)))
        self._stream.start()
        print("[Audio] Using laptop microphone for voice commands")

    def stop(self):
        super().stop()
        if getattr(self, "_stream", None):
            self._stream.stop()
            self._stream.close()


def make_source():
    if Config.VOICE_COMMAND_SOURCE == "mic":
        return MicrophoneAudioStream()
    if Config.VOICE_COMMAND_SOURCE == "omi_ble":
        from ..omi.audio import OmiBleAudioSource   # Omi pendant / Omi Glass over BLE
        return OmiBleAudioSource()
    return GlassesAudioStream(Config.GLASSES_AUDIO_URL)
