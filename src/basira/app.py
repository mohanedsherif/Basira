"""
Basira entry point: builds every component from Config, starts them, and runs
the display (or headless) loop until the user quits.
"""

import sys

from .assistant import Assistant
from .camera import make_frame_source
from .config import Config
from .speech import VoiceEngine
from .ui.display import DisplayLoop
from .vision.detector import DetectorThread


def _make_sos(stream, voice):
    """SOS service (Telegram); without credentials it still runs and reports "unavailable"."""
    if not Config.SOS_ENABLED:
        print("[SOS] Disabled (BASIRA_SOS_ENABLED=false)")
        return None
    from .sos import make_sos_service
    try:
        return make_sos_service(stream, voice)
    except Exception as e:   # e.g. unwritable .runtime/: never take the rest of Basira down
        print(f"[SOS] Disabled — could not start: {type(e).__name__}: {e}")
        return None


def _make_voice_commands(assistant, voice, sos=None):
    """Hands-free voice commands; returns None (with a hint) if they can't run."""
    if not (Config.VOICE_COMMANDS_ENABLED and assistant):
        return None
    from .voice_command import VoiceCommandModule
    missing = VoiceCommandModule.missing_requirements()
    if missing:
        print(f"[VoiceCmd] Disabled — missing: {'; '.join(missing)}")
        return None
    return VoiceCommandModule(assistant, voice, speakers=_make_speakers(), sos=sos)


def _make_speakers():
    """Speaker identification for the voice pipeline (who said each sentence)."""
    if not Config.SPEAKER_ID_ENABLED:
        return None
    from .speech.speakers import SpeakerEngine
    if not SpeakerEngine.available():
        print("[Speakers] Disabled — pip install sherpa-onnx; python scripts/download_models.py")
        return None
    engine = SpeakerEngine()
    print(f"[Speakers] Ready — {len(engine.names())} voices saved, "
          f"wearer's voice {'learned' if engine.knows_wearer() else 'not learned yet'}")
    return engine


def _attach_conversations(assistant, voice):
    """Conversation memory and live translation, fed by the voice command pipeline."""
    from .conversations import ConversationRecorder, LiveTranslator
    if Config.CONVERSATIONS_ENABLED:
        assistant.conversations = ConversationRecorder(assistant.llm, memory=assistant.memory)
    assistant.translator = LiveTranslator(assistant.llm, voice)


def _make_faces(assistant, stream, detect, voice):
    """Face recognition engine + the watcher that announces known people."""
    if not (Config.FACE_RECOGNITION and assistant):
        return None
    from .vision.faces import FaceEngine, FaceWatcher
    if not FaceEngine.available():
        print("[Faces] Disabled — face models missing (python scripts/download_models.py)")
        return None
    assistant.faces = FaceEngine()
    print(f"[Faces] Ready — {len(assistant.faces.names())} people saved")
    if Config.FACE_ANNOUNCE:
        return FaceWatcher(assistant.faces, stream, detect, voice, assistant.memory)
    return None


def _make_mobile_api(assistant, voice, sos=None):
    faces = assistant.faces if assistant else None
    if not (Config.MOBILE_API_ENABLED and (faces or sos)):
        return None
    from .api.mobile import MobileApi, MobileApiServer
    return MobileApiServer(MobileApi(faces, assistant, voice, sos=sos))


def _make_omi(assistant, voice, sos=None):
    """Omi device (BLE): button/battery controls and Omi Glass snapshots. Returns (device, controls)."""
    if not Config.OMI_ENABLED:
        return None, None
    import importlib.util
    missing = [m for m in ("bleak", "opuslib") if importlib.util.find_spec(m) is None]
    if missing:
        print(f"[Omi] Disabled — pip install {' '.join(missing)}")
        return None, None
    from .omi.controls import OmiControls
    from .omi.device import get_device
    device = get_device()
    controls = OmiControls(device, assistant, voice, sos=sos)
    if assistant and Config.SNAPSHOT_SOURCE == "omi_glass":
        from .omi.photo import OmiPhotoClient
        assistant.snapshot_provider = OmiPhotoClient(device).capture
    return device, controls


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
    print("  Features: Color + Emotion + Currency + Danger Zone")
    if Config.ASSISTANT_ENABLED:
        print(f"  AI     : Describe + Read + Ask + Memory ({Config.VISION_MODEL})")
    print("=" * 50)

    voice     = VoiceEngine()
    stream    = make_frame_source()
    detect    = DetectorThread(stream, voice)
    assistant = Assistant(stream, detect, voice) if Config.ASSISTANT_ENABLED else None
    sos       = _make_sos(stream, voice)
    if assistant:
        assistant.sos = sos
    if Config.HEADLESS:
        from .ui.headless import HeadlessLoop
        display = HeadlessLoop(stream, detect, voice, assistant, sos=sos)
    else:
        display = DisplayLoop(stream, detect, voice, assistant)
    faces     = _make_faces(assistant, stream, detect, voice)
    mobile    = _make_mobile_api(assistant, voice, sos)
    omi, omi_controls = _make_omi(assistant, voice, sos)
    commands  = _make_voice_commands(assistant, voice, sos)
    if commands:
        _attach_conversations(assistant, voice)
    omi_sync  = _make_omi_sync(assistant)
    omi_app   = _make_omi_app(assistant, detect, voice)

    stream.start()
    detect.start()
    voice.start()
    if sos:
        sos.start()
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
        if assistant.conversations:
            assistant.conversations.start()
        assistant.translator.start()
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
        print("Voices: \"Basira, learn my voice\" | \"Basira, remember this voice is <name>\" | \"who is talking\"")
        print("Also: \"what do I need to do\" | \"Basira, done with <task>\" | \"Basira, translate\"")
    if sos:
        print("SOS: \"Basira, help\" | \"يا بصيرة، إلحقني\" | long press the button | SOS in the mobile app")
    print()
    display.run()   # blocks until Q pressed (or Ctrl+C / SIGTERM when headless)

    if commands:
        commands.stop()
        if assistant.conversations:
            assistant.conversations.stop()   # saves the current conversation for next start
        assistant.translator.stop()
    if omi_sync:
        omi_sync.stop()   # before assistant.stop() closes the memory database
    if omi_app:
        omi_app.stop()
    if faces:
        faces.stop()
    if mobile:
        mobile.stop()

    if omi_controls:
        omi_controls.close()
    if sos:
        sos.stop()   # waits briefly for a delivery in progress; unfinished ones are reconciled next start

    stream.stop()
    detect.stop()
    voice.stop()
    if assistant:
        assistant.stop()
    if omi:
        omi.stop()
    print("Stopped.")


if __name__ == "__main__":
    main()
