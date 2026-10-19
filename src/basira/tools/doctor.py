"""Basira configuration and runtime-readiness checks (does not expose secrets)."""

import argparse
import importlib.util
import json
import os
import shutil
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

from ..config import Config


def _module(name):
    return importlib.util.find_spec(name) is not None


def _file(path, minimum=1):
    try:
        return Path(path).is_file() and Path(path).stat().st_size >= minimum
    except OSError:
        return False


def _probe(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def checks(probe=False):
    rows = []

    def add(level, name, detail):
        rows.append({"level": level, "name": name, "detail": detail})

    if Config.FRAME_SOURCE not in {"mjpeg", "picamera"}:
        add("ERROR", "frame source", f"invalid BASIRA_FRAME_SOURCE={Config.FRAME_SOURCE!r}")
    else:
        add("OK", "frame source", Config.FRAME_SOURCE)
    if Config.LANGUAGE not in {"en", "ar", "both"}:
        add("ERROR", "language", f"invalid BASIRA_LANGUAGE={Config.LANGUAGE!r}")
    else:
        add("OK", "language", Config.LANGUAGE)
    if Config.CAMERA_RECONNECT_MIN <= 0 or Config.CAMERA_RECONNECT_MAX < Config.CAMERA_RECONNECT_MIN:
        add("ERROR", "camera retry", "retry bounds must be positive and max >= min")
    else:
        add("OK", "camera retry", f"{Config.CAMERA_RECONNECT_MIN:g}-{Config.CAMERA_RECONNECT_MAX:g}s")

    parsed = urlparse(Config.STREAM_URL)
    if Config.FRAME_SOURCE == "mjpeg" and (parsed.scheme not in {"http", "https"} or not parsed.hostname):
        add("ERROR", "camera URL", "BASIRA_STREAM_URL must be an http(s) URL")
    elif Config.FRAME_SOURCE == "mjpeg":
        state = "reachable" if probe and _probe(parsed.hostname, parsed.port or 80) else "NOT TESTED"
        add("OK" if state == "reachable" else "WARN", "camera hardware", state)
    else:
        add("WARN", "Pi camera hardware", "NOT TESTED")

    core = (("YOLO model", Config.MODEL_PATH), ("depth model", Config.DEPTH_MODEL))
    for name, path in core:
        add("OK" if _file(path, 10_000) else "ERROR", name,
            str(path) if _file(path, 10_000) else f"missing/invalid: {path}")

    optional = (
        ("face detector", Config.FACE_DETECT_MODEL),
        ("face recognizer", Config.FACE_RECOG_MODEL),
        ("speaker model", Config.SPEAKER_MODEL_PATH),
    )
    for name, path in optional:
        add("OK" if _file(path, 10_000) else "WARN", name,
            str(path) if _file(path, 10_000) else "unavailable; optional feature disabled")

    for lang, path in (("English", Config.PIPER_VOICE_EN), ("Arabic", Config.PIPER_VOICE_AR)):
        ready = _file(path, 10_000) and _file(path + ".json", 10)
        add("OK" if ready and _module("piper") else "WARN", f"Piper {lang}",
            "ready" if ready and _module("piper") else "model/config or piper-tts missing")

    tesseract = Config.OCR_TESSERACT_CMD or shutil.which("tesseract")
    add("OK" if tesseract else "WARN", "Tesseract OCR", tesseract or "not installed")
    for name in ("onnxruntime", "faster_whisper", "sounddevice"):
        add("OK" if _module(name) else "WARN", name, "installed" if _module(name) else "not installed")

    ollama = urlparse(Config.OLLAMA_URL)
    ollama_up = bool(probe and ollama.hostname and _probe(ollama.hostname, ollama.port or 11434))
    add("OK" if ollama_up else "WARN", "Ollama", "reachable" if ollama_up else "NOT TESTED/unavailable")
    telegram = bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))
    add("OK" if telegram else "WARN", "Telegram SOS", "credentials set" if telegram else "credentials missing")
    add("WARN", "microphone/speaker/GPIO/Omi BLE", "NOT TESTED — requires target hardware")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(prog="basira-doctor", description=__doc__)
    parser.add_argument("--probe", action="store_true", help="probe configured camera and Ollama TCP ports")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--strict", action="store_true", help="return failure when optional checks warn")
    args = parser.parse_args(argv)
    rows = checks(args.probe)
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            print(f"{row['level']:5} {row['name']}: {row['detail']}")
    errors = any(row["level"] == "ERROR" for row in rows)
    warnings = any(row["level"] == "WARN" for row in rows)
    return 1 if errors or (args.strict and warnings) else 0


if __name__ == "__main__":
    sys.exit(main())
