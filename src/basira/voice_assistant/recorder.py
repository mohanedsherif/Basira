"""
voice_assistant/recorder.py — Record a few seconds from a PipeWire source (the headset microphone).

pw-record is started with an argument list (never a shell) and stopped with SIGINT so it closes
the WAV file properly. The audio is then re-read here and written again as a clean 16 kHz-or-native
mono 16-bit WAV, which also repairs a header left unfinished if pw-record had to be killed.

Before recording, pw-dump is asked whether the named source exists: pw-record silently falls back
to the default source when its --target is missing, which would record the wrong microphone
(a disconnected Bluetooth headset) instead of failing.
"""

import array
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import wave
from dataclasses import dataclass

SOURCE_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
MIN_SECONDS, MAX_SECONDS = 2.0, 15.0
STOP_GRACE = 3.0          # seconds pw-record gets to finish the file after SIGINT
MIN_AUDIO_SECONDS = 0.5


class VoiceError(Exception):
    """A failure the user can act on. `code` is stable for the app; the message is plain text."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Cancelled(Exception):
    pass


@dataclass
class Recording:
    path: str
    seconds: float
    peak: int


def clamp_seconds(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = 7.0
    return min(MAX_SECONDS, max(MIN_SECONDS, value))


def read_pcm16_mono(path):
    """(samples array('h'), sample rate) from a 16-bit PCM WAV, mono or downmixed. Tolerates a
    data chunk whose declared size is 0 or too big (a recorder stopped before writing it)."""
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise VoiceError("bad_audio", "The recording is not a WAV file.")
    pos, channels, rate, bits, pcm = 12, None, None, None, None
    while pos + 8 <= len(data):
        cid, size = data[pos:pos + 4], int.from_bytes(data[pos + 4:pos + 8], "little")
        body = pos + 8
        if cid == b"fmt ":
            fmt = int.from_bytes(data[body:body + 2], "little")
            channels = int.from_bytes(data[body + 2:body + 4], "little")
            rate = int.from_bytes(data[body + 4:body + 8], "little")
            bits = int.from_bytes(data[body + 14:body + 16], "little")
            if fmt not in (1, 0xFFFE) or bits != 16:
                raise VoiceError("bad_audio", "The recording is not 16-bit PCM.")
        elif cid == b"data":
            end = len(data) if size in (0, 0xFFFFFFFF) or body + size > len(data) else body + size
            pcm = data[body:end]
            break
        pos = body + size + (size & 1)
    if pcm is None or not channels or not rate:
        raise VoiceError("bad_audio", "The recording has no audio data.")
    pcm = pcm[:len(pcm) - len(pcm) % (2 * channels)]
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    if channels > 1:
        samples = array.array("h", (
            int(sum(samples[i:i + channels]) / channels) for i in range(0, len(samples), channels)))
    return samples, rate


def write_wav(path, samples, rate):
    if sys.byteorder == "big":
        samples = array.array("h", samples)
        samples.byteswap()
    with wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples.tobytes())


class PipeWireRecorder:
    def __init__(self, source="", executable="pw-record", rate=16000, probe=True):
        self.source = source or ""
        self.executable = executable
        self.rate = rate
        self.probe = probe          # ask pw-dump whether the source exists first

    def problems(self):
        problems = []
        if self.source and not SOURCE_NAME.fullmatch(self.source):
            problems.append("BASIRA_VOICE_MIC_SOURCE is not a valid PipeWire node name")
        if not shutil.which(self.executable):
            problems.append(f"the recorder '{self.executable}' is not installed (package pipewire-bin)")
        return problems

    def source_present(self):
        """True/False when pw-dump can tell; None when it cannot (then recording decides)."""
        if not self.probe or not self.source:
            return None
        pw_dump = shutil.which("pw-dump")
        if not pw_dump:
            return None
        try:
            done = subprocess.run([pw_dump], stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
            objects = json.loads(done.stdout or b"[]")
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        for obj in objects if isinstance(objects, list) else ():
            props = ((obj.get("info") or {}).get("props") or {}) if isinstance(obj, dict) else {}
            if props.get("node.name") == self.source:
                return True
        return False

    def record(self, directory, seconds, cancelled):
        """Record `seconds` into `directory`; returns a Recording of a clean mono WAV.
        Raises VoiceError (code mic_*) or Cancelled."""
        problems = self.problems()
        if problems:
            raise VoiceError("mic_unavailable", "; ".join(problems))
        if self.source_present() is False:
            raise VoiceError("mic_disconnected",
                             "The headset microphone is not connected to the glasses. "
                             "Check that the Bluetooth headset is on and paired.")
        raw = os.path.join(directory, "raw.wav")
        args = [shutil.which(self.executable), "--rate", str(self.rate), "--channels", "1", "--format", "s16"]
        if self.source:
            args += ["--target", self.source]
        args.append(raw)
        with open(os.path.join(directory, "recorder.log"), "wb") as log:
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                    **({"start_new_session": True} if os.name == "posix" else {}))
            try:
                early_exit = self._wait(proc, seconds, cancelled)
            finally:
                self._stop(proc)
        if cancelled.is_set():
            raise Cancelled()
        if early_exit and proc.returncode not in (0, None):
            raise VoiceError("mic_failed", f"The recorder stopped early (exit {proc.returncode}). "
                                           "The microphone may have disconnected.")
        if not os.path.exists(raw) or os.path.getsize(raw) <= 44:
            raise VoiceError("mic_failed", "No audio was recorded. Check the headset microphone.")
        samples, rate = read_pcm16_mono(raw)
        duration = len(samples) / rate
        if duration < MIN_AUDIO_SECONDS:
            raise VoiceError("mic_failed", "The microphone delivered almost no audio.")
        peak = max((abs(s) for s in samples), default=0)
        if peak == 0:
            raise VoiceError("mic_silent", "The microphone delivered only silence. "
                                           "It may be muted or not the headset microphone.")
        clean = os.path.join(directory, "question.wav")
        write_wav(clean, samples, rate)
        return Recording(clean, round(duration, 2), peak)

    @staticmethod
    def _wait(proc, seconds, cancelled):
        """Wait out the recording. True if the recorder exited on its own before the end."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return True
            if cancelled.wait(0.1):
                return False
        return False

    @staticmethod
    def _stop(proc):
        if proc.poll() is not None:
            return
        try:
            if os.name == "posix":
                proc.send_signal(signal.SIGINT)        # pw-record finishes the WAV header on SIGINT
            else:
                proc.terminate()
            proc.wait(timeout=STOP_GRACE)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
            else:
                proc.kill()
            proc.wait(timeout=STOP_GRACE)
        except OSError:
            pass
