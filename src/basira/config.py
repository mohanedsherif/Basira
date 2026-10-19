"""
Basira runtime configuration.
"""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv(path=PROJECT_ROOT / ".env"):
    """Load simple KEY=VALUE entries without overriding the process environment."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key.replace("_", "").isalnum() or key[0].isdigit():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_dotenv()


def _env_bool(name, default):
    value = os.environ.get(name, "").strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    return default


def _env_int(name, default):
    try:
        return int(os.environ.get(name, "").strip())
    except ValueError:
        return default


def _env_float(name, default):
    try:
        return float(os.environ.get(name, "").strip())
    except ValueError:
        return default


class Config:
    PROJECT_ROOT = PROJECT_ROOT
    RUNTIME_DIR  = PROJECT_ROOT / ".runtime"

    # ── Camera stream ─────────────────────────────────
    # Both the old ESP32-CAM firmware and Basira Glass (hardware/basira_glass)
    # serve MJPEG at :81/stream. Basira Glass also serves mic audio at :82/audio.
    STREAM_URL      = os.environ.get("BASIRA_STREAM_URL", "http://192.168.100.35:81/stream")
    GLASSES_AUDIO_URL = os.environ.get("BASIRA_GLASSES_AUDIO_URL", "http://192.168.100.35:82/audio")
    STREAM_TIMEOUT  = _env_float("BASIRA_STREAM_TIMEOUT", 15)
    CHUNK_SIZE      = 8192
    CAMERA_CONNECT_TIMEOUT = _env_float("BASIRA_CAMERA_CONNECT_TIMEOUT", 5)
    CAMERA_FIRST_FRAME_TIMEOUT = _env_float("BASIRA_CAMERA_FIRST_FRAME_TIMEOUT", 5)
    CAMERA_RECONNECT_MIN = _env_float("BASIRA_CAMERA_RECONNECT_MIN", 1.0)
    CAMERA_RECONNECT_MAX = _env_float("BASIRA_CAMERA_RECONNECT_MAX", 30.0)
    CAMERA_SHUTDOWN_TIMEOUT = _env_float("BASIRA_CAMERA_SHUTDOWN_TIMEOUT", 3.0)

    # ── Frame source ──────────────────────────────────
    # "mjpeg"    — WiFi camera at STREAM_URL (ESP32-CAM / Basira Glass)
    # "picamera" — Raspberry Pi Camera Module on the Pi 5 CSI port (real-time, no WiFi lag)
    FRAME_SOURCE    = os.environ.get("BASIRA_FRAME_SOURCE", "mjpeg").strip().lower()
    PICAM_SIZE      = (640, 480)
    PICAM_FPS       = 30

    # ── Raspberry Pi / headless ───────────────────────
    HEADLESS        = _env_bool("BASIRA_HEADLESS", False)
    BUTTON_GPIO     = None       # BCM pin of a push button (press = describe, hold = ask)

    # ── YOLO ──────────────────────────────────────────
    MODEL_PATH      = str(PROJECT_ROOT / "models" / "yolo11n.pt")
    CONFIDENCE      = 0.50
    INPUT_SIZE      = 256        # smaller = faster inference, still accurate for nearby objects
    YOLO_EVERY_N    = 1          # run YOLO every frame for fastest response
    DEVICE          = "auto"     # "auto", "cuda", or "cpu"

    # ── Voice ─────────────────────────────────────────
    VOICE_EN        = "en-US-JennyNeural"
    VOICE_AR        = "ar-EG-SalmaNeural"
    VOICE_RATE      = "+10%"
    AUDIO_CACHE_DIR = str(RUNTIME_DIR / "audio_cache")
    TTS_ALLOW_NETWORK = _env_bool("BASIRA_TTS_ALLOW_NETWORK", True)
    TTS_PREWARM_ENABLED = _env_bool("BASIRA_TTS_PREWARM_ENABLED", True)
    TTS_PREWARM_LIMIT = max(0, _env_int("BASIRA_TTS_PREWARM_LIMIT", 128))
    TTS_GENERATION_TIMEOUT = max(1, _env_int("BASIRA_TTS_GENERATION_TIMEOUT", 15))
    TTS_BACKGROUND_CACHE = _env_bool("BASIRA_TTS_BACKGROUND_CACHE", False)
    # Offline TTS fallback on Linux/Pi (pip install piper-tts; voices in models/piper/)
    PIPER_VOICE_EN  = str(PROJECT_ROOT / "models" / "piper" / "en_US-lessac-medium.onnx")
    PIPER_VOICE_AR  = str(PROJECT_ROOT / "models" / "piper" / "ar_JO-kareem-medium.onnx")
    LANGUAGE        = os.environ.get("BASIRA_LANGUAGE", "both").strip().lower()
    VOICE_VOLUME    = min(1.0, max(0.0, _env_float("BASIRA_VOICE_VOLUME", 1.0)))
    MUTE_ALLOWS_DANGER = True  # muted: "Stop! Obstacle ahead" / "Danger! car..." still play (SOS always does)

    # ── Danger zone ───────────────────────────────────
    DANGER_ZONE_RATIO = 0.30   # box fills 30%+ of frame = urgent alert
    DANGER_COOLDOWN   = 8

    # ── Obstacle warning (MiDaS depth, vision/obstacles.py) ──
    # Warns about anything close at body/head height, labelled by YOLO or not.
    # Does not detect drop-offs, kerbs or steps down.
    OBSTACLE_WARNING  = True
    DEPTH_MODEL       = str(PROJECT_ROOT / "models" / "midas_v21_small_256.onnx")
    DEPTH_SCALE       = 1500     # metres x MiDaS output; measure per camera: python -m basira.tools.calibrate depth
    DEPTH_AUTO_SCALE  = True     # refine the scale live from YOLO objects of known height (within 0.5x-2x)
    OBSTACLE_INTERVAL = 0.4      # seconds between depth checks (MiDaS small ~150-250 ms on the Pi 5)
    OBSTACLE_BAND     = (0.15, 0.70)   # rows checked (fraction of height, top to bottom); below = floor near the feet
    OBSTACLE_PERCENTILE = 90     # an obstacle must cover ~10% of a third of the band to count
    OBSTACLE_STOP_M   = 1.0      # ahead: "Stop! Obstacle ahead" on the first sighting
    OBSTACLE_WARN_M   = 2.0      # ahead: "Obstacle ahead, 1.5 meters" (also: a side further than this is "clear")
    OBSTACLE_SIDE_M   = 0.7      # left / right: kept short so corridor walls don't nag
    OBSTACLE_CONFIRM  = 2        # depth checks in a row before a (non-stop) warning
    OBSTACLE_STOP_COOLDOWN = 3   # seconds; repeats this fast only while it gets closer
    OBSTACLE_COOLDOWN = 5
    OBSTACLE_REPEAT   = 12       # repeat interval for an obstacle that isn't getting closer

    # ── Color detection ───────────────────────────────
    COLOR_DETECTION        = True
    COLOR_DESCRIBE_OBJECTS = ["car", "person", "chair", "bus", "truck"]

    # ── Emotion detection ─────────────────────────────
    # Disabled by default because no validated emotion model is provisioned by
    # the repository. Enable explicitly after installing/testing that asset.
    EMOTION_DETECTION  = _env_bool("BASIRA_EMOTION_DETECTION", False)
    EMOTION_COOLDOWN   = 6
    EMOTION_MODEL_PATH = str(PROJECT_ROOT / "models" / "emotion_model.tflite")   # FER2013-based, 48x48 grayscale input

    # ── Currency detection ────────────────────────────
    CURRENCY_DETECTION = True
    CURRENCY_COOLDOWN  = 5

    # ── Face recognition (offline, OpenCV YuNet + SFace) ──
    # "Basira, remember this is Ahmed" saves the face; "who is this" names people.
    FACE_RECOGNITION       = True
    FACE_DETECT_MODEL      = str(PROJECT_ROOT / "models" / "face_detection_yunet_2023mar.onnx")
    FACE_RECOG_MODEL       = str(PROJECT_ROOT / "models" / "face_recognition_sface_2021dec.onnx")
    FACES_DB_PATH          = str(RUNTIME_DIR / "faces.db")   # stays on the device, never synced
    FACE_MATCH_THRESHOLD   = 0.363   # SFace cosine similarity (OpenCV's recommended value)
    FACE_MIN_SIZE          = 40      # px; smaller faces are too blurry to recognise
    FACE_ANNOUNCE          = True    # say "Ahmed ahead" when a known person comes into view
    FACE_WATCH_INTERVAL    = 1.5     # seconds between checks (only while YOLO sees a person)
    FACE_ANNOUNCE_COOLDOWN = 120     # seconds before the same person is announced again

    # ── Mobile app API (mobile/ app ↔ Pi over WiFi) ───
    MOBILE_API_ENABLED   = True
    MOBILE_API_HOST      = "0.0.0.0"     # reachable from phones on the same WiFi
    MOBILE_API_PORT      = 8080
    MOBILE_API_CODE_PATH = str(RUNTIME_DIR / "mobile_pairing_code.txt")

    # ── AI assistant (local vision LLM via Ollama) ────
    ASSISTANT_ENABLED = True
    OLLAMA_URL        = "http://localhost:11434"
    VISION_MODEL      = "qwen2.5vl:3b"   # handles Arabic; "moondream" is English-only
    LLM_TIMEOUT       = 60
    LLM_IMAGE_WIDTH   = 640              # frames are downscaled before sending

    # ── Text reading (OCR): "read this" / "اقرأ" (vision/ocr_service.py, docs/ocr.md) ──
    # Offline Tesseract 5 (apt install tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng).
    # "auto": Tesseract when installed, otherwise the older vision-LLM read (can guess, no confidence).
    OCR_ENGINE          = "auto"          # "auto" | "tesseract" | "llm"
    OCR_TESSERACT_CMD   = None            # None = find "tesseract" on PATH (Windows: also Program Files)
    OCR_TESSDATA_DIR    = None            # e.g. a tessdata_best folder for better Arabic (slower)
    OCR_LANGUAGES       = ("ara", "eng")  # Tesseract packs; missing ones are skipped with a warning
    OCR_THREADS         = 2               # OMP_THREAD_LIMIT: leaves cores for YOLO / depth on the Pi
    OCR_NICE            = 5               # Linux: lower CPU priority than the safety pipeline
    OCR_DPI             = 300
    OCR_TIMEOUT         = 12              # seconds per OCR pass; the process is killed after this
    OCR_TOTAL_BUDGET    = 20              # seconds for capture + all passes of one request
    OCR_MAX_PASSES      = 2               # 1 + at most one alternative preprocessing variant
    OCR_MAX_CAPTURES    = 2               # 1 + one recapture after asking the user to adjust
    OCR_RECAPTURE_DELAY = 1.5             # seconds for the user to steady / move the camera
    # Capture: a high-resolution still from the Pi camera (video pauses ~0.3-1 s for the mode switch)
    OCR_STILL_CAPTURE   = True
    OCR_STILL_MAX_SIDE  = 2304            # Camera Module 3: 2304x1296 binned mode
    OCR_CAPTURE_TIMEOUT = 4.0
    # Image quality (measured on a 640 px wide copy)
    OCR_BLUR_THRESHOLD  = 30.0            # edge sharpness (text_preprocessing.sharpness_of) below this = blurry
    OCR_DARK_LEVEL      = 45              # mean grey level below this = too dark
    OCR_LOW_CONTRAST    = 80              # local edge contrast (0-255) below this: contrast enhancement (CLAHE)
    OCR_GLARE_FRACTION  = 0.08            # fraction of saturated pixels = glare
    OCR_MAX_SKEW_DEG    = 30              # beyond this the text is "tilted": ask, don't guess
    # Preprocessing
    OCR_CROP_TO_TEXT    = True
    OCR_DESKEW          = True
    OCR_PERSPECTIVE     = True            # "document" mode: flatten a page photographed at an angle
    OCR_TARGET_CHAR_PX  = 32              # upscale small text towards this height
    OCR_MAX_UPSCALE     = 2.5
    OCR_MAX_PIXELS      = 4_000_000       # bounds OCR time and RAM
    # Result filtering (Tesseract word confidences are 0-100)
    OCR_MIN_WORD_CONF   = 20              # words below this are dropped as noise
    OCR_LOW_CONF        = 60              # mean below this: "I'm not sure about some words"
    OCR_MIN_RESULT_CONF = 40              # mean below this (and few words): treated as no readable text
    # Speaking the text
    OCR_TTS_LOCAL_ONLY  = True            # read text only with offline voices (Piper / SAPI), never cloud TTS
    OCR_CHUNK_CHARS     = 220             # sentences are grouped into chunks up to this length
    OCR_SLOW_RATE       = "-25%"          # edge-tts rate for "read slowly"
    OCR_SLOW_LENGTH_SCALE = 1.4           # Piper: >1 = slower
    OCR_KEEP_RESULT_S   = 600             # "read again" works this long; then the text is dropped
    OCR_BARGE_IN        = True            # while reading aloud, listen for "stop reading" / SOS only
    OCR_REMEMBER_TEXT   = False           # True: every read goes into memory; else only "Basira, save this text"
    OCR_LOG_TEXT        = False           # True: print recognised text in logs (debugging only)

    # ── Memory (Omi-style capture → remember → retrieve) ──
    MEMORY_ENABLED       = True
    MEMORY_DB_PATH       = str(RUNTIME_DIR / "memory.db")
    MEMORY_INTERVAL      = 30     # seconds between background scene captures
    MEMORY_CHANGE_THRESH = 12.0   # mean pixel diff (0-255) needed to store a new scene
    MEMORY_ASK_LIMIT     = 80     # most recent memories given to the LLM when asking

    # ── Voice input (push-to-talk) ────────────────────
    LISTEN_SECONDS = 5
    WHISPER_MODEL  = "small"      # faster-whisper model; "small" handles Arabic reasonably

    # ── Voice commands (hands-free; VAD adapted from Omi) ──
    VOICE_COMMANDS_ENABLED = True
    VOICE_COMMAND_SOURCE   = "glasses"   # "glasses" (Basira Glass WiFi mic), "omi_ble" (Omi device), or "mic" (laptop)
    VOICE_COMMAND_STT      = "whisper"   # "whisper" (local, offline) or "deepgram" (needs DEEPGRAM_API_KEY)
    DEEPGRAM_MODEL         = "nova-3"
    DEEPGRAM_LANGUAGE      = "en"        # Nova-3 has no Arabic in "multi": use "ar-EG" for Arabic commands
    WAKE_WORDS             = ("basira", "bashira", "baseera", "basera", "بصيرة", "بصيره")
    REQUIRE_WAKE_WORD      = False       # False: fixed commands work alone; free questions need the wake word
    VOICE_COMMAND_ECHO_GUARD = True      # ignore the mic while Basira is speaking

    VAD_MODEL_PATH         = str(PROJECT_ROOT / "models" / "silero_vad.onnx")
    VAD_SPEECH_THRESHOLD   = 0.65        # Omi default: probability that starts speech
    VAD_CONTINUE_THRESHOLD = 0.50        # lower threshold to stay in speech (hysteresis)
    VAD_PRE_ROLL_MS        = 300         # Omi default: audio kept from before speech onset
    VAD_HANGOVER_MS        = 700         # silence that ends a command (Omi uses 4000 for dictation)
    VAD_MIN_SPEECH_MS      = 250         # shorter bursts are treated as noise
    VAD_MAX_UTTERANCE_S    = 8

    # ── Conversations (adapted from Omi: transcript → summary, action items, facts) ──
    # Speech that isn't a command is kept as a transcript. After CONVERSATION_TIMEOUT
    # seconds of silence the local LLM summarises it and extracts tasks and facts.
    CONVERSATIONS_ENABLED  = True
    CONVERSATIONS_DB_PATH  = str(RUNTIME_DIR / "conversations.db")   # stays on the device
    CONVERSATION_TIMEOUT   = 120     # Omi's default conversation_timeout
    CONVERSATION_KEEP_WORDS = 100    # Omi's KEEP_WORD_COUNT: longer ones skip the discard check
    USER_NAME              = "the wearer"   # used in extracted facts, e.g. "Mohanad prefers..."

    # ── Speaker identification (Omi's WeSpeaker model, via sherpa-onnx) ──
    # "Basira, learn my voice" / "Basira, remember this voice is Ahmed"
    SPEAKER_ID_ENABLED     = True
    SPEAKER_MODEL_PATH     = str(PROJECT_ROOT / "models" / "wespeaker_en_voxceleb_resnet34_LM.onnx")
    SPEAKERS_DB_PATH       = str(RUNTIME_DIR / "speakers.db")        # stays on the device
    SPEAKER_MATCH_THRESHOLD = 0.65   # cosine distance; Omi's measured operating point
    SPEAKER_MATCH_MARGIN   = 0.10    # best match must beat the runner-up by this much (Omi)
    SPEAKER_MIN_SECONDS    = 1.0     # shorter clips give unreliable voiceprints

    # ── Live translation ("Basira, translate" / "Basira, stop translating") ──
    TRANSLATE_TARGET       = "ar"    # speech in any other language is translated into this

    # ── Omi devices over BLE (Omi Glass / pendant) ────
    # Set VOICE_COMMAND_SOURCE = "omi_ble" to use the Omi mic for voice commands.
    OMI_ENABLED          = False
    OMI_DEVICE_ADDRESS   = None           # BLE MAC/UUID; None = scan for OMI_DEVICE_NAMES
    OMI_DEVICE_NAMES     = ("OMI Glass", "Omi", "Friend")
    OMI_SCAN_TIMEOUT     = 10
    SNAPSHOT_SOURCE      = "camera"       # "omi_glass": describe/read use an Omi Glass photo
    OMI_PHOTO_TIMEOUT    = 8
    OMI_BATTERY_WARN     = 15             # percent

    # ── Optional Omi cloud sync (text memories only, never images) ──
    # Needs env vars OMI_APP_ID, OMI_APP_SECRET, OMI_UID (create an app at omi.me)
    OMI_SYNC_ENABLED     = False
    OMI_API_URL          = "https://api.omi.me"
    OMI_SYNC_INTERVAL    = 60
    OMI_SYNC_KINDS       = ("scene", "described", "read", "person", "question", "answer", "conversation")

    # ── Optional Omi app: chat tools so Omi chat can ask Basira (omi/app_server.py) ──
    # Serves /.well-known/omi-tools.json; expose it over HTTPS with a tunnel
    # (e.g. cloudflared). Only answers requests for OMI_UID.
    OMI_APP_ENABLED      = False
    OMI_APP_HOST         = "127.0.0.1"    # the tunnel connects locally; don't expose directly
    OMI_APP_PORT         = 8765

    # ── SOS: "Basira, help" / long press / mobile button → photo to a caregiver on Telegram ──
    # Credentials come only from the environment (.env): TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
    # SOS does not contact emergency services. See docs/sos.md.
    SOS_ENABLED          = _env_bool("BASIRA_SOS_ENABLED", True)
    SOS_MIN_COOLDOWN     = 60
    SOS_COOLDOWN_SECONDS = max(SOS_MIN_COOLDOWN, _env_int("BASIRA_SOS_COOLDOWN_SECONDS", 60))
    SOS_LONG_PRESS_MS    = max(500, _env_int("BASIRA_SOS_LONG_PRESS_MS", 2000))
    SOS_DB_PATH          = str(RUNTIME_DIR / "sos.db")   # event history; photos are never stored
    SOS_PHOTO_TIMEOUT    = 3.0    # seconds to wait for a fresh camera frame
    SOS_PHOTO_MAX_AGE    = 2.0    # a buffered frame older than this is not "current"
    SOS_PHOTO_MAX_SIDE   = 1280   # px; keeps the JPEG well under Telegram's 10 MB photo limit
    SOS_RESUME_MAX_AGE   = 120    # after a restart, undelivered events older than this are not sent late

    # ── Objects: label -> (priority, en_text, ar_text, cooldown) ──
    OBJECTS = {
        "person":        ("high",   "Person",             "شخص",               8),
        "car":           ("danger", "Warning, car",       "تحذير، سيارة",       4),
        "truck":         ("danger", "Warning, truck",     "تحذير، شاحنة",       4),
        "bus":           ("danger", "Warning, bus",       "تحذير، أتوبيس",      4),
        "motorcycle":    ("danger", "Warning, motorcycle", "تحذير، دراجة نارية", 4),
        "bicycle":       ("danger", "Warning, bicycle",   "تحذير، دراجة",       5),
        "train":         ("danger", "Warning, train",     "تحذير، قطار",        4),
        "chair":         ("medium", "Chair",              "كرسي",               12),
        "dining table":  ("medium", "Table",              "طاولة",              12),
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
    # Measured values (python -m basira.tools.calibrate ... --save) go to CALIBRATION_PATH
    # and override FOCAL_LENGTH / DEPTH_SCALE at start-up. Until FOCAL_LENGTH is measured,
    # distances are rougher still (DISTANCE_CALIBRATED False; the display marks them "~...m?").
    CALIBRATION_PATH    = str(RUNTIME_DIR / "calibration.json")
    CALIBRATION_LIMITS  = {"FOCAL_LENGTH": (100, 5000), "DEPTH_SCALE": (10, 1_000_000)}
    DISTANCE_CALIBRATED = False
    FOCAL_LENGTH = 600
    REAL_HEIGHTS = {
        "person": 170, "car": 150,  "truck": 300,
        "bus":    320, "chair": 90,
        "bicycle": 110, "motorcycle": 120, "horse": 160,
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
    SHOW_FPS    = True


def valid_calibration(key, value):
    """True if value is a finite number inside Config.CALIBRATION_LIMITS[key]."""
    lo, hi = Config.CALIBRATION_LIMITS[key]
    return isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi


def load_calibration(path=None):
    """Apply measured FOCAL_LENGTH / DEPTH_SCALE from the calibration file. A missing file
    is normal; a bad file or out-of-range value is reported and ignored (defaults stay)."""
    import json
    path = path or Config.CALIBRATION_PATH
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"[Calibration] Ignoring {path}: {e}")
        return {}
    applied = {}
    for key in Config.CALIBRATION_LIMITS:
        if key not in data:
            continue
        if valid_calibration(key, data[key]):
            setattr(Config, key, data[key])
            applied[key] = data[key]
        else:
            print(f"[Calibration] Ignoring {key}={data[key]!r} in {path}: outside {Config.CALIBRATION_LIMITS[key]}")
    if "FOCAL_LENGTH" in applied:
        Config.DISTANCE_CALIBRATED = True
    return applied


load_calibration()
