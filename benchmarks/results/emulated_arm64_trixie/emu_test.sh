#!/usr/bin/env bash
# Runs INSIDE an emulated linux/arm64 Debian container. Mirrors a fresh Pi: Raspberry Pi apt
# repo, release copied to ~/basira, then the real setup_pi.sh. Not a Raspberry Pi.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
step() { printf '\n##### %s  [%s]\n' "$*" "$(date +%T)"; }
step "base packages + Raspberry Pi apt repository"
apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates curl gnupg sudo python3 >/dev/null
. /etc/os-release
# The keyring package, as on Raspberry Pi OS (the bare .gpg.key has a SHA-1 binding Debian 13 rejects).
curl -fsSL -o /tmp/keyring.deb http://archive.raspberrypi.com/debian/pool/main/r/raspberrypi-archive-keyring/raspberrypi-archive-keyring_2025.1+rpt1_all.deb
dpkg -i /tmp/keyring.deb >/dev/null
ls /usr/share/keyrings/ | grep -i raspberrypi
KEY=$(ls /usr/share/keyrings/raspberrypi-archive-keyring*.gpg 2>/dev/null | head -1)
echo "deb [signed-by=$KEY] http://archive.raspberrypi.com/debian/ $VERSION_CODENAME main" > /etc/apt/sources.list.d/raspi.list
apt-get update -qq
step "copy the release like deploy_pi.sh does"
mkdir -p ~/basira
cp -a /release/app ~/basira/app
cp -a /release/models ~/basira/models
ln -sfn ~/basira/models ~/basira/app/models
(cd ~/basira/app && sha256sum --quiet -c MANIFEST.sha256) && (cd ~/basira/models && sha256sum --quiet -c MANIFEST.sha256) && echo "checksums OK"
step "setup_pi.sh --edition $EDITION"
cd ~/basira/app
bash scripts/deploy/setup_pi.sh --edition "$EDITION"
step "post-install checks"
PY=~/basira/venv/bin/python
$PY scripts/deploy/check_torch.py --expect-cpu
$PY -c 'from picamera2 import Picamera2; import numpy, cv2; print("picamera2 import OK; numpy", numpy.__version__, numpy.__file__); print("cv2", cv2.__version__)'
export BASIRA_PROFILE=basira-$EDITION BASIRA_RUNTIME_DIR=~/basira/data BASIRA_MODELS_DIR=~/basira/models BASIRA_ENV_FILE=~/basira/.env PYTHONPATH=~/basira/app/src
$PY - <<'PY'
import sys, time, numpy as np, cv2
from basira.config import Config
print("profile", Config.PROFILE, "problems", Config.validate())
print("OCR", Config.OCR_ENABLED, "faces", Config.FACE_RECOGNITION, "depth", Config.DEPTH_ESTIMATION, "currency", Config.CURRENCY_DETECTION, "emotion", Config.EMOTION_DETECTION)
from basira.inference.model_manager import ModelManager
m = ModelManager(input_size=Config.INPUT_SIZE, threads=Config.INFERENCE_THREADS, warmup_runs=1)
info = m.load(Config.MODEL_PATH, Config.MODEL_BACKEND, Config.FALLBACK_MODEL_PATH)
from ultralytics.utils import ASSETS
img = cv2.resize(cv2.imread(str(ASSETS / "bus.jpg")), (info.input_size, info.input_size))
r = m.predict(img, conf=0.4)
print("model", info.path, info.format, "fallback" if info.is_fallback else "primary")
print("detections", sorted(d.label for d in r.detections))
print("torchvision imported by detection:", "torchvision" in sys.modules)
PY
$PY -c 'import easyocr' 2>&1 | tail -1 || true
$PY -m pip list --format=freeze | wc -l
du -sh ~/basira/venv
step "done"
