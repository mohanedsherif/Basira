#!/usr/bin/env bash
# One-time setup of Basira on a Raspberry Pi 5 (Raspberry Pi OS Bookworm, 64-bit).
# Run from the repo root:  bash scripts/pi_setup.sh
set -euo pipefail

sudo apt update
sudo apt install -y python3-venv python3-picamera2 python3-gpiozero \
    libopus0 libopus-dev libportaudio2 bluez ffmpeg \
    tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng   # offline text reading (docs/ocr.md)

# --system-site-packages so the venv sees apt's picamera2 (it can't be pip-installed)
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
pip install --upgrade pip
pip install -e ".[voice,omi,pi]"

# Face recognition models (OpenCV YuNet + SFace)
python scripts/download_models.py

# YOLO → NCNN (the Pi runs it ~3-5x faster than PyTorch)
python scripts/export_ncnn.py

# Offline Piper voices (English + Arabic)
mkdir -p models/piper
base=https://huggingface.co/rhasspy/piper-voices/resolve/main
for v in en/en_US/lessac/medium/en_US-lessac-medium ar/ar_JO/kareem/medium/ar_JO-kareem-medium; do
    f=$(basename "$v")
    [ -f "models/piper/$f.onnx" ] || curl -L -o "models/piper/$f.onnx" "$base/$v.onnx"
    [ -f "models/piper/$f.onnx.json" ] || curl -L -o "models/piper/$f.onnx.json" "$base/$v.onnx.json"
done

# Local vision LLM
if ! command -v ollama >/dev/null; then
    curl -fsSL https://ollama.com/install.sh | sh
fi
ollama pull qwen2.5vl:3b

echo
echo "Done. Next: edit src/basira/config.py for the Pi (see docs/pi5_setup.md), then:"
echo "  . .venv/bin/activate && python -m basira"
