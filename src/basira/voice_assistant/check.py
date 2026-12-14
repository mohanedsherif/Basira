"""
voice_assistant/check.py — Try the voice assistant's microphone and speech recognition by hand.

Run on the glasses with the same settings as the service, before (re)starting it:

    cd ~/basira/app && set -a && . ~/basira/.env && set +a
    PYTHONPATH=src ~/basira/venv/bin/python -m basira.voice_assistant.check
    PYTHONPATH=src ~/basira/venv/bin/python -m basira.voice_assistant.check --wav question.wav

It uses exactly the recorder and transcriber the service uses, prints what it heard and which
action that would run, and runs no action. Exit 0 only if a question was recognised.
"""

import argparse
import shutil
import tempfile
import threading

from ..config import Config
from . import intents
from .recorder import PipeWireRecorder, VoiceError, clamp_seconds, read_pcm16_mono, write_wav
from .transcriber import VoskTranscriber


def main():
    parser = argparse.ArgumentParser(description="Check the voice assistant's microphone and Vosk.")
    parser.add_argument("--seconds", type=float, default=Config.VOICE_RECORD_SECONDS)
    parser.add_argument("--wav", help="transcribe this WAV instead of recording")
    args = parser.parse_args()

    recorder = PipeWireRecorder(Config.VOICE_MIC_SOURCE, Config.VOICE_RECORDER)
    transcriber = VoskTranscriber(Config.VOICE_STT_PYTHON, Config.VOICE_STT_MODEL, Config.VOICE_STT_TIMEOUT)
    print(f"Enabled in config : {Config.VOICE_ASSISTANT_ENABLED}")
    print(f"Microphone source : {recorder.source or '(default source)'}")
    print(f"Source present    : {recorder.source_present()}  (None = could not check)")
    print(f"Speech Python     : {transcriber.python}")
    print(f"Vosk model        : {transcriber.model_dir}")
    problems = transcriber.problems() + ([] if args.wav else recorder.problems())
    for problem in problems:
        print(f"PROBLEM: {problem}")
    if problems:
        raise SystemExit(1)

    workdir = tempfile.mkdtemp(prefix="basira-voice-check-")
    try:
        if args.wav:
            samples, rate = read_pcm16_mono(args.wav)
            path = f"{workdir}/question.wav"
            write_wav(path, samples, rate)
        else:
            seconds = clamp_seconds(args.seconds)
            print(f"\nSpeak now for {seconds:g} seconds, e.g. \"What can you see in front of me?\"")
            recording = recorder.record(workdir, seconds, threading.Event())
            print(f"Recorded {recording.seconds} s, peak level {recording.peak} of 32767")
            path = recording.path
        result = transcriber.transcribe(path, threading.Event())
    except VoiceError as exc:
        print(f"FAIL ({exc.code}): {exc}")
        raise SystemExit(1)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    intent = intents.classify(result.text)
    print(f"Heard             : {result.text!r} (confidence {result.confidence})")
    print(f"Action            : {intent.label}" + (f" (matched {intent.matched!r})" if intent.matched else ""))
    raise SystemExit(0 if result.text else 1)


if __name__ == "__main__":
    main()
