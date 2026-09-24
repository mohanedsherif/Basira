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
| `hardware/omi_glass/` | `omiGlass/firmware/` (without `releases/` binaries) | Copied unchanged: stock firmware for Omi Glass over BLE |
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
| `src/basira/conversations/prompts.py` | `backend/utils/llm/conversation_processing.py` (`should_discard_conversation`, `get_transcript_structure`, `extract_action_items`), `backend/utils/prompts.py` (`extract_memories_prompt`), `backend/utils/translation_core/providers.py` (`_translation_prompt`) | Adapted: rules condensed for a 3B local model; structure, action items and facts merged into one JSON call; photo and calendar parts removed |
| `src/basira/conversations/recorder.py`, `store.py` | `backend/utils/conversations/process_conversation.py`, `relevance_rules.py` (`KEEP_WORD_COUNT`), `backend/routers/listen` (`conversation_timeout = 120`), `backend/models/conversation.py` | Adapted: same flow (timeout → discard check that fails open → structure → action items / facts); code is original, stored in local SQLite instead of Firestore |
| `src/basira/speech/speakers.py` (`select_speaker_match`) | `backend/utils/stt/speaker_match.py`, `backend/diarizer/embedding.py` | Adapted: matching rule and its measured threshold / margin copied; same WeSpeaker ResNet34-LM model, run as ONNX via sherpa-onnx instead of pyannote |
| `src/basira/conversations/translation.py` | `backend/utils/translation_language.py` (`classify_translation_need`) | Adapted: skip text already in the target language; translation runs on the local LLM instead of Gemini / NLLB |
| `src/basira/assistant/context.py`, `ASK_PROMPT` in `assistant/prompts.py` | `backend/utils/llm/chat.py` (`retrieve_context_dates_by_question`, `_get_qa_rag_prompt`) | Adapted: date range matched from day words instead of an LLM call; prompt sections (memories, user facts, previous messages, current time) follow Omi's |
| `src/basira/omi/app_server.py` | `docs/doc/developer/apps/ChatTools.mdx` | Implements Omi's chat-tools manifest/request format; code is original |
| `src/basira/omi/sync.py` | `backend/routers/integration.py`, `backend/models/conversation.py` | Calls Omi's public Import API; payload fields follow Omi's models |

**Not copied from Omi:** the Flutter mobile app (`app/`), the macOS/desktop app
(`desktop/`), the web app, plugins, and the cloud infrastructure (Firebase,
Redis, Typesense, the LLM gateway, GPU diarization servers, payments,
personas). Conversation processing, speaker identification, translation and
chat retrieval were adapted (table above) to run offline on the Pi instead.

Omi's CEO also gave the Basira author permission to reuse Omi's code; the MIT
licence already allows it as long as the notice in `licenses/OMI-MIT.txt` is kept.

## sherpa-onnx and the WeSpeaker model

- sherpa-onnx (Apache-2.0): https://github.com/k2-fsa/sherpa-onnx, installed with pip.
- `wespeaker_en_voxceleb_resnet34_LM.onnx`, from WeSpeaker (Apache-2.0),
  exported by sherpa-onnx. Not stored in git; `scripts/download_models.py`
  downloads it into `models/`.

## OpenCV Zoo face models

- Repository: https://github.com/opencv/opencv_zoo
- Not stored in git. `scripts/download_models.py` downloads them into `models/`.
- Used by `src/basira/vision/faces.py` through OpenCV's `FaceDetectorYN` and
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
