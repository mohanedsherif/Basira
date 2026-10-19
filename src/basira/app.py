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


def _make_obstacles(voice):
    """Depth-based obstacle warning (MiDaS); None, loudly, if the model is missing."""
    if not Config.OBSTACLE_WARNING:
        print("[Obstacles] Disabled (OBSTACLE_WARNING = False)")
        return None
    from .vision.obstacles import DepthEstimator, ObstacleMonitor
    if not DepthEstimator.available():
        print("[Obstacles] !! OBSTACLE WARNING OFF — depth model missing "
              "(python scripts/download_models.py)")
        return None
    try:
        estimator = DepthEstimator()
    except Exception as e:   # e.g. a truncated download
        print(f"[Obstacles] !! OBSTACLE WARNING OFF — could not load the depth model: {e}")
        return None
    print(f"[Obstacles] Ready — warn ahead within {Config.OBSTACLE_WARN_M} m, "
          f"stop within {Config.OBSTACLE_STOP_M} m")
    return ObstacleMonitor(estimator, voice)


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


def _attach_ocr(assistant, sos=None):
    """Offline text reading for "read this"; without Tesseract, "read" keeps using the vision LLM."""
    if not assistant:
        return
    if sos:
        sos.add_trigger_listener(assistant.preempt_for_sos)   # SOS stops reading aloud / OCR at once
    if Config.OCR_ENGINE == "llm":
        print("[OCR] Off (OCR_ENGINE = 'llm') — 'read' uses the vision LLM")
        return
    from .vision.ocr_engines import make_engine
    from .vision.ocr_service import OcrService
    engine = make_engine()
    if engine is None:
        print("[OCR] Tesseract not found — 'read' falls back to the vision LLM (no confidence, may guess). "
              "Install: sudo apt install tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng")
        return
    languages, missing = engine.languages()
    assistant.ocr = OcrService(engine)
    print(f"[OCR] Ready — {engine.version()}, languages {'+'.join(languages)}"
          + (f" (missing: {', '.join(m.split(':')[1] for m in missing)})" if missing else ""))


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
    if assistant:
        assistant.battery_provider = lambda: device.battery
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


def _safe_call(name, obj, method="stop"):
    if obj is None:
        return
    try:
        getattr(obj, method)()
    except Exception as exc:
        print(f"[Shutdown] {name} failed: {type(exc).__name__}: {exc}")


def _cleanup_runtime(*, commands, assistant, omi_sync, omi_app, faces, mobile,
                     omi_controls, sos, stream, detect, voice, omi):
    """Best-effort reverse-order teardown; one broken component cannot block the rest."""
    _safe_call("voice commands", commands)
    if commands and assistant:
        _safe_call("conversations", getattr(assistant, "conversations", None))
        _safe_call("translator", getattr(assistant, "translator", None))
    _safe_call("Omi sync", omi_sync)
    _safe_call("Omi app", omi_app)
    _safe_call("face watcher", faces)
    _safe_call("mobile API", mobile)
    _safe_call("Omi controls", omi_controls, "close")
    _safe_call("SOS", sos)
    _safe_call("camera", stream)
    _safe_call("detector", detect)
    _safe_call("voice", voice)
    _safe_call("assistant", assistant)
    _safe_call("Omi device", omi)


def _start_runtime(*, stream, detect, voice, sos, assistant, faces, mobile, omi,
                   commands, omi_sync, omi_app, display):
    """Start all workers and enter the UI. The caller owns unconditional cleanup."""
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
        except OSError as exc:
            print(f"[MobileAPI] Could not start on port {Config.MOBILE_API_PORT}: {exc}")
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
    display.run()


def main():
    # Arabic transcripts must never crash a thread when stdout is a cp1252 pipe/log
    for stream_ in (sys.stdout, sys.stderr):
        stream_.reconfigure(errors="replace")

    print("=" * 50)
    print("  Smart Glasses — Phase 1 Starting...")
    print(f"  Camera : {'Pi camera' if Config.FRAME_SOURCE == 'picamera' else Config.STREAM_URL}")
    print(f"  Language: {Config.LANGUAGE}")
    print("  Distance: " + ("calibrated (still estimates)" if Config.DISTANCE_CALIBRATED else
                            "NOT calibrated — rough estimates (python -m basira.tools.calibrate --help)"))
    print("  Features: Color + Emotion + Currency + Danger Zone + Obstacles")
    if Config.ASSISTANT_ENABLED:
        print(f"  AI     : Describe + Read + Ask + Memory ({Config.VISION_MODEL})")
    print("=" * 50)

    voice     = VoiceEngine()
    stream    = make_frame_source()
    detect    = DetectorThread(stream, voice, obstacles=_make_obstacles(voice))
    assistant = Assistant(stream, detect, voice) if Config.ASSISTANT_ENABLED else None
    sos       = _make_sos(stream, voice)
    if assistant:
        assistant.sos = sos
    _attach_ocr(assistant, sos)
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

    print("Press Q to quit | S for scene summary | M to mute")
    if assistant:
        print("AI: D describe | R read text | X stop reading | A ask by voice | T today's recap")
    if commands:
        print("Voice: \"what's in front of me\" | \"read this\" | \"who is this\" | \"Basira, <question>\"")
        print("Reading: \"stop reading\" | \"continue reading\" | \"read again\" | \"read slowly\" | "
              "\"read next paragraph\" | \"وقف القراءة\" | \"عيد الكلام\"")
        print("Faces: \"Basira, remember this is <name>\" | \"Basira, forget <name>\" | \"who do you know\"")
        print("Voices: \"Basira, learn my voice\" | \"Basira, remember this voice is <name>\" | \"who is talking\"")
        print("Also: \"what do I need to do\" | \"Basira, done with <task>\" | \"Basira, translate\"")
    if sos:
        print("SOS: \"Basira, help\" | \"يا بصيرة، إلحقني\" | long press the button | SOS in the mobile app")
    print()
    parts = dict(commands=commands, assistant=assistant, omi_sync=omi_sync,
                 omi_app=omi_app, faces=faces, mobile=mobile,
                 omi_controls=omi_controls, sos=sos, stream=stream,
                 detect=detect, voice=voice, omi=omi)
    try:
        _start_runtime(stream=stream, detect=detect, voice=voice, sos=sos,
                       assistant=assistant, faces=faces, mobile=mobile, omi=omi,
                       commands=commands, omi_sync=omi_sync, omi_app=omi_app,
                       display=display)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        _cleanup_runtime(**parts)
    print("Stopped.")


if __name__ == "__main__":
    main()
