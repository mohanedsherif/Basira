"""
Basira runtime configuration.
"""

import os
import re
from urllib.parse import urlsplit
from pathlib import Path

from .env import PROFILES, load_environment, profile_path

PROFILE = load_environment(Path(__file__).resolve().parents[2])


OCR_PROVIDERS = ("pi_easyocr", "mobile_cloud", "mobile", "off")   # "mobile": old name of mobile_cloud


def _env_bool(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_path(name, default, root):
    """Path from env; relative paths resolve against the CWD first, then the project root."""
    value = os.getenv(name)
    if not value:
        return str(default)
    p = Path(value)
    if not p.is_absolute() and not p.exists():
        p = root / p
    return str(p)


def _env_origins(name):
    """Comma-separated web origins. Empty means browser CORS stays disabled."""
    return tuple(origin.strip().rstrip("/") for origin in os.getenv(name, "").split(",") if origin.strip())


def _valid_origin(origin):
    """An HTTP Origin has a scheme and host, but no path, query, or credentials."""
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    return (
        parsed.scheme in ("http", "https") and bool(parsed.netloc) and
        not parsed.username and not parsed.password and
        parsed.path in ("", "/") and not parsed.query and not parsed.fragment
    )


class Config:
    PROFILE      = PROFILE
    PROJECT_ROOT = Path(__file__).resolve().parents[2]
    # Runtime data (faces, SOS database, caches) and models can live outside the code
    # directory, so a deployment can replace the code without touching them.
    RUNTIME_DIR  = Path(_env_path("BASIRA_RUNTIME_DIR", PROJECT_ROOT / ".runtime", PROJECT_ROOT))
    MODELS_DIR   = Path(_env_path("BASIRA_MODELS_DIR", PROJECT_ROOT / "models", PROJECT_ROOT))

    # Default to fast obstacle alerts. Extra features can be re-enabled with env vars.
    LOW_LATENCY = _env_bool("BASIRA_LOW_LATENCY", True)

    # ── Camera ────────────────────────────────────────
    # picamera2 (CSI), opencv (webcam/video), images, synthetic, mjpeg (ESP32) or auto.
    CAMERA_BACKEND      = os.getenv("BASIRA_CAMERA_BACKEND", "auto")
    CAMERA_SOURCE       = os.getenv("BASIRA_CAMERA_SOURCE", "")      # webcam index, video file, image folder
    CAMERA_LOOP         = _env_bool("BASIRA_CAMERA_LOOP", True)      # replay recordings forever
    CAMERA_WIDTH        = _env_int("BASIRA_CAMERA_WIDTH", 640)
    CAMERA_HEIGHT       = _env_int("BASIRA_CAMERA_HEIGHT", 480)
    CAMERA_FPS          = _env_int("BASIRA_CAMERA_FPS", 30)
    CAMERA_NUM          = _env_int("BASIRA_CAMERA_NUM", 0)           # CSI port index
    # CSI image rotation in degrees, 0 or 180 (libcamera Transform: 180 = hflip + vflip). The
    # glasses mount the IMX708 upside down, so 180 is the default; the Pi has run this way since
    # the field fix on release 112ff6b. Applies to live video and OCR stills alike.
    CAMERA_ROTATION     = _env_int("BASIRA_CAMERA_ROTATION", 180)
    # CSI sensor mode, e.g. 2304x1296. Empty: libcamera picks the mode nearest the output size,
    # which on the IMX708 is 1536x864, a centre CROP of the sensor (about 2/3 of the full view).
    # 2304x1296 reads the whole sensor (binned): a wider view and the spec focal ratio 1.31.
    CAMERA_SENSOR_SIZE  = os.getenv("BASIRA_CAMERA_SENSOR_SIZE", "").strip().lower()
    CAMERA_STILL_WIDTH  = _env_int("BASIRA_CAMERA_STILL_WIDTH", 2304)   # OCR stills
    CAMERA_STILL_HEIGHT = _env_int("BASIRA_CAMERA_STILL_HEIGHT", 1296)
    CAMERA_READ_TIMEOUT = _env_float("BASIRA_CAMERA_READ_TIMEOUT", 2.0)
    CAMERA_RETRY_DELAY  = _env_float("BASIRA_CAMERA_RETRY_DELAY", 0.5)
    # No new frame for this long: tell the user obstacle warnings have stopped.
    CAMERA_STALL_SECONDS = _env_float("BASIRA_CAMERA_STALL_SECONDS", 3.0)
    CAMERA_WARNING_REPEAT = _env_float("BASIRA_CAMERA_WARNING_REPEAT", 30.0)

    # Debug window. Off on a headless Pi, where cv2.imshow would abort the process.
    DISPLAY = _env_bool("BASIRA_DISPLAY", True)

    # ── ESP32-CAM ─────────────────────────────────────
    STREAM_URL             = os.getenv("BASIRA_STREAM_URL", "")
    STREAM_CONNECT_TIMEOUT = _env_float("BASIRA_STREAM_CONNECT_TIMEOUT", 1.0)
    STREAM_READ_TIMEOUT    = _env_float("BASIRA_STREAM_READ_TIMEOUT", 2.0 if LOW_LATENCY else 15.0)
    STREAM_RETRY_DELAY     = _env_float("BASIRA_STREAM_RETRY_DELAY", 0.25 if LOW_LATENCY else 2.0)
    FIRST_FRAME_TIMEOUT    = _env_float("BASIRA_FIRST_FRAME_TIMEOUT", 5.0)
    CHUNK_SIZE             = _env_int("BASIRA_CHUNK_SIZE", 4096 if LOW_LATENCY else 8192)
    AUTO_CONFIGURE_CAMERA  = _env_bool("BASIRA_AUTO_CONFIGURE_CAMERA", True)
    CAMERA_CONTROL_URL     = os.getenv("BASIRA_CAMERA_CONTROL_URL", "")
    CAMERA_FRAMESIZE       = _env_int("BASIRA_CAMERA_FRAMESIZE", 3 if LOW_LATENCY else 4)
    CAMERA_JPEG_QUALITY    = _env_int("BASIRA_CAMERA_JPEG_QUALITY", 25 if LOW_LATENCY else 12)

    # ── On-demand OCR ──
    # ESP32 camera frame-size enum: 8=SVGA (800x600), 9=XGA (1024x768).
    OCR_ENABLED            = _env_bool("BASIRA_OCR_ENABLED", True)
    OCR_CAMERA_FRAMESIZE   = _env_int("BASIRA_OCR_CAMERA_FRAMESIZE", 8)
    OCR_CAMERA_JPEG_QUALITY = _env_int("BASIRA_OCR_CAMERA_JPEG_QUALITY", 10)
    OCR_CAPTURE_URL        = os.getenv("BASIRA_OCR_CAPTURE_URL", "")
    OCR_MIN_CONFIDENCE     = _env_float("BASIRA_OCR_MIN_CONFIDENCE", 0.40)
    # Only bounds the ESP32 HTTP still capture (camera/streamer.py). It does NOT bound EasyOCR
    # inference, which cannot be interrupted once started (measured 8-49 s on the Pi 5).
    OCR_TIMEOUT             = _env_float("BASIRA_OCR_TIMEOUT", 12.0)
    # Who reads the text (docs: audit_reports/MOBILE_OCR_*):
    #   pi_easyocr  EasyOCR on the Pi (the deployed behaviour; EXPERIMENTAL: slow, weak handwriting)
    #   mobile_cloud  three fresh stills go to the paired phone, which sends them to the BASIRA
    #                 cloud OCR backend (OpenAI vision); the text comes back and Piper speaks it.
    #                 Needs the app open, cloud reading switched on in the app, and internet.
    #                 "mobile" is accepted as the old name of the same thing.
    #   off         reading disabled (same as BASIRA_OCR_ENABLED=false)
    # The default keeps the deployed behaviour until the phone path is validated on hardware.
    # EasyOCR never runs in mobile_cloud mode, not even as a fallback.
    OCR_PROVIDER            = os.getenv("BASIRA_OCR_PROVIDER", "pi_easyocr").strip().lower()
    # A whole phone OCR job, from the request to the result. Past it the user hears "did not
    # finish in time" rather than waiting indefinitely.
    # Cloud budget: phone download ~2 s + upload and OpenAI (backend limit 25 s) + submit.
    OCR_JOB_TIMEOUT         = _env_float("BASIRA_OCR_JOB_TIMEOUT", 45.0)
    OCR_CLAIM_SECONDS       = _env_float("BASIRA_OCR_CLAIM_SECONDS", 40.0)   # a phone's claim lapses
    OCR_MAX_ATTEMPTS        = _env_int("BASIRA_OCR_MAX_ATTEMPTS", 2)          # claims per job
    OCR_WORKER_STALE_SECONDS = _env_float("BASIRA_OCR_WORKER_STALE_SECONDS", 20.0)
    OCR_MAX_REQUESTS_PER_MINUTE = _env_int("BASIRA_OCR_MAX_REQUESTS_PER_MINUTE", 6)
    OCR_JPEG_QUALITY        = _env_int("BASIRA_OCR_JPEG_QUALITY", 90)
    # Photographs per reading (mobile_cloud). They are taken in ONE still-mode session (one mode
    # switch out and one back), this many milliseconds apart, so the model can compare them.
    # Resolution: BASIRA_CAMERA_STILL_WIDTH x BASIRA_CAMERA_STILL_HEIGHT (2304x1296).
    OCR_CAPTURE_COUNT       = _env_int("BASIRA_OCR_CAPTURE_COUNT", 3)
    OCR_CAPTURE_INTERVAL_MS = _env_int("BASIRA_OCR_CAPTURE_INTERVAL_MS", 500)
    OCR_MAX_IMAGE_BYTES     = _env_int("BASIRA_OCR_MAX_IMAGE_BYTES", 3 * 1024 * 1024)
    # Legacy (native phone OCR with an optional cloud fallback). Not used by mobile_cloud, where
    # choosing the provider on the glasses AND switching cloud reading on in the app is the consent.
    OCR_ALLOW_CLOUD         = _env_bool("BASIRA_OCR_ALLOW_CLOUD", False)
    # Autofocus before an OCR still (Camera Module 3). Bounded wait, then capture anyway.
    OCR_AUTOFOCUS           = _env_bool("BASIRA_OCR_AUTOFOCUS", True)
    OCR_AUTOFOCUS_TIMEOUT   = _env_float("BASIRA_OCR_AUTOFOCUS_TIMEOUT", 1.5)
    OCR_CAPTURE_TIMEOUT     = _env_float("BASIRA_OCR_CAPTURE_TIMEOUT", 5.0)
    OCR_MAX_SPOKEN_CHARS    = _env_int("BASIRA_OCR_MAX_SPOKEN_CHARS", 800)

    # ── YOLO ──────────────────────────────────────────
    MODEL_PATH      = _env_path(
        "BASIRA_MODEL_PATH", MODELS_DIR / "yolo11n.pt", PROJECT_ROOT,
    )
    # Chosen on held-out COCO images for 85%+ hazard precision. The old 0.85 stayed almost
    # silent: at 224 px it missed about 80% of near hazards (docs/performance_report.md).
    CONFIDENCE      = _env_float("BASIRA_CONFIDENCE", 0.40)
    INPUT_SIZE      = _env_int("BASIRA_INPUT_SIZE", 320)
    YOLO_EVERY_N    = _env_int("BASIRA_YOLO_EVERY_N", 4 if LOW_LATENCY else 2)
    MAX_DETECTIONS  = _env_int("BASIRA_MAX_DETECTIONS", 20)
    # A detection is spoken once seen in REQUIRED of the last WINDOW frames, or at once
    # above INSTANT_CONFIDENCE.
    ALERT_CONFIRM_WINDOW     = _env_int("BASIRA_ALERT_CONFIRM_WINDOW", 3)
    ALERT_CONFIRM_REQUIRED   = _env_int("BASIRA_ALERT_CONFIRM_REQUIRED", 2)
    ALERT_INSTANT_CONFIDENCE = _env_float("BASIRA_ALERT_INSTANT_CONFIDENCE", 0.70)
    DEVICE          = os.getenv("BASIRA_DEVICE", "auto")     # "auto", "cuda", or "cpu" (PyTorch only)
    DETECT_OBJECTS  = os.getenv("BASIRA_DETECT_OBJECTS", "").strip()

    # ── Inference runtime (Phase 04) ──────────────────
    # "auto" picks the runtime from the model path: .pt, .onnx, *_ncnn_model/, .tflite
    MODEL_BACKEND          = os.getenv("BASIRA_MODEL_BACKEND", "auto")
    INFERENCE_THREADS      = _env_int("BASIRA_INFERENCE_THREADS", 0)          # 0 = runtime default
    # Minimum seconds between inferences; defaults to the legacy YOLO_EVERY_N pacing.
    INFERENCE_INTERVAL     = _env_float("BASIRA_INFERENCE_INTERVAL", YOLO_EVERY_N * 0.033)
    MODEL_WARMUP_RUNS      = _env_int("BASIRA_MODEL_WARMUP_RUNS", 3)
    ENABLE_MODEL_FALLBACK  = _env_bool("BASIRA_ENABLE_MODEL_FALLBACK", True)
    FALLBACK_MODEL_PATH    = _env_path(
        "BASIRA_FALLBACK_MODEL_PATH", MODELS_DIR / "yolo11n.pt", PROJECT_ROOT,
    )
    MAX_INFERENCE_FAILURES = _env_int("BASIRA_MAX_INFERENCE_FAILURES", 5)
    DETECTOR_HANG_SECONDS  = _env_float("BASIRA_DETECTOR_HANG_SECONDS", 20.0)  # then systemd restarts it
    INFERENCE_TIMEOUT_MS   = _env_float("BASIRA_INFERENCE_TIMEOUT_MS", 1500)  # slower = stale result
    # Frames older than this (seconds since decode) never trigger spoken alerts.
    MAX_FRAME_AGE          = _env_float("BASIRA_MAX_FRAME_AGE", 1.0)
    PERFORMANCE_LOGGING    = _env_bool("BASIRA_PERFORMANCE_LOGGING", False)
    PERFORMANCE_LOG_INTERVAL = _env_float("BASIRA_PERFORMANCE_LOG_INTERVAL", 10.0)
    THERMAL_SOFT_LIMIT     = _env_float("BASIRA_THERMAL_SOFT_LIMIT", 80.0)    # °C; halves inference rate above

    # ── Voice ─────────────────────────────────────────
    VOICE_EN        = "en-US-JennyNeural"
    VOICE_AR        = "ar-EG-SalmaNeural"
    VOICE_RATE      = os.getenv("BASIRA_VOICE_RATE", "+10%")
    # auto = offline engines in order (piper, espeak-ng, Windows SAPI). "null" stays silent.
    TTS_ENGINE      = os.getenv("BASIRA_TTS_ENGINE", "auto")
    TTS_ALLOW_CLOUD = _env_bool("BASIRA_TTS_ALLOW_CLOUD", False)     # edge-tts/gTTS need internet
    PIPER_VOICE_DIR = _env_path("BASIRA_PIPER_VOICE_DIR", MODELS_DIR / "piper", PROJECT_ROOT)
    PIPER_VOICE_EN  = os.getenv("BASIRA_PIPER_VOICE_EN", "en_US-lessac-medium")
    PIPER_VOICE_AR  = os.getenv("BASIRA_PIPER_VOICE_AR", "ar_JO-kareem-medium")
    AUDIO_OUTPUT    = os.getenv("BASIRA_AUDIO_OUTPUT", "pygame")     # pygame or null
    AUDIO_RETRY_SECONDS = _env_float("BASIRA_AUDIO_RETRY_SECONDS", 5.0)
    SPEECH_TTL      = _env_float("BASIRA_SPEECH_TTL", 2.0)           # alerts older than this are dropped
    DANGER_TTL      = _env_float("BASIRA_DANGER_TTL", 5.0)
    SYSTEM_TTL      = _env_float("BASIRA_SYSTEM_TTL", 15.0)          # camera/detection/SOS status messages
    READING_TTL     = _env_float("BASIRA_READING_TTL", 300.0)        # OCR and scene text
    AUDIO_CACHE_DIR = str(RUNTIME_DIR / "audio_cache")
    AUDIO_CACHE_MAX_FILES = _env_int("BASIRA_AUDIO_CACHE_MAX_FILES", 600 if LOW_LATENCY else 1200)
    LANGUAGE        = os.getenv("BASIRA_LANGUAGE", "en" if LOW_LATENCY else "both")
    # Language, threshold and voice rate changed from the app survive restarts (settings_store.py)
    SETTINGS_FILE   = _env_path("BASIRA_SETTINGS_FILE", RUNTIME_DIR / "settings.json", PROJECT_ROOT)
    PREWARM_AUDIO   = _env_bool("BASIRA_PREWARM_AUDIO", not LOW_LATENCY)

    # ── Danger zone ───────────────────────────────────
    DANGER_ZONE_RATIO = 0.30   # box fills 30%+ of frame = urgent alert (danger and high classes)
    # Share of the frame at which each priority becomes "very close, stop". Furniture gets a
    # larger threshold than vehicles and people; low-priority objects (a cup, a phone in your
    # hand) never trigger it. Provisional values: tune them on head-mounted Pi footage.
    DANGER_ZONE_RATIOS = {"danger": DANGER_ZONE_RATIO, "high": DANGER_ZONE_RATIO, "medium": 0.40}
    DANGER_COOLDOWN   = 8      # seconds before the SAME hazard (object or label + direction) is repeated
    # Seconds between two danger alerts for the SAME kind of object (one object seen as two, or
    # crossing a third). A different hazard is never held back: the voice queue already plays
    # danger alerts one after the other, so they cannot overlap.
    DANGER_MIN_GAP    = 1.0
    # ── Event-based alerts (perception/alert_policy.py, docs/alert_policy.md) ──
    # On (default): an unchanged object is said once; it is said again only on a change (new
    # class, moved into the path, settled on a new side, close range entered again, box grown
    # markedly while close). Off: the earlier timer rules (DANGER_COOLDOWN and the per-object
    # cooldown repeat the same alert for an unchanged scene). Kept as a rollback switch.
    EVENT_ALERTS = _env_bool("BASIRA_EVENT_ALERTS", True)
    # Provisional values, chosen from the 7.6 Hz detector rate; tune on recorded Pi sequences.
    DANGER_EXIT_FACTOR       = 0.8   # close range ends below T * 0.8 ...
    DANGER_EXIT_SECONDS      = 1.0   # ... held this long (hysteresis: no enter/exit bursts)
    DANGER_ESCALATION_GROWTH = 1.5   # box share 1.5x the last spoken one, while close: say again
    DANGER_ESCALATION_FRAMES = 2
    # Timed reminder for an unchanged close object. 0 = none (the user asked for one alert per
    # unchanged scene; walking towards the object grows its box, which IS spoken again).
    DANGER_REMINDER_SECONDS  = _env_float("BASIRA_DANGER_REMINDER_SECONDS", 0.0)
    # An obstacle announcement that was not heard to the end (interrupted, expired, discarded) is due
    # again after this pause, and only on a fresh frame that still shows the object and still calls
    # for the same alert. Ordinary announcements double the pause up to 4 s; warnings do not.
    ALERT_RETRY_SECONDS      = _env_float("BASIRA_ALERT_RETRY_SECONDS", 1.0)
    DIRECTION_DWELL_SECONDS  = 0.6   # a new side must hold this long before it is announced
    DIRECTION_UPDATE_GAP     = 4.0   # at most one side update per object per this many seconds
    LABEL_DWELL_SECONDS      = 0.4   # a new class must hold this long (no person/dog ping-pong)
    ALERT_REASSOC_SECONDS    = 3.0   # a lost object re-detected within this is the same object
    APPROACH_CLEAR_SECONDS   = 1.0   # growth must stop this long before a new approach episode
    # ── Approach (box growth -> time to contact; perception/tracking.py) ──
    # Relative motion, no metres: an object whose image grows fast enough to reach the camera
    # within APPROACH_TTC_SECONDS, in the walking corridor, gets "Caution! <object> approaching".
    # Provisional until validated on recorded Pi sequences (see docs).
    APPROACH_WARNINGS   = _env_bool("BASIRA_APPROACH_WARNINGS", True)
    APPROACH_TTC_SECONDS = _env_float("BASIRA_APPROACH_TTC_SECONDS", 2.5)
    APPROACH_MIN_AREA   = 0.02         # ignore boxes smaller than 2% of the frame (far, noisy)
    APPROACH_PRIORITIES = ("danger", "high")   # vehicles, people, dogs; not furniture
    PATH_CORRIDOR       = (0.25, 0.75) # share of the width counted as the walking path

    # ── Hazard specialist (EXPERIMENTAL, off by default) ──
    # A second, separately trained detector for walking hazards COCO has no class for (stairs,
    # poles, manholes...), see scripts/models/train_hazard.py and docs/graduation_report.md.
    # The COCO model is never retrained, so nothing it detects is lost. The specialist's
    # labels are always spoken as "Possible ...", never trigger "Danger! very close" or approach
    # warnings (box-size rules were never validated for them), and only classes that passed the
    # held-out gate in HAZARD_REPORT are spoken at all. Empty path = off.
    HAZARD_MODEL_PATH   = _env_path("BASIRA_HAZARD_MODEL", "", PROJECT_ROOT) if os.getenv("BASIRA_HAZARD_MODEL") else ""
    HAZARD_INPUT_SIZE   = _env_int("BASIRA_HAZARD_INPUT_SIZE", 416)
    HAZARD_EVERY        = max(1, _env_int("BASIRA_HAZARD_EVERY", 2))   # run on every Nth detector frame
    HAZARD_CONFIDENCE   = _env_float("BASIRA_HAZARD_CONFIDENCE", 0.0)  # 0 = the value chosen in HAZARD_REPORT
    HAZARD_REPORT       = _env_path("BASIRA_HAZARD_REPORT", MODELS_DIR / "hazard" / "hazard_classes.json", PROJECT_ROOT)
    # Labels only the specialist produces. They exist in OBJECTS so wording, priority and the
    # "not detectable with this model" start-up log work as for every other class.
    EXPERIMENTAL_OBJECTS = ("stairs", "pole", "manhole", "guard rail", "trash bin", "traffic cone",
                            "traffic barrel", "plant pot", "electrical box", "bicycle rack", "tree")

    # ── Color detection ───────────────────────────────
    COLOR_DETECTION        = _env_bool("BASIRA_COLOR_DETECTION", not LOW_LATENCY)
    COLOR_DESCRIBE_OBJECTS = [
        "car", "motorcycle", "bicycle", "bus", "truck", "boat",
        "person", "chair", "couch", "backpack", "handbag", "suitcase",
        "umbrella", "bottle", "cup", "bowl",
    ]

    # ── Clothing colour of people (PROTOTYPE, off by default) ──
    # "Person ahead, wearing blue on top and black below". Colours from fixed regions of the
    # person box (no pose/segmentation model is installed), see perception/clothing_color.py and
    # docs/clothing_color.md. Not validated on real Pi camera frames: keep off until it is.
    # On, it replaces the whole-box "It's <colour>" for people (COLOR_DETECTION), and is said
    # once per person at low priority, never while or just after a danger warning.
    CLOTHING_COLOR_ENABLED     = _env_bool("BASIRA_CLOTHING_COLOR_ENABLED", False)
    CLOTHING_MIN_BOX_HEIGHT    = _env_float("BASIRA_CLOTHING_MIN_BOX_HEIGHT", 0.25)   # share of frame height
    CLOTHING_MIN_BRIGHTNESS    = _env_float("BASIRA_CLOTHING_MIN_BRIGHTNESS", 50.0)   # scene median V, 0-255
    CLOTHING_MIN_SHARE         = _env_float("BASIRA_CLOTHING_MIN_SHARE", 0.55)        # winning colour's share
    CLOTHING_MIN_MARGIN        = 0.25        # ... and its lead over the second colour
    CLOTHING_SAMPLE_SECONDS    = 0.3         # per person, at most one sample this often
    CLOTHING_CONFIRM_WINDOW    = 4           # a colour is said once it won
    CLOTHING_CONFIRM_REQUIRED  = 3           # ... this many of the last WINDOW samples
    CLOTHING_MAX_PEOPLE        = 2           # people sampled per frame (most urgent first)
    CLOTHING_QUIET_AFTER_DANGER = 3.0        # seconds after any danger alert with no clothing talk
    CLOTHING_REPEAT_SECONDS    = _env_float("BASIRA_CLOTHING_REPEAT_SECONDS", 60.0)  # same description again
    # "lab" (phase 1: cast correction, CIELAB references, background removal) or "hsv" (first
    # prototype). On held-out SYNTHETIC images "lab" had higher precision at every threshold
    # (0.62 vs 0.58 at share 0.55; benchmarks/results/clothing_color). Neither is near the 90 %
    # gate, so the feature itself stays OFF (CLOTHING_COLOR_ENABLED) until real-frame validation.
    CLOTHING_METHOD            = os.getenv("BASIRA_CLOTHING_METHOD", "lab").strip().lower()

    # ── Emotion detection ─────────────────────────────
    EMOTION_DETECTION  = _env_bool("BASIRA_EMOTION_DETECTION", False)
    EMOTION_MODEL_PATH = str(MODELS_DIR / "emotion_model.tflite")   # FER2013-based, 48x48 grayscale input

    # ── Face recognition (OpenCV YuNet + SFace) ──
    # The ONNX weights are model data, not Python dependencies.  Download them into
    # models/ (see README) before enabling recognition.
    FACE_RECOGNITION = _env_bool("BASIRA_FACE_RECOGNITION", False)
    FACE_DETECTOR_MODEL_PATH = os.getenv(
        "BASIRA_FACE_DETECTOR_MODEL_PATH",
        str(MODELS_DIR / "face_detection_yunet_2023mar.onnx"),
    )
    FACE_RECOGNIZER_MODEL_PATH = os.getenv(
        "BASIRA_FACE_RECOGNIZER_MODEL_PATH",
        str(MODELS_DIR / "face_recognition_sface_2021dec.onnx"),
    )
    FACE_DATABASE_DIR = RUNTIME_DIR / "faces"
    FACE_MATCH_THRESHOLD = _env_float("BASIRA_FACE_MATCH_THRESHOLD", 0.363)
    FACE_ANNOUNCEMENT_COOLDOWN = _env_float("BASIRA_FACE_ANNOUNCEMENT_COOLDOWN", 30.0)
    # A name that was not heard (dropped, expired, interrupted) is due again after this pause.
    FACE_ANNOUNCEMENT_RETRY = _env_float("BASIRA_FACE_ANNOUNCEMENT_RETRY", 1.0)
    FACE_MIN_SIZE = _env_int("BASIRA_FACE_MIN_SIZE", 20)
    # A match must lead the next enrolled person by this much, else it is "ambiguous" (no name).
    FACE_MATCH_MARGIN = _env_float("BASIRA_FACE_MATCH_MARGIN", 0.06)
    # Shorter side of the detected face box, pixels. Smaller faces are not recognised at all.
    # Untuned starting value: to be set from the consenting-participant test (FAR/FRR by size).
    FACE_MIN_FACE_PX = _env_int("BASIRA_FACE_MIN_FACE_PX", 40)
    # Identity is attached to a person TRACK (perception/face_identity.py), never a direction.
    FACE_CONFIRM_REQUIRED = _env_int("BASIRA_FACE_CONFIRM_REQUIRED", 2)   # agreeing recognitions...
    FACE_CONFIRM_WINDOW = _env_int("BASIRA_FACE_CONFIRM_WINDOW", 3)       # ...among the last N of a track
    FACE_RESULT_MAX_AGE = _env_float("BASIRA_FACE_RESULT_MAX_AGE", 1.5)   # s; older results are dropped
    FACE_RECHECK_SECONDS = _env_float("BASIRA_FACE_RECHECK_SECONDS", 2.0) # re-verify a named track
    # A person track unseen for longer than this may have been re-matched to someone else by the
    # IoU tracker, so its name is dropped. Must exceed the detector's frame interval on the Pi.
    FACE_REASSIGN_GAP = _env_float("BASIRA_FACE_REASSIGN_GAP", 0.5)
    # Hardware evaluation only (scripts/evaluation/face_eval.py): every identity event of the face
    # associator is appended to RUNTIME_DIR/face_eval/faces-<time>.jsonl. Holds enrolled names: off
    # by default, and the file stays on the Pi.
    FACE_EVAL_LOG = _env_bool("BASIRA_FACE_EVAL_LOG", False)
    FACE_CROSSING_IOU = 0.20       # two person boxes overlapping this much: identities dropped
    FACE_CROP_MAX_SHARED = 0.10    # face crop may share at most this much with another person
    FACE_EMOTION_TTL = 3.0         # s an emotion result stays attached to its track

    # ── Currency detection ────────────────────────────
    CURRENCY_DETECTION = _env_bool("BASIRA_CURRENCY_DETECTION", False)
    CURRENCY_COOLDOWN  = 5

    # ── Depth estimation (MiDaS v2.1 Small) ───────────
    # Finds walls/poles/unknown obstacles in the walking path and refines YOLO distances.
    # Runs in its own thread at most once per DEPTH_INTERVAL seconds. Pi 5 time per run: NOT
    # MEASURED (dev PC x86, TFLite, 2 threads: median 68 ms). EXPERIMENTAL: off until the
    # supervised walking validation passes (audit_reports/BASIRA_PHASE1_IMPLEMENTATION.md).
    DEPTH_ESTIMATION      = _env_bool("BASIRA_DEPTH_ESTIMATION", False)
    DEPTH_MODEL_PATH      = os.getenv(
        "BASIRA_DEPTH_MODEL_PATH",
        str(MODELS_DIR / "midas_v21_small_256.tflite"),
    )   # falls back to the .onnx with the same name if no TFLite runtime is installed
    DEPTH_INTERVAL        = _env_float("BASIRA_DEPTH_INTERVAL", 1.0)
    DEPTH_NEAR_THRESHOLD  = _env_float("BASIRA_DEPTH_NEAR_THRESHOLD", 0.25)  # cell 25%+ closer than its row
    DEPTH_THREADS         = _env_int("BASIRA_DEPTH_THREADS", 2)     # leave Pi cores for YOLO
    DEPTH_CONFIRM_RUNS    = _env_int("BASIRA_DEPTH_CONFIRM_RUNS", 2)  # consecutive hits before speaking
    # A map whose SOURCE FRAME is older than this is never used (age from capture, not from when
    # the worker finished). At 1.4 m/s walking, 0.6 s is 0.8 m of travel.
    DEPTH_MAX_AGE         = _env_float("BASIRA_DEPTH_MAX_AGE", 0.6)
    DEPTH_FUSION_MAX_AGE  = 0.25   # s; metric fusion (off) uses only nearly current maps
    DEPTH_OBSTACLE_COOLDOWN = 4
    DEPTH_FUSION_WEIGHT   = 0.4    # share of depth-based distance when height-based one exists
    # MiDaS is relative and scale-shift ambiguous, and each map is normalised per frame, so
    # turning it into metres is unvalidated. Off unless deliberately being evaluated.
    DEPTH_METRIC_FUSION   = _env_bool("BASIRA_DEPTH_METRIC_FUSION", False)

    # ── Objects: label -> (priority, en_text, ar_text, cooldown) ──
    OBJECTS = {
        "motorcycle":    ("danger", "Warning, motorcycle", "تحذير، دراجة نارية", 4),
        "airplane":      ("low",    "Airplane",            "طائرة",              20),
        "boat":          ("medium", "Boat",                "قارب",               15),
        "skateboard":    ("medium", "Skateboard",          "لوح تزلج",           10),
        "skis":          ("medium", "Skis",                "زلاجات",             12),
        "bird":          ("low",    "Bird",                "طائر",               15),
        "cow":           ("medium", "Cow",                 "بقرة",               12),
        "elephant":      ("medium", "Elephant",            "فيل",                12),
        "bear":          ("danger", "Warning, bear",       "تحذير، دب",           5),
        "parking meter": ("low",    "Parking meter",       "عداد انتظار",        20),
        "handbag":       ("low",    "Handbag",             "حقيبة يد",           20),
        "frisbee":       ("low",    "Frisbee",             "قرص طائر",           20),
        "wine glass":    ("low",    "Glass",               "كأس",                20),
        "fork":          ("low",    "Fork",                "شوكة",               20),
        "knife":         ("low",    "Knife",               "سكين",               20),
        "spoon":         ("low",    "Spoon",               "ملعقة",              20),
        "bowl":          ("low",    "Bowl",                "طبق عميق",           20),
        "banana":        ("low",    "Banana",              "موزة",               20),
        "apple":         ("low",    "Apple",               "تفاحة",              20),
        "sandwich":      ("low",    "Sandwich",            "ساندويتش",           20),
        "orange":        ("low",    "Orange",              "برتقالة",            20),
        "hot dog":       ("low",    "Hot dog",             "هوت دوج",            20),
        "pizza":         ("low",    "Pizza",               "بيتزا",              20),
        "person":        ("high",   "Person",             "شخص",               8),
        "car":           ("danger", "Warning, car",       "تحذير، سيارة",       4),
        "truck":         ("danger", "Warning, truck",     "تحذير، شاحنة",       4),
        "bus":           ("danger", "Warning, bus",       "تحذير، أتوبيس",      4),
        "motorbike":     ("danger", "Warning, motorbike", "تحذير، دراجة نارية", 4),
        "bicycle":       ("danger", "Warning, bicycle",   "تحذير، دراجة",       5),
        "train":         ("danger", "Warning, train",     "تحذير، قطار",        4),
        "chair":         ("medium", "Chair",              "كرسي",               12),
        "dining table":  ("medium", "Table",              "طاولة",              12),
        "door":          ("medium", "Door",               "باب",                10),
        "bed":           ("medium", "Bed",                "سرير",               15),
        "toilet":        ("medium", "Toilet",             "حمام",               15),
        "sink":          ("low",    "Sink",               "حوض",                20),
        "refrigerator":  ("low",    "Refrigerator",       "ثلاجة",              20),
        "couch":         ("medium", "Sofa",               "أريكة",              15),
        "tv":            ("low",    "TV screen",          "شاشة",               20),
        "laptop":        ("low",    "Laptop",             "لابتوب",             20),
        "cell phone":    ("low",    "Phone",              "هاتف",               20),
        "book":          ("low",    "Book",               "كتاب",               20),
        "bottle":        ("low",    "Bottle",             "زجاجة",              20),
        "cup":           ("low",    "Cup",                "كوب",                20),
        "backpack":      ("low",    "Backpack",           "شنطة",               20),
        "suitcase":      ("low",    "Suitcase",           "حقيبة سفر",          20),
        "umbrella":      ("low",    "Umbrella",           "شمسية",              20),
        # Experimental: produced only by the optional hazard specialist (HAZARD_MODEL_PATH).
        # Always worded "Possible ...": its accuracy is measured on photographs, not on the glasses.
        "stairs":        ("high",   "Possible stairs",          "درج محتمل",            8),
        "manhole":       ("high",   "Possible manhole",         "فتحة صرف محتملة",      8),
        "pole":          ("medium", "Possible pole",            "عمود محتمل",           10),
        "guard rail":    ("medium", "Possible railing",         "حاجز محتمل",           12),
        "trash bin":     ("medium", "Possible trash bin",       "سلة مهملات محتملة",    12),
        "traffic cone":  ("medium", "Possible traffic cone",    "قمع مروري محتمل",      12),
        "traffic barrel":("medium", "Possible traffic barrel",  "برميل مروري محتمل",    12),
        "plant pot":     ("medium", "Possible plant pot",       "أصيص نبات محتمل",      12),
        "electrical box":("medium", "Possible electrical box",  "صندوق كهرباء محتمل",   12),
        "bicycle rack":  ("medium", "Possible bicycle rack",    "حامل دراجات محتمل",    12),
        "tree":          ("medium", "Possible tree",            "شجرة محتملة",          12),
        "traffic light": ("high",   "Traffic light",      "إشارة مرور",          8),
        "stop sign":     ("high",   "Stop sign",          "لافتة توقف",          8),
        "fire hydrant":  ("medium", "Fire hydrant",       "صنبور إطفاء",         15),
        "bench":         ("low",    "Bench",              "مقعد",               20),
        "potted plant":  ("low",    "Plant",              "نبتة",               20),
        "sports ball":   ("medium", "Ball on ground",     "كرة على الأرض",       10),
        "dog":           ("high",   "Dog nearby",         "كلب قريب",            8),
        "cat":           ("low",    "Cat nearby",         "قطة قريبة",           15),
        "horse":         ("danger", "Warning, horse",     "تحذير، حصان",         5),
        "keyboard":      ("low",    "Keyboard",           "كيبورد",             20),
        "clock":         ("low",    "Clock",              "ساعة",               20),
    }

    # ── Distance estimation ────────────────────────────
    # Metres come from (1) a validated tape calibration (python -m basira.tools.calibrate), else
    # (2) the trained distance model + the lens data of the running camera. Otherwise none.
    # auto: metres only after a validated on-device check; model: also the unverified trained
    # model (experimental opt-in); off. See perception/distance.py.
    DISTANCE_MODE    = os.getenv("BASIRA_DISTANCE_MODE", "auto")
    # Re-announce an object's distance when it changed by this much (and at least this share)
    # since it was last said, for DISTANCE_DWELL_SECONDS. Provisional, not fitted to data.
    DISTANCE_CHANGE_M       = _env_float("BASIRA_DISTANCE_CHANGE_M", 1.0)
    DISTANCE_CHANGE_SHARE   = _env_float("BASIRA_DISTANCE_CHANGE_SHARE", 0.25)
    DISTANCE_DWELL_SECONDS  = _env_float("BASIRA_DISTANCE_DWELL_SECONDS", 0.6)
    # Effective heights learned from laser-measured street data (scripts/models/train_distance_model.py).
    # Used with the lens focal ratio when no tape calibration exists; classes that failed the
    # held-out test are never used.
    DISTANCE_MODEL_FILE = _env_path("BASIRA_DISTANCE_MODEL", MODELS_DIR / "distance" / "distance_model.json", PROJECT_ROOT)
    CALIBRATION_FILE = _env_path("BASIRA_CALIBRATION_FILE", RUNTIME_DIR / "camera_calibration.json", PROJECT_ROOT)
    REAL_HEIGHTS = {
        "motorcycle": 120, "train": 350, "boat": 150,
        "skateboard": 15, "skis": 10, "bird": 20,
        "cat": 30, "cow": 140, "elephant": 300,
        "bear": 150, "parking meter": 140, "bench": 90,
        "fire hydrant": 80, "backpack": 45, "handbag": 30,
        "suitcase": 60, "umbrella": 90, "sports ball": 22,
        "couch": 85, "bed": 60, "toilet": 80,
        "tv": 60, "laptop": 25, "cell phone": 15,
        "bottle": 25, "wine glass": 18, "cup": 12,
        "fork": 18, "knife": 20, "spoon": 18,
        "bowl": 10, "banana": 18, "apple": 8,
        "sandwich": 8, "orange": 8, "hot dog": 8,
        "pizza": 5, "potted plant": 50,
        "person": 170, "car": 150,  "truck": 300,
        "bus":    320, "chair": 90, "door":  200,
        "bicycle": 110, "motorbike": 120, "horse": 160,
        "dog": 50, "dining table": 75,
    }

    # ── Display ───────────────────────────────────────
    BOX_COLORS = {
        "danger": (0, 0, 255),
        "high":   (0, 140, 255),
        "medium": (0, 255, 255),
        "low":    (0, 255, 0),
    }
    WINDOW_NAME = "Smart Glasses — Phase 1"

    # ── Local control API (mobile app, buttons) ───────
    API_ENABLED = _env_bool("BASIRA_API_ENABLED", False)
    # 127.0.0.1: this machine only. "lan": every interface, but only clients with a private,
    # loopback or link-local address are served (the phone on the same Wi-Fi). Plain HTTP:
    # for a trusted private network only, never forwarded to the internet.
    API_HOST    = os.getenv("BASIRA_API_HOST", "127.0.0.1")
    API_PORT    = _env_int("BASIRA_API_PORT", 8765)
    API_TOKEN   = os.getenv("BASIRA_API_TOKEN", "")           # required on every request except /health, /pair
    API_PAIRING_SECONDS = _env_float("BASIRA_API_PAIRING_SECONDS", 120.0)   # PIN pairing window
    # Development browser access only. This is deliberately opt-in and never accepts '*'.
    # Native Expo Go does not need CORS and keeps working when this is empty.
    API_DEV_CORS_ORIGINS = _env_origins("BASIRA_API_DEV_CORS_ORIGINS")

    # ── Live camera preview for the demonstration view (GET /preview) ──
    # Opt-in on the glasses (BASIRA_PREVIEW_ENABLED=true, for demonstrations) AND off in the app
    # until the user switches it on (never remembered). Off here refuses every /preview request
    # (403 preview_disabled). It closes only this route: OCR still sends its reading photographs to
    # the phone when the user asks for a reading. The preview reuses the frame the detector just
    # processed (no second camera, no extra capture) and never runs during OCR.
    PREVIEW_ENABLED = _env_bool("BASIRA_PREVIEW_ENABLED", False)
    PREVIEW_MAX_FPS = _env_float("BASIRA_PREVIEW_MAX_FPS", 10.0)   # encodes per second, all phones together
    PREVIEW_WIDTH   = _env_int("BASIRA_PREVIEW_WIDTH", 480)        # JPEG width; never upscaled
    PREVIEW_JPEG_QUALITY = _env_int("BASIRA_PREVIEW_JPEG_QUALITY", 60)
    # A processed frame older than this is not served as live (camera lost, detector stopped).
    PREVIEW_STALE_S = _env_float("BASIRA_PREVIEW_STALE_S", 2.0)

    # ── SOS ───────────────────────────────────────────
    # Dry run records the alert but sends nothing. Real sends need all three of: dry run
    # off, a bot token and a chat id. Telegram's HTTP 200 proves the Bot API accepted the
    # message, not that a person read it.
    SOS_DRY_RUN       = _env_bool("BASIRA_SOS_DRY_RUN", True)
    SOS_DB_PATH       = _env_path("BASIRA_SOS_DB_PATH", RUNTIME_DIR / "basira.sqlite3", PROJECT_ROOT)
    SOS_COOLDOWN      = _env_float("BASIRA_SOS_COOLDOWN", 60.0)   # repeat presses within this join one alert
    SOS_MAX_ATTEMPTS  = _env_int("BASIRA_SOS_MAX_ATTEMPTS", 5)
    SOS_RETRY_BASE    = _env_float("BASIRA_SOS_RETRY_BASE", 5.0)  # seconds, doubles per attempt
    SOS_SEND_TIMEOUT  = _env_float("BASIRA_SOS_SEND_TIMEOUT", 10.0)
    # After the fast attempts, keep trying every SOS_RETRY_TAIL_INTERVAL for about this long: a
    # 10-minute network outage must not end in "failed". Counted in attempts, not wall-clock time,
    # because the Pi's clock jumps when NTP syncs (services/sos.py _retry_delay).
    SOS_RETRY_WINDOW  = _env_float("BASIRA_SOS_RETRY_WINDOW", 1800.0)
    SOS_RETRY_TAIL_INTERVAL = _env_float("BASIRA_SOS_RETRY_TAIL_INTERVAL", 60.0)
    SOS_STILL_TRYING_EVERY = 300.0    # s between spoken "still trying" reminders for one alert
    # Recipients confirm they SAW an alert by replying "ACK <code>" to the bot (getUpdates).
    SOS_ACK_ENABLED      = _env_bool("BASIRA_SOS_ACK_ENABLED", True)
    SOS_ACK_POLL_SECONDS = 15.0
    SOS_ACK_WINDOW       = 24 * 3600.0
    SOS_MAX_CONTACTS     = 10
    TELEGRAM_BOT_TOKEN = os.getenv("BASIRA_TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID   = os.getenv("BASIRA_TELEGRAM_CHAT_ID", "")

    # ── GPIO buttons (headless control on the Pi); 0 = button not wired ──
    GPIO_ENABLED     = _env_bool("BASIRA_GPIO_ENABLED", False)
    GPIO_PIN_READ    = _env_int("BASIRA_GPIO_PIN_READ", 0)
    GPIO_PIN_SUMMARY = _env_int("BASIRA_GPIO_PIN_SUMMARY", 0)
    GPIO_PIN_MUTE    = _env_int("BASIRA_GPIO_PIN_MUTE", 0)
    GPIO_PIN_SOS     = _env_int("BASIRA_GPIO_PIN_SOS", 0)
    GPIO_SOS_HOLD    = _env_float("BASIRA_GPIO_SOS_HOLD", 2.0)   # hold to send, so a brush cannot trigger it

    # ── On-demand scene description (local Ollama, never in the detection loop) ──
    # A summary request with no fresh, checked frame after this long is answered "I can't see
    # right now" and dropped, so it is never answered late with a scene from after a recovery.
    SCENE_SUMMARY_TIMEOUT = _env_float("BASIRA_SCENE_SUMMARY_TIMEOUT", 3.0)
    SCENE_VLM_ENABLED = _env_bool("BASIRA_SCENE_VLM_ENABLED", False)
    OLLAMA_URL        = os.getenv("BASIRA_OLLAMA_URL", "http://127.0.0.1:11434")
    OLLAMA_MODEL      = os.getenv("BASIRA_OLLAMA_MODEL", "qwen2.5vl:3b")
    SCENE_VLM_TIMEOUT = _env_float("BASIRA_SCENE_VLM_TIMEOUT", 120.0)

    # ── Voice assistant (one-tap question from the mobile app, voice_assistant/) ──
    # Records from a PipeWire source on the glasses (the Bluetooth headset microphone), turns it
    # into text with offline Vosk in its own Python environment, and runs the matching action.
    # Problems here are reported by GET /voice; they never stop the service (not in validate()).
    VOICE_ASSISTANT_ENABLED = _env_bool("BASIRA_VOICE_ASSISTANT_ENABLED", False)
    # PipeWire node name, e.g. bluez_input.AA:BB:CC:DD:EE:FF. Empty: the default source.
    VOICE_MIC_SOURCE     = os.getenv("BASIRA_VOICE_MIC_SOURCE", "").strip()
    VOICE_RECORD_SECONDS = _env_float("BASIRA_VOICE_RECORD_SECONDS", 7.0)   # clamped to 2..15
    VOICE_RECORDER       = os.getenv("BASIRA_VOICE_RECORDER", "pw-record")
    VOICE_STT_PYTHON     = os.path.expanduser(os.getenv("BASIRA_VOICE_STT_PYTHON", "~/basira-stt/venv/bin/python"))
    VOICE_STT_MODEL      = os.path.expanduser(
        os.getenv("BASIRA_VOICE_STT_MODEL", "~/basira-stt/vosk-model-small-en-us-0.15"))
    VOICE_STT_TIMEOUT    = _env_float("BASIRA_VOICE_STT_TIMEOUT", 45.0)
    VOICE_CUE            = _env_bool("BASIRA_VOICE_CUE", True)    # say "Listening" before recording

    @classmethod
    def validate(cls):
        """Return a list of configuration problems (empty when the config is usable)."""
        from .inference.model_manager import BACKEND_ALIASES

        problems = []
        if not profile_path(cls.PROJECT_ROOT, cls.PROFILE).is_file():
            # Otherwise a typo such as "basira-cor" silently runs with no profile settings at all.
            problems.append(
                f"BASIRA_PROFILE={cls.PROFILE!r} has no file config/profiles/{cls.PROFILE}.env "
                f"(known: {', '.join(PROFILES)})"
            )
        if str(cls.MODEL_BACKEND).strip().lower() not in BACKEND_ALIASES:
            problems.append(
                f"BASIRA_MODEL_BACKEND={cls.MODEL_BACKEND!r} is not one of "
                "auto, pytorch, onnx, ncnn, litert"
            )
        if not 32 <= cls.INPUT_SIZE <= 1280 or cls.INPUT_SIZE % 32:
            problems.append(f"BASIRA_INPUT_SIZE={cls.INPUT_SIZE} must be a multiple of 32 in 32..1280")
        if not 0.0 < cls.CONFIDENCE < 1.0:
            problems.append(f"BASIRA_CONFIDENCE={cls.CONFIDENCE} must be between 0 and 1")
        if cls.INFERENCE_THREADS < 0 or cls.INFERENCE_THREADS > (os.cpu_count() or 64):
            problems.append(
                f"BASIRA_INFERENCE_THREADS={cls.INFERENCE_THREADS} must be 0 (auto) "
                f"or 1..{os.cpu_count()}"
            )
        if cls.INFERENCE_INTERVAL < 0:
            problems.append("BASIRA_INFERENCE_INTERVAL must be >= 0")
        if cls.MAX_INFERENCE_FAILURES < 1:
            problems.append("BASIRA_MAX_INFERENCE_FAILURES must be >= 1")
        if cls.MAX_FRAME_AGE <= 0:
            problems.append("BASIRA_MAX_FRAME_AGE must be > 0")
        if cls.MAX_DETECTIONS < 1:
            problems.append("BASIRA_MAX_DETECTIONS must be >= 1")
        if not 1 <= cls.FACE_CONFIRM_REQUIRED <= cls.FACE_CONFIRM_WINDOW <= 10:
            problems.append("BASIRA_FACE_CONFIRM_REQUIRED must be 1..BASIRA_FACE_CONFIRM_WINDOW (<= 10)")
        if not 0.2 <= cls.ALERT_RETRY_SECONDS <= 30.0:
            problems.append("BASIRA_ALERT_RETRY_SECONDS must be 0.2..30 seconds")
        if not 0.2 <= cls.FACE_ANNOUNCEMENT_RETRY <= 30.0:
            problems.append("BASIRA_FACE_ANNOUNCEMENT_RETRY must be 0.2..30 seconds")
        if not 0.0 <= cls.FACE_MATCH_MARGIN < 1.0:
            problems.append("BASIRA_FACE_MATCH_MARGIN must be 0..1")
        if not cls.INFERENCE_INTERVAL < cls.FACE_REASSIGN_GAP <= 1.0:
            # 1.0 s = tracking.MAX_MISSED_SECONDS: after that the track is gone anyway.
            problems.append("BASIRA_FACE_REASSIGN_GAP must be above BASIRA_INFERENCE_INTERVAL and <= 1.0 s")
        if not 0.1 <= cls.DEPTH_MAX_AGE <= cls.MAX_FRAME_AGE:
            problems.append("BASIRA_DEPTH_MAX_AGE must be 0.1..BASIRA_MAX_FRAME_AGE seconds")
        if not 0.5 <= cls.CLOTHING_MIN_SHARE <= 1.0:
            # Below half, "the" colour of a garment is a guess between several.
            problems.append(f"BASIRA_CLOTHING_MIN_SHARE={cls.CLOTHING_MIN_SHARE} must be between 0.5 and 1")
        if cls.CLOTHING_METHOD not in ("hsv", "lab"):
            problems.append(f"BASIRA_CLOTHING_METHOD must be hsv or lab, not {cls.CLOTHING_METHOD!r}")
        if not 0.0 < cls.CLOTHING_MIN_BOX_HEIGHT <= 1.0:
            problems.append(f"BASIRA_CLOTHING_MIN_BOX_HEIGHT={cls.CLOTHING_MIN_BOX_HEIGHT} must be in (0, 1]")
        backend =str(cls.CAMERA_BACKEND).strip().lower()
        if backend not in ("auto", "picamera2", "opencv", "images", "synthetic", "mjpeg"):
            problems.append(
                f"BASIRA_CAMERA_BACKEND={cls.CAMERA_BACKEND!r} is not one of "
                "auto, picamera2, opencv, images, synthetic, mjpeg"
            )
        if backend == "mjpeg" and not cls.STREAM_URL:
            problems.append("BASIRA_CAMERA_BACKEND=mjpeg needs BASIRA_STREAM_URL")
        if backend == "images" and not cls.CAMERA_SOURCE:
            problems.append("BASIRA_CAMERA_BACKEND=images needs BASIRA_CAMERA_SOURCE")
        if cls.CAMERA_WIDTH < 32 or cls.CAMERA_HEIGHT < 32 or cls.CAMERA_FPS < 1:
            problems.append("BASIRA_CAMERA_WIDTH/HEIGHT must be >= 32 and BASIRA_CAMERA_FPS >= 1")
        if str(cls.DISTANCE_MODE).strip().lower() not in ("auto", "model", "off"):
            problems.append(f"BASIRA_DISTANCE_MODE must be auto, model or off, not {cls.DISTANCE_MODE!r}")
        if cls.CAMERA_ROTATION not in (0, 180):
            problems.append(f"BASIRA_CAMERA_ROTATION must be 0 or 180, not {cls.CAMERA_ROTATION}")
        if cls.OCR_PROVIDER not in OCR_PROVIDERS:
            problems.append(f"BASIRA_OCR_PROVIDER must be one of {', '.join(OCR_PROVIDERS)}, not {cls.OCR_PROVIDER!r}")
        if not 5.0 <= cls.OCR_JOB_TIMEOUT <= 120.0:
            problems.append(f"BASIRA_OCR_JOB_TIMEOUT={cls.OCR_JOB_TIMEOUT:g} must be 5..120 seconds")
        if not 2.0 <= cls.OCR_CLAIM_SECONDS <= cls.OCR_JOB_TIMEOUT:
            problems.append("BASIRA_OCR_CLAIM_SECONDS must be at least 2 and at most BASIRA_OCR_JOB_TIMEOUT")
        if not 1 <= cls.OCR_MAX_ATTEMPTS <= 5:
            problems.append("BASIRA_OCR_MAX_ATTEMPTS must be 1..5")
        if not 30 <= cls.OCR_JPEG_QUALITY <= 100:
            problems.append("BASIRA_OCR_JPEG_QUALITY must be 30..100")
        if not 100_000 <= cls.OCR_MAX_IMAGE_BYTES <= 16 * 1024 * 1024:
            problems.append("BASIRA_OCR_MAX_IMAGE_BYTES must be 100000..16777216")
        if not 1 <= cls.OCR_CAPTURE_COUNT <= 5:
            problems.append("BASIRA_OCR_CAPTURE_COUNT must be 1..5")
        elif cls.OCR_PROVIDER in ("mobile_cloud", "mobile") and cls.OCR_CAPTURE_COUNT > 3:
            # The cloud backend accepts at most 3 images (OCR_MAX_IMAGES): more fails every reading.
            problems.append("BASIRA_OCR_CAPTURE_COUNT must be 1..3 with BASIRA_OCR_PROVIDER=mobile_cloud")
        if not 0 <= cls.OCR_CAPTURE_INTERVAL_MS <= 1000:
            problems.append("BASIRA_OCR_CAPTURE_INTERVAL_MS must be 0..1000")
        elif (cls.OCR_CAPTURE_COUNT - 1) * cls.OCR_CAPTURE_INTERVAL_MS > 2000:
            # The live video pauses for the whole burst: keep it well under BASIRA_CAMERA_STALL_SECONDS.
            problems.append("BASIRA_OCR_CAPTURE_COUNT x BASIRA_OCR_CAPTURE_INTERVAL_MS spans more than 2 s")
        if cls.OCR_MAX_REQUESTS_PER_MINUTE < 1:
            problems.append("BASIRA_OCR_MAX_REQUESTS_PER_MINUTE must be >= 1")
        if cls.CAMERA_SENSOR_SIZE and not re.fullmatch(r"[1-9]\d*x[1-9]\d*", cls.CAMERA_SENSOR_SIZE):
            problems.append(f"BASIRA_CAMERA_SENSOR_SIZE must look like 2304x1296, not {cls.CAMERA_SENSOR_SIZE!r}")
        if str(cls.API_HOST).strip().lower() not in ("", "lan", "localhost"):
            import ipaddress
            try:
                ipaddress.ip_address(str(cls.API_HOST).strip())
            except ValueError:
                problems.append(f"BASIRA_API_HOST={cls.API_HOST!r} must be lan, localhost or an IP address")
        if cls.API_ENABLED and not cls.API_TOKEN:
            problems.append("BASIRA_API_ENABLED needs BASIRA_API_TOKEN (see .env.example)")
        for origin in cls.API_DEV_CORS_ORIGINS:
            if not _valid_origin(origin):
                problems.append(
                    f"BASIRA_API_DEV_CORS_ORIGINS contains invalid origin {origin!r}; "
                    "use comma-separated http(s) origins without paths"
                )
        if not 1.0 <= cls.PREVIEW_MAX_FPS <= 10.0:
            problems.append("BASIRA_PREVIEW_MAX_FPS must be 1..10")
        if not 160 <= cls.PREVIEW_WIDTH <= 1280:
            problems.append("BASIRA_PREVIEW_WIDTH must be 160..1280")
        if not 30 <= cls.PREVIEW_JPEG_QUALITY <= 90:
            problems.append("BASIRA_PREVIEW_JPEG_QUALITY must be 30..90")
        if not 0.5 <= cls.PREVIEW_STALE_S <= 10.0:
            problems.append("BASIRA_PREVIEW_STALE_S must be 0.5..10")
        if not cls.SOS_DRY_RUN and not (cls.TELEGRAM_BOT_TOKEN and cls.TELEGRAM_CHAT_ID):
            problems.append("BASIRA_SOS_DRY_RUN=false needs BASIRA_TELEGRAM_BOT_TOKEN and BASIRA_TELEGRAM_CHAT_ID")
        return problems
