"""
voice_assistant/vosk_transcribe.py — Transcribe one WAV with Vosk. Runs in the speech venv.

Standalone on purpose (no basira imports): it is started as
    <stt python> -I vosk_transcribe.py <model dir> <wav>
by voice_assistant/transcriber.py, in the separate environment where Vosk is installed, so the
main Basira environment needs no new packages.

Prints exactly one JSON line on stdout:
    {"text": "...", "confidence": 0.87, "words": 7}
or  {"error": "<code>", "message": "..."} with a non-zero exit status.
"""

import json
import sys
import wave


def emit(payload, status=0):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()
    raise SystemExit(status)


def main(argv):
    if len(argv) != 3:
        emit({"error": "usage", "message": "usage: vosk_transcribe.py MODEL_DIR WAV"}, 2)
    model_dir, wav_path = argv[1], argv[2]
    try:
        import vosk
    except ImportError:
        emit({"error": "stt_missing", "message": "Vosk is not installed in this Python environment"}, 3)
    vosk.SetLogLevel(-1)
    try:
        model = vosk.Model(model_dir)
    except Exception as exc:
        emit({"error": "stt_model", "message": f"Could not load the Vosk model: {type(exc).__name__}"}, 4)
    try:
        audio = wave.open(wav_path, "rb")
    except (OSError, wave.Error) as exc:
        emit({"error": "bad_audio", "message": f"Could not open the recording: {type(exc).__name__}"}, 5)
    with audio:
        if audio.getnchannels() != 1 or audio.getsampwidth() != 2:
            emit({"error": "bad_audio", "message": "The recording must be mono 16-bit PCM"}, 5)
        recognizer = vosk.KaldiRecognizer(model, audio.getframerate())
        recognizer.SetWords(True)
        words = []
        while True:
            chunk = audio.readframes(4000)
            if not chunk:
                break
            if recognizer.AcceptWaveform(chunk):
                words += json.loads(recognizer.Result()).get("result", [])
        words += json.loads(recognizer.FinalResult()).get("result", [])
    text = " ".join(w.get("word", "") for w in words).strip()
    confs = [float(w["conf"]) for w in words if "conf" in w]
    emit({"text": text, "confidence": round(sum(confs) / len(confs), 3) if confs else None,
          "words": len(words)})


if __name__ == "__main__":
    main(sys.argv)
