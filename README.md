# Basira Smart Glasses

Basira is an AI-powered smart glasses prototype for visually impaired users. It streams video from an ESP32-CAM, detects objects with YOLO, estimates direction and distance, and announces results using bilingual English/Arabic voice output.

## Project Structure

```text
src/basira/              Python smart glasses application
hardware/esp32_camera/   ESP32-CAM firmware
models/                  Local AI model weights
docs/report/             Graduation report and presentation
docs/system_design/      Architecture diagrams and visual design assets
docs/resources/          Supporting research/resources
prototypes/              Older experiments and reference prototypes
```

## Run

```powershell
cd C:\Users\Mohanad sherif\dev\graduationProject
python -m pip install -r requirements.txt
$env:PYTHONPATH="src"
python -m basira
```

Or install it as a local package:

```powershell
python -m pip install -e .
basira
```

## Current Prototype Features

- ESP32-CAM MJPEG stream reader with reconnect handling
- YOLO object detection using `models/yolo11n.pt`
- Direction and distance estimation
- Danger-zone alerts
- Bilingual English/Arabic voice output
- Priority voice queue with interrupt support
- Audio caching and local TTS fallback
- Color detection
- Currency detection prototype
- Scene summary and keyboard controls

## Notes

The configured camera stream is in `src/basira/config.py`. Emotion detection is optional and requires adding `models/emotion_model.tflite`.
