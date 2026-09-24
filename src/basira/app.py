"""
Smart Glasses for Visually Impaired — Phase 1
Main entry point
"""

import sys

from .core.detector import DetectorThread
from .core.sources import make_frame_source
from .core.voice import VoiceEngine
from .core.display import DisplayLoop
from .core.assistant import Assistant
from .config import Config


def _make_voice_commands(assistant, voice):
    """Hands-free voice commands; returns None (with a hint) if they can't run."""
    if not (Config.VOICE_COMMANDS_ENABLED and assistant):
        return None
    from .voice_command import VoiceCommandModule
    missing = VoiceCommandModule.missing_requirements()
    if missing:
        print(f"[VoiceCmd] Disabled — missing: {'; '.join(missing)}")
        return None
    return VoiceCommandModule(assistant, voice)


def _make_faces(assistant, stream, detect, voice):
    """Face recognition engine + the watcher that announces known people."""
    if not (Config.FACE_RECOGNITION and assistant):
        return None
    from .core.faces import FaceEngine, FaceWatcher
    if not FaceEngine.available():
        print("[Faces] Disabled — face models missing (python scripts/download_models.py)")
        return None
    assistant.faces = FaceEngine()
    print(f"[Faces] Ready — {len(assistant.faces.names())} people saved")
    if Config.FACE_ANNOUNCE:
        return FaceWatcher(assistant.faces, stream, detect, voice, assistant.memory)
    return None


def _make_mobile_api(assistant, voice):
    if not (Config.MOBILE_API_ENABLED and assistant and assistant.faces):
        return None
    from .mobile_api import MobileApi, MobileApiServer
    return MobileApiServer(MobileApi(assistant.faces, assistant, voice))


def _make_omi(assistant, voice):
    """Omi device (BLE): button/battery controls and Omi Glass snapshots."""
    if not Config.OMI_ENABLED:
        return None
    import importlib.util
    missing = [m for m in ("bleak", "opuslib") if importlib.util.find_spec(m) is None]
    if missing:
        print(f"[Omi] Disabled — pip install {' '.join(missing)}")
        return None
    from .omi.controls import OmiControls
    from .omi.device import get_device
    device = get_device()
    OmiControls(device, assistant, voice)
    if assistant and Config.SNAPSHOT_SOURCE == "omi_glass":
        from .omi.photo import OmiPhotoClient
        assistant.snapshot_provider = OmiPhotoClient(device).capture
    return device


def _make_omi_sync(assistant):
    if not (Config.OMI_SYNC_ENABLED and assistant and assistant.memory):
        return None
    from .omi.sync import OmiSync
    missing = OmiSync.missing_requirements()
    if missing:
        print(f"[OmiSync] Disabled — set env vars: {', '.join(missing)}")
        return None
    return OmiSync(assistant.memory)


def _make_omi_app(assistant, detect, voice):
    if not (Config.OMI_APP_ENABLED and assistant and assistant.memory):
        return None
    from .omi.app_server import BasiraOmiApp, OmiAppServer
    missing = OmiAppServer.missing_requirements()
    if missing:
        print(f"[OmiApp] Disabled — set env vars: {', '.join(missing)}")
        return None
    return OmiAppServer(BasiraOmiApp(assistant.memory, detect, voice))


def main():
    # Arabic transcripts must never crash a thread when stdout is a cp1252 pipe/log
    for stream_ in (sys.stdout, sys.stderr):
        stream_.reconfigure(errors="replace")

    print("=" * 50)
    print("  Smart Glasses — Phase 1 Starting...")
    print(f"  Camera : {'Pi camera' if Config.FRAME_SOURCE == 'picamera' else Config.STREAM_URL}")
    print(f"  Language: {Config.LANGUAGE}")
    print(f"  Features: Color + Emotion + Currency + Danger Zone")
    if Config.ASSISTANT_ENABLED:
        print(f"  AI     : Describe + Read + Ask + Memory ({Config.VISION_MODEL})")
    print("=" * 50)

    voice     = VoiceEngine()
    stream    = make_frame_source()
    detect    = DetectorThread(stream, voice)
    assistant = Assistant(stream, detect, voice) if Config.ASSISTANT_ENABLED else None
    if Config.HEADLESS:
        from .core.headless import HeadlessLoop
        display = HeadlessLoop(stream, detect, voice, assistant)
    else:
        display = DisplayLoop(stream, detect, voice, assistant)
    faces     = _make_faces(assistant, stream, detect, voice)
    mobile    = _make_mobile_api(assistant, voice)
    omi       = _make_omi(assistant, voice)
    commands  = _make_voice_commands(assistant, voice)
    omi_sync  = _make_omi_sync(assistant)
    omi_app   = _make_omi_app(assistant, detect, voice)

    stream.start()
    detect.start()
    voice.start()
    if assistant:
        assistant.start()
    if faces:
        faces.start()
    if mobile:
        try:
            mobile.start()
        except OSError as e:
            print(f"[MobileAPI] Could not start on port {Config.MOBILE_API_PORT}: {e}")
            mobile = None
    if omi:
        omi.start()
    if commands:
        commands.start()
    if omi_sync:
        omi_sync.start()
    if omi_app:
        omi_app.start()

    print("Press Q to quit | S for scene summary | M to mute")
    if assistant:
        print("AI: D describe | R read text | A ask by voice | T today's recap")
    if commands:
        print("Voice: \"what's in front of me\" | \"read this\" | \"who is this\" | \"Basira, <question>\"")
        print("Faces: \"Basira, remember this is <name>\" | \"Basira, forget <name>\" | \"who do you know\"")
    print()
    display.run()   # blocks until Q pressed (or Ctrl+C / SIGTERM when headless)

    if omi_sync:
        omi_sync.stop()   # before assistant.stop() closes the memory database
    if omi_app:
        omi_app.stop()
    if faces:
        faces.stop()
    if mobile:
        mobile.stop()

    stream.stop()
    detect.stop()
    voice.stop()
    if assistant:
        assistant.stop()
    if commands:
        commands.stop()
    if omi:
        omi.stop()
    print("Stopped.")


if __name__ == "__main__":
    main()
