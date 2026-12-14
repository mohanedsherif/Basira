"""
voice_assistant/transcriber.py — Offline speech-to-text by running Vosk in its own environment.

Vosk lives in a separate venv on the Pi (~/basira-stt/venv), so it is run as a child process
with an argument list (no shell), `-I` (isolated: ignores PYTHONPATH and the current directory),
a hard timeout, and cancellation. The model loads per question (about a second for the small
English model on a Pi 5); nothing stays resident between questions.
"""

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .recorder import Cancelled, VoiceError

SCRIPT = Path(__file__).with_name("vosk_transcribe.py")
NICENESS = 10       # lower CPU priority than the detector (which runs at 0)


@dataclass
class Transcript:
    text: str
    confidence: float = None


class VoskTranscriber:
    def __init__(self, python, model_dir, timeout=45.0, script=SCRIPT):
        self.python = str(python or "")
        self.model_dir = str(model_dir or "")
        self.timeout = float(timeout)
        self.script = str(script)

    def problems(self):
        problems = []
        if not (self.python and os.path.isfile(self.python) and os.access(self.python, os.X_OK)):
            problems.append("the speech-to-text Python (BASIRA_VOICE_STT_PYTHON) was not found")
        if not os.path.isdir(self.model_dir):
            problems.append("the Vosk model folder (BASIRA_VOICE_STT_MODEL) was not found")
        elif not any(os.path.isdir(os.path.join(self.model_dir, d)) for d in ("am", "conf", "graph")):
            problems.append("BASIRA_VOICE_STT_MODEL does not look like a Vosk model folder")
        return problems

    def transcribe(self, wav_path, cancelled):
        problems = self.problems()
        if problems:
            raise VoiceError("stt_unavailable", "; ".join(problems))
        proc = subprocess.Popen(
            [self.python, "-I", self.script, self.model_dir, wav_path],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            **({"start_new_session": True} if os.name == "posix" else {}))
        if hasattr(os, "setpriority"):
            # Recognition competes with obstacle detection for the Pi's 4 cores: let the
            # detector win. (Not preexec_fn, which is unsafe in a threaded server.)
            try:
                os.setpriority(os.PRIO_PROCESS, proc.pid, NICENESS)
            except OSError:
                pass
        deadline = time.monotonic() + self.timeout
        stdout = b""
        try:
            while True:
                try:
                    stdout, _ = proc.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if cancelled.is_set():
                        raise Cancelled()
                    if time.monotonic() > deadline:
                        raise VoiceError("stt_timeout", f"Speech recognition took longer than {self.timeout:g} s.")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        try:
            result = json.loads(stdout.decode("utf-8", "replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise VoiceError("stt_failed", f"Speech recognition failed (exit {proc.returncode}).")
        if "error" in result:
            raise VoiceError(result["error"] if result["error"].startswith("stt_") else "stt_failed",
                             str(result.get("message") or "Speech recognition failed."))
        return Transcript(str(result.get("text") or "").strip(), result.get("confidence"))
