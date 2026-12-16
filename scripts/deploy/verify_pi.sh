#!/usr/bin/env bash
# Run ON the Raspberry Pi. Checks each part of the deployment on the real hardware.
# Prints PASS / FAIL / SKIP per check and exits non-zero if anything failed. Changes nothing,
# except that the speaker test plays a sentence and the camera test saves one frame.
#
#   bash scripts/deploy/verify_pi.sh [--no-audio] [--expect-live-sos]
#
# --expect-live-sos: Telegram sending has deliberately been switched on in ~/basira/.env. Without
# it, the SOS check fails if alerts would really be sent.
set -uo pipefail

BASE="$HOME/basira"
APP="$BASE/app"
PY="$BASE/venv/bin/python"
OUT="$BASE/data/verify_$(date +%Y%m%d_%H%M%S)"
AUDIO=true
EXPECT_SOS=dry_run
for arg in "$@"; do
    case "$arg" in
        --no-audio) AUDIO=false ;;
        --expect-live-sos) EXPECT_SOS=live ;;
        *) echo "Unknown option $arg"; sed -n '2,10p' "$0"; exit 2 ;;
    esac
done
# Written by setup_pi.sh; decides which optional checks apply.
EDITION=$(cat "$BASE/edition" 2>/dev/null || echo core)
export BASIRA_PROFILE="basira-$EDITION" BASIRA_RUNTIME_DIR="$BASE/data" BASIRA_MODELS_DIR="$BASE/models" \
       BASIRA_ENV_FILE="$BASE/.env" PYTHONPATH="$APP/src"
mkdir -p "$OUT"
PASSED=0 FAILED=0 SKIPPED=0

check() {   # check "name" command...
    local name=$1; shift
    if "$@" >"$OUT/last.log" 2>&1; then
        echo "PASS  $name"; PASSED=$((PASSED + 1))
    else
        echo "FAIL  $name"; sed 's/^/        /' "$OUT/last.log" | tail -6; FAILED=$((FAILED + 1))
    fi
}
skip() { echo "SKIP  $1"; SKIPPED=$((SKIPPED + 1)); }

echo "Device: $(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo unknown)"
echo "Kernel: $(uname -srm)   Edition: $EDITION ($BASIRA_PROFILE)   Results: $OUT"
echo

check "64-bit userland" test "$(uname -m)" = aarch64
check "Virtual environment" "$PY" --version
check "Checksums of deployed files" bash -c "cd '$APP' && sha256sum --quiet -c MANIFEST.sha256"
check "Checksums of model files" bash -c "cd '$BASE/models' && sha256sum --quiet -c MANIFEST.sha256"
# Versions, file locations, matched +cpu pair and a real torchvision.ops.nms call. This is the
# check that catches "operator torchvision::nms does not exist" before the service starts.
check "PyTorch / torchvision pair (CPU build, real NMS)" "$PY" "$APP/scripts/deploy/check_torch.py" --expect-cpu
cat "$OUT/last.log"
check "Python imports" "$PY" -c "import cv2, numpy, ultralytics, ncnn, pygame, requests, psutil"
check "Picamera2 import" "$PY" -c "from picamera2 import Picamera2"
check "Detection model present" "$PY" -c "
from pathlib import Path; from basira.config import Config
assert Path(Config.MODEL_PATH).exists(), Config.MODEL_PATH"
check "Configuration valid" "$PY" -c "
from basira.config import Config
p = Config.validate(); print(p); assert not p"
check ".env is private" bash -c "[ \"\$(stat -c %a '$BASE/.env')\" = 600 ]"

if command -v rpicam-hello >/dev/null; then
    rpicam-hello --list-cameras >"$OUT/cameras.txt" 2>&1
    # A listed camera looks like "0 : imx708 [4608x2592 ...]". libcamera's own log lines also
    # contain colons, so matching any ':' would pass with no camera at all.
    check "CSI camera detected by libcamera" grep -Eq '^[[:space:]]*[0-9]+ : [[:alnum:]_]+' "$OUT/cameras.txt"
    cat "$OUT/cameras.txt"
else
    skip "rpicam-hello is not installed"
fi

check "Capture frames and detect colour order" "$PY" "$APP/scripts/deploy/camera_check.py" --out "$OUT"
check "Model inference on a real frame" "$PY" -c "
import cv2; from basira.config import Config
from basira.inference.model_manager import ModelManager
m = ModelManager(input_size=Config.INPUT_SIZE, threads=Config.INFERENCE_THREADS)
print(m.load(Config.MODEL_PATH, Config.MODEL_BACKEND, Config.FALLBACK_MODEL_PATH))
r = m.predict(cv2.imread('$OUT/camera_check.jpg'), conf=0.25)
print(r.inference_ms, 'ms', [d.label for d in r.detections])"

# The release ships Piper voices for both languages. espeak-ng would answer "available" for any
# language, so checking "any engine" passed without the Arabic voice.
check "Offline speech (English, Piper voice)" "$PY" -c "
from basira.speech.tts import PiperEngine
assert PiperEngine().available('en'), 'Piper English voice or the piper package is missing'"
check "Offline speech (Arabic, Piper voice)" "$PY" -c "
from basira.speech.tts import PiperEngine
assert PiperEngine().available('ar'), 'Piper Arabic voice or the piper package is missing'"

default_sink() {   # the default playback sink as PipeWire/PulseAudio report it, or nothing
    if command -v wpctl >/dev/null; then
        wpctl status 2>/dev/null | sed -n '/Sinks:/,/Sources:/p' | grep -F '*' | head -n 1
    elif command -v pactl >/dev/null; then
        pactl get-default-sink 2>/dev/null
    fi
}
real_sink() {
    local sink
    sink=$(default_sink)
    echo "default sink: ${sink:-none found}"
    [ -n "$sink" ] && ! printf '%s' "$sink" | grep -qiE 'dummy|auto_null|null sink'
}
if $AUDIO; then
    if command -v wpctl >/dev/null || command -v pactl >/dev/null; then
        # A Pi with nothing plugged in has only PipeWire's "Dummy Output": playing into it
        # succeeds, and nobody hears anything.
        check "Audio output is a real device" real_sink
    else
        skip "Audio output is a real device (neither wpctl nor pactl is installed)"
    fi
    # Fails unless the sentence was synthesised and played without an audio error.
    check "Speaker plays a sentence" "$PY" -m basira.speech.voice --say "Basira audio test"
    if [ -t 0 ]; then
        read -r -p "Did you hear \"Basira audio test\" from the speaker? [y/N] " HEARD
        check "Sentence heard by a person" test "${HEARD:-n}" = y -o "${HEARD:-n}" = Y
    else
        skip "Sentence heard by a person (no terminal to ask; listen and rerun interactively)"
    fi
else
    skip "Speaker (--no-audio)"
fi

check "Text-reading settings are valid" "$PY" -c "
from basira.config import Config
bad = [p for p in Config.validate() if 'OCR' in p]
assert not bad, bad
print('provider', Config.OCR_PROVIDER if Config.OCR_ENABLED else 'off')"

if [ "$EDITION" = full ]; then
    check "OCR runtime and models present" "$PY" -c "
import easyocr
from basira.config import Config
assert (Config.MODELS_DIR / 'easyocr' / 'arabic.pth').is_file()"
    check "Depth runtime (LiteRT) and model present" "$PY" -c "
from ai_edge_litert.interpreter import Interpreter
from pathlib import Path; from basira.config import Config
assert Path(Config.DEPTH_MODEL_PATH).is_file(), Config.DEPTH_MODEL_PATH"
    check "Face models present" "$PY" -c "
from pathlib import Path; from basira.config import Config
for p in (Config.FACE_DETECTOR_MODEL_PATH, Config.FACE_RECOGNIZER_MODEL_PATH): assert Path(p).is_file(), p"
else
    skip "OCR, depth and faces (basira-core does not include them)"
fi

check "SOS database opens" "$PY" -c "
from basira.services.sos import SosStore; from basira.config import Config
SosStore(Config.SOS_DB_PATH).close()"
check "SOS is in the intended mode ($EXPECT_SOS)" "$PY" -c "
from basira.services.sos import build_transport
mode = 'live' if build_transport() else 'dry_run'
print('LIVE: alerts will be sent' if mode == 'live' else 'DRY RUN: nothing is sent')
EXPECT_SOS = '$EXPECT_SOS'
assert mode == EXPECT_SOS, f'SOS is {mode} but {EXPECT_SOS} was expected (see --expect-live-sos)'"
cat "$OUT/last.log"

if systemctl is-enabled basira.service >/dev/null 2>&1; then
    check "Service is running" systemctl is-active --quiet basira.service
    check "API answers" bash -c "curl -fsS --max-time 3 http://127.0.0.1:\${BASIRA_API_PORT:-8765}/health"
    # What the phone uses. Fails when the API only listens on 127.0.0.1 (BASIRA_API_HOST).
    LAN_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
    if [ -n "$LAN_IP" ]; then
        check "API answers on the Wi-Fi address ($LAN_IP)" \
            bash -c "curl -fsS --max-time 3 http://$LAN_IP:\${BASIRA_API_PORT:-8765}/health"
    else
        skip "API on the Wi-Fi address (no network address)"
    fi
else
    skip "systemd service is not installed"
fi

if command -v hailortcli >/dev/null; then
    hailortcli fw-control identify 2>&1 | tee "$OUT/hailo.txt" | head -5
else
    skip "No Hailo accelerator software found (AI HAT+ not in use)"
fi

check "Power and thermal state" "$PY" "$APP/scripts/deploy/inspect_raspberry_pi.py" --out "$OUT/environment.json"

echo
echo "Passed $PASSED, failed $FAILED, skipped $SKIPPED. Details in $OUT"
[ "$FAILED" -eq 0 ]
