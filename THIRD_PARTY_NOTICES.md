# Third-Party Code in Basira

Basira reuses and adapts parts of the following open-source projects. Every
reused file carries a header naming its source file and saying what was
changed. This document is the summary of those headers.

## Omi — Based Hardware

- Repository: https://github.com/BasedHardware/omi
- Version used: commit `29b3c322998ccc9e9b65114003a87f3509353348` (24 Sep 2026)
- Licence: MIT, Copyright (c) 2024 Based Hardware Contributors. Full text in
  [licenses/OMI-MIT.txt](licenses/OMI-MIT.txt)

| Basira file | Omi source | Reuse |
|---|---|---|
| `hardware/basira_glass/src/mic.cpp`, `mic.h` | `omiGlass/firmware/src/mic.cpp`, `mic.h` | Copied unchanged (attribution header added) |
| `hardware/basira_glass/src/config.h` | `omiGlass/firmware/src/config.h` | Adapted: pin map and mic settings reused; camera settings retuned; BLE/OTA/Opus/battery removed; WiFi ports added |
| `hardware/basira_glass/src/main.cpp` | `omiGlass/firmware/src/app.cpp` | Partly: `configure_camera()` and LED convention reused; WiFi + HTTP streaming is original |
| `hardware/basira_glass/platformio.ini` | `omiGlass/firmware/platformio.ini` | Adapted: board settings kept, BLE/Opus dependencies removed |
| `src/basira/voice_command/vad.py` | `backend/utils/stt/vad.py`, `backend/utils/stt/vad_gate.py` | Adapted: Silero ONNX inference near-verbatim; gate state machine turned from an STT audio gate into an utterance segmenter |
| `src/basira/voice_command/stt.py` (`DeepgramSTT`) | `backend/utils/stt/streaming.py` | Adapted: Deepgram model/options/language rules; websocket streaming replaced by a single REST request |
| `models/silero_vad.onnx` | `backend/utils/stt/assets/silero_vad.onnx` | Model file copied (originally from Silero VAD, below) |
| `src/basira/omi/protocol.py` | `app/lib/services/devices/models.dart`, `sdks/device/PROTOCOL.md`, `sdks/python/omi/decoder.py`, `app/.../omi_connection.dart` (`performGetImageListener`), `app/.../capture_controller.dart` (`streamButton`) | Protocol constants (BLE UUIDs, codec IDs, button states) and the audio/photo packet formats; Python code is original |
| `src/basira/omi/device.py`, `audio.py`, `photo.py`, `controls.py`, `scan.py` | Omi BLE protocol (above) | Original code that speaks the Omi protocol, so stock Omi firmware works unchanged |
| `mobile/src/lib/theme.ts`, `mobile/src/components/RoundButton.tsx` | `omiGlass/sources/app/components/theme.ts`, `RoundButton.tsx` | Adapted: extra colours; typography dependency removed; accessibility labels added |
| `mobile/src/lib/omiGlass.ts` | `omiGlass/sources/modules/useDevice.ts`, `app/DeviceView.tsx` (`usePhotos`), `modules/imaging.ts`, `utils/base64.ts` | Adapted: Web Bluetooth connection and photo reassembly; photos on demand instead of every 5 s; rotation fix for orientation 0; LLM agent removed |
| `src/basira/omi/app_server.py` | `docs/doc/developer/apps/ChatTools.mdx` | Implements Omi's chat-tools manifest/request format; code is original |
| `src/basira/omi/sync.py` | `backend/routers/integration.py`, `backend/models/conversation.py` | Calls Omi's public Import API; payload fields follow Omi's models |

**Not copied from Omi:** the Flutter mobile app (`app/`), the macOS/desktop app
(`desktop/`), the web app, plugins, and the backend services themselves
(personas, chat, memory extraction, Firebase/Redis/Typesense, speaker
identification, diarization, translation, payments). Basira talks to Omi
devices and the Omi Import API through the protocols above instead of
copying that code.

## OpenCV Zoo face models

- Repository: https://github.com/opencv/opencv_zoo
- Not stored in git. `scripts/download_models.py` downloads them into `models/`.
- Used by `src/basira/core/faces.py` through OpenCV's `FaceDetectorYN` and
  `FaceRecognizerSF` APIs.

| Model | Licence |
|---|---|
| `face_detection_yunet_2023mar.onnx` (YuNet) | MIT |
| `face_recognition_sface_2021dec.onnx` (SFace) | Apache-2.0 |

## Silero VAD — Silero Team

- Repository: https://github.com/snakers4/silero-vad
- Licence: MIT
- Used: `models/silero_vad.onnx` (v6 model, via Omi)

## Espressif CameraWebServer example

- Repository: https://github.com/espressif/arduino-esp32 (`libraries/ESP32/examples/Camera/CameraWebServer`)
- Licence: Apache-2.0
- Used: the MJPEG multipart framing in `hardware/basira_glass/src/main.cpp`
  (already used by Basira's earlier firmware in `hardware/esp32_camera/`).

## Libraries (dependencies, not copied code)

- `espressif/esp32-camera` (Apache-2.0): camera driver.
- `onnxruntime` (MIT): runs the VAD model.
- `faster-whisper` (MIT) with OpenAI Whisper models (MIT): local speech-to-text.
- Deepgram API (commercial cloud service): optional speech-to-text.
