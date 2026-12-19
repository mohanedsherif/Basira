"""
Smart Glasses for Visually Impaired
Main entry point
"""

import os
import sys
import time

from .control.buttons import ButtonPanel
from .camera.sources import create_camera
from .control.controller import Controller
from .perception.detector import DetectorThread
from .control.headless import HeadlessLoop
from .speech.voice import VoiceEngine
from .speech import phrases
from .config import Config
from . import settings_store
from .inference.model_manager import ModelUnavailableError
from .services.sos import SosService


def display_available():
    """A window needs both the setting and a display server; cv2.imshow aborts the whole
    process without one, so a Pi with no monitor must take the headless path."""
    if not Config.DISPLAY:
        return False
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return True


def main():
    problems = Config.validate()
    if problems:
        print("[Config] Invalid configuration:")
        for p in problems:
            print(f"  - {p}")
        raise SystemExit(2)
    restored = settings_store.restore()
    if restored:
        print(f"[Settings] Restored from {Config.SETTINGS_FILE}: {restored}")

    show_window = display_available()
    print("=" * 50)
    print("  Smart Glasses — Starting...")
    print(f"  Profile: {Config.PROFILE}  Camera: {Config.CAMERA_BACKEND} "
          f"{Config.CAMERA_SOURCE or Config.STREAM_URL}")
    print(f"  Model  : {Config.MODEL_PATH} (backend={Config.MODEL_BACKEND}, "
          f"threads={Config.INFERENCE_THREADS or 'auto'})")
    print(f"  Language: {Config.LANGUAGE}")
    print(f"  Input  : {Config.INPUT_SIZE}px on {Config.DEVICE}")
    print(f"  Low latency: {'on' if Config.LOW_LATENCY else 'off'}")
    print(f"  Mode   : {'window' if show_window else 'headless'}")
    print(
        "  Features: "
        f"Color={'on' if Config.COLOR_DETECTION else 'off'} + "
        f"Clothing color (prototype)={'on' if Config.CLOTHING_COLOR_ENABLED else 'off'} + "
        f"Emotion={'on' if Config.EMOTION_DETECTION else 'off'} + "
        f"Face recognition={'on' if Config.FACE_RECOGNITION else 'off'} + "
        f"Currency={'on' if Config.CURRENCY_DETECTION else 'off'} + "
        f"Depth={'on' if Config.DEPTH_ESTIMATION else 'off'} + "
        "Danger Zone=on"
    )
    print("=" * 50)

    voice   = VoiceEngine()
    camera  = create_camera()
    detect  = DetectorThread(camera, voice)
    sos     = SosService()
    control = Controller(camera, detect, voice, sos)
    sos._on_change = control.on_sos_change
    buttons = ButtonPanel(control)
    api     = None
    assistant = None
    exit_code = 0

    try:
        # Voice first, so a failure below can be announced rather than only printed.
        voice.start()
        sos.start()
        camera.start()
        detect.start()
        buttons.start()
        if Config.API_ENABLED:
            from .api.server import ApiServer
            from .voice_assistant.assistant import VoiceAssistant
            # Always created: when off or misconfigured it says why on GET /voice.
            assistant = VoiceAssistant(control)
            problems = assistant.problems()
            print("[VoiceAssistant] " + ("ready" if not problems else "unavailable: " + "; ".join(problems)))
            api = ApiServer(control, voice_assistant=assistant)
            api.start()

        if show_window:
            from .control.display import DisplayLoop
            print("Press Q to quit | S for scene summary | M to mute\n")
            DisplayLoop(camera, detect, voice, control).run()   # blocks until Q pressed
        else:
            HeadlessLoop(camera, detect, voice,
                         health_checks=[lambda: not getattr(camera, "reader_stuck", False)]
                         + ([lambda: api.alive] if api else [])).run()
    except TimeoutError as e:
        print(f"[Startup] {e}")
        exit_code = 1
    except ModelUnavailableError as e:
        print("[Startup] OBSTACLE DETECTION UNAVAILABLE — not starting.")
        for err in e.errors:
            print(f"  - {err}")
        voice.say(*phrases.DETECTION_DOWN, "danger")
        time.sleep(4.0)      # let the warning finish before the process goes away
        exit_code = 1
    except RuntimeError as e:
        print(f"[Startup] {e}")
        voice.say(*phrases.CAMERA_DOWN, "danger")
        time.sleep(4.0)
        exit_code = 1
    finally:
        if api:
            api.stop()
        if assistant:
            assistant.close()
        buttons.stop()
        detect.stop()
        camera.stop()
        control.close()
        sos.stop()
        voice.stop()
        print("Stopped.")
    if detect.still_running:
        # The detector is still inside NCNN/torch native code (a model load or inference).
        # Interpreter shutdown under it aborts with "terminate called without an active
        # exception", which systemd records as a crash. Everything above is already closed.
        print("[Shutdown] Detector still busy in native code; exiting without interpreter cleanup.")
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(exit_code)
    if exit_code:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
