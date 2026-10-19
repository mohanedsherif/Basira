# Basira Smart Glasses

Basira is an AI-powered smart glasses prototype for visually impaired users. It streams video from an ESP32-CAM, detects objects with YOLO, estimates direction and distance, and announces results using bilingual English/Arabic voice output.

## Project Structure

```text
src/basira/                 Python application (installable package)
├── app.py                  Entry point: builds components from Config and runs them
├── config.py               All runtime settings
├── camera/                 Frame sources: MJPEG over WiFi, Pi Camera Module
├── vision/                 YOLO detector, face recognition, colour/currency/emotion, geometry
├── speech/                 Voice output (TTS queue, Piper), push-to-talk listener, phrases
├── assistant/              AI assistant: LLM client, prompts, command routing, memory
├── voice_command/          Hands-free voice commands (VAD + STT)
├── ui/                     Video window and headless (Pi) run loops
├── api/                    Local WiFi API for the mobile app
├── omi/                    Omi platform: BLE mic / photos / button / battery, cloud sync
├── sos/                    SOS: "Basira, help" / long press / app → photo to a caregiver on Telegram
└── tools/                  Setup CLIs: faces, calibration, OCR benchmark, doctor
tests/                      Unit tests (pytest)
mobile/                     Phone app (Expo, built from Omi's omiGlass app): SOS, manage faces
scripts/                    Raspberry Pi 5 setup, model download, YOLO→NCNN export, systemd service
hardware/basira_glass/      XIAO ESP32-S3 Sense firmware: camera + mic over WiFi (adapted from omiGlass)
hardware/omi_glass/         Stock Omi Glass firmware (BLE), unmodified copy from Omi
hardware/esp32_camera/      Original ESP32-CAM firmware (video only)
models/                     Local AI model weights (YOLO, Silero VAD)
licenses/                   Licence texts of reused third-party code
docs/                       Pi setup guide, report, system design, research
prototypes/                 Older experiments and reference prototypes
```

## Run

Install the package in editable mode (add extras as needed: `.[voice,omi,dev]`):

```powershell
python -m pip install -e .
Copy-Item .env.example .env  # optional local overrides; .env is loaded automatically
basira-doctor               # validate assets and optional services
basira                      # same as: python -m basira
```

Command-line tools installed with the package:

| Command | Same as | Purpose |
|---|---|---|
| `basira-faces` | `python -m basira.tools.faces` | Add / list / remove saved faces |
| `basira-calibrate` | `python -m basira.tools.calibrate` | Measure `FOCAL_LENGTH` for distance estimates |
| `basira-doctor` | `python -m basira.tools.doctor` | Validate configuration, assets and optional runtimes without exposing secrets |
| `basira-mobile-api` | `python -m basira.api.mobile` | Mobile app API alone (prints the pairing code) |
| `basira-omi-scan` | `python -m basira.omi.scan` | Find an Omi device, test its photo and mic |
| — | `python -m basira.sos` | SOS: `check` settings, `history`, `send-test --yes` to a test chat |

## Development

```powershell
python -m pip install -e .[dev]
pytest            # unit tests (tests/)
ruff check .      # lint
cd mobile; npm run typecheck; npm test; npx expo lint   # mobile app
```

## SOS (caregiver alert)

Say **"Basira, help"** or **"يا بصيرة، إلحقني"**, hold the GPIO button or the
Omi pendant button for 2 seconds, or tap **SOS / طلب مساعدة** in the mobile app.
Basira says "Sending help", takes a current photo, and sends it with the time to
a caregiver through a Telegram bot. An SOS from the app also includes a map link
to the phone's location. Basira then says whether Telegram accepted the
alert (which does not prove the caregiver has read it). One SOS is accepted per 60 seconds, from any trigger, and every request
is kept in the SOS history.

Setup: create a bot with @BotFather, then set `TELEGRAM_BOT_TOKEN` and
`TELEGRAM_CHAT_ID` in `.env` (see [.env.example](.env.example)). Check it with
`python -m basira.sos check`. SOS needs internet access to Telegram and
**does not contact emergency services**. Full guide, failure handling and a
safe manual test: [docs/sos.md](docs/sos.md).

## Current Prototype Features

- ESP32-CAM MJPEG stream reader with reconnect handling
- YOLO object detection using `models/yolo11n.pt`
- Direction and distance estimation
- Danger-zone alerts
- Obstacle warning from depth (MiDaS), see below
- Bilingual English/Arabic voice output
- Priority voice queue with interrupt support
- Audio caching and local TTS fallback
- Color detection
- Currency detection prototype
- Scene summary and keyboard controls

## Obstacle Warning (depth)

YOLO only knows 80 kinds of object. The obstacle warning covers everything else,
such as walls, poles, open doors and low branches. Every 0.4 s, MiDaS v2.1 small
estimates depth across the frame and Basira checks the left, middle and right thirds:

- **"Stop! Obstacle ahead, the right looks more open"**: something is within 1 m ahead.
  This is said on the first sighting and interrupts other speech.
- **"Obstacle ahead, 1.5 meters"**: something is within 2 m ahead, or within 0.7 m
  to one side. It must be seen on two checks in a row first.
- An alert repeats quickly only while the obstacle gets closer. Otherwise it repeats
  every 12 s. When YOLO already names the object, Basira says the name, not "obstacle".

Setup:
1. Run `python scripts/download_models.py` to get `models/midas_v21_small_256.onnx`.
   It runs with OpenCV, so no PyTorch is needed. Without the model, Basira prints
   `OBSTACLE WARNING OFF` at start.
2. **Calibrate on the real glasses.** MiDaS depth is only relative. Look at a wall
   1.5 m away and run `python -m basira.tools.calibrate depth 1.5 --save`.
   The result is validated, stored atomically in `.runtime/calibration.json`, and
   loaded automatically. While running, the scale is also refined from
   YOLO objects of known height.

**Limits:** it checks the band of the frame at body and head height, the area a
white cane misses. It does **not** detect drop-offs, kerbs or steps down. Distances
are rough. It supports a cane or guide dog and does not replace them. Settings are
in the "Obstacle warning" section of `src/basira/config.py`. The video window shows
the live distances (`Depth L/A/R`) for tuning.

The stock COCO model detects `motorcycle` (not `motorbike`). `door` and `stairs`
are not advertised as named detections; depth may still warn about their visible
geometry, but it cannot identify a doorway or a step/drop-off.

## AI Assistant (inspired by Omi / omiGlass)

- **D** — AI scene description (hazards first, positions, people, text)
- **R** — read visible text aloud, in its own language (offline OCR, see below); **X** stops reading
- **A** — ask a question by voice, answered from memory + the current view
- **T** — spoken recap of today
- Background memory: a short scene note is saved every 30 s when the view changes (`.runtime/memory.db`)

Setup: install [Ollama](https://ollama.com) and run `ollama pull qwen2.5vl:3b`.
For voice questions also run `pip install sounddevice faster-whisper`.
Settings are in the "AI assistant" and "Memory" sections of `src/basira/config.py`.

## Text Reading (offline OCR)

"Read this" takes a fresh, high-resolution photo and checks it for blur,
darkness, glare and tilt. It cleans the image up with OpenCV and recognises
Arabic and English with **Tesseract 5, fully offline**. Then it reads the text
aloud in natural reading order, right to left for Arabic and left to right for
English, including mixed lines. Each language is spoken in its own voice.

- **Reading controls:** stop, pause, continue, read again, read slowly and next
  paragraph all work by voice. You can say them *while* Basira is reading. A
  short press of the button also stops reading.
- **Feedback:** if Basira can't read anything, it says so and asks once for a
  better view ("Move a little closer", "It's too dark"). It never makes text up.
  If some words are uncertain it says so, and for medicine labels, doses or
  warnings it asks you to double-check.
- **Privacy:** photos are never saved. By default the text is spoken only with
  offline voices (Piper), and it is not written to the logs. The text is kept in
  memory for "read again" for 10 minutes, then dropped.
- **Safety:** an SOS cancels reading and OCR immediately. Danger alerts interrupt
  the reading, which then resumes.

Install: `sudo apt install tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng`
(included in `scripts/pi_setup.sh`). Without Tesseract, "read" falls back to
the vision LLM. Details, settings, benchmarks and the hardware test procedure
are in [docs/ocr.md](docs/ocr.md).

## Hands-free Voice Commands

With the Basira Glass firmware (`hardware/basira_glass`), the glasses' mic is
streamed to `src/basira/voice_command`, which detects speech (Silero VAD),
transcribes it (local Whisper, or Deepgram), and triggers the matching action:

| Say | Action |
|---|---|
| "What's in front of me?" / "إيه قدامي" | AI scene description |
| "Read this" / "What does this say?" / "اقرأ النص" / "بصيرة اقرئي" | Read text aloud (offline OCR) |
| "Read the sign" / "اقرأ اليافطة" · "Read this page" / "اقرأ الورقة" | Read in sign / document mode |
| "Stop reading" / "وقف القراءة" · "Pause reading" | Stop / pause reading |
| "Continue reading" / "كمل قراءة" · "Read again" / "عيد الكلام" | Resume / replay (from memory, no new photo) |
| "Read slowly" / "اقرأ ببطء" · "Read next paragraph" | Slower voice / skip to the next paragraph |
| "Basira, save this text" / "يا بصيرة، احفظ الكلام ده" | Save the text just read to local memory |
| "Who is this?" / "مين ده" | Describe the person in front |
| "Recap my day" / "لخص" | Daily recap |
| "Basira, <any question>" / "بصيرة، ..." | Ask a question (wake word required) |
| "Basira, remember this is Ahmed" / "يا بصيرة، احفظ ده أحمد" | Save the face in view (wake word required) |
| "Basira, forget Ahmed" / "يا بصيرة، انسى أحمد" | Delete a saved face (wake word required) |
| "Who do you know?" / "تعرف مين" | List saved people |
| "Basira, learn my voice" / "يا بصيرة، احفظ صوتي" | Learn the wearer's voice (say it 2-3 times) |
| "Basira, remember this voice is Ahmed" / "يا بصيرة، احفظ الصوت ده أحمد" | Save the voice of whoever just spoke |
| "Who is talking?" / "مين بيتكلم" | Name the last speaker |
| "What do I need to do?" / "ورايا ايه" | Read open tasks from conversations |
| "Basira, done with the dentist" / "يا بصيرة، خلصت ..." | Mark a task done |
| "Basira, translate" / "Basira, stop translating" | Live translation on / off |
| "Basira, help" / "يا بصيرة، إلحقني" | SOS to the caregiver ([docs/sos.md](docs/sos.md)) |

## Conversations, Speaker ID and Translation (adapted from Omi)

These build on Omi's backend, adapted to run offline on the Pi with the local
LLM. They need hands-free voice commands to be running.

- **Conversation memory:** speech that isn't a command is kept as a transcript.
  After 2 minutes of silence (Omi's timeout), the LLM decides if it is worth
  keeping, then writes a title, a summary, action items and facts about the
  wearer and the people they know. "Basira, <question>" uses them to answer,
  including questions about "yesterday" or "today" (`.runtime/conversations.db`).
- **Speaker identification:** each sentence is labelled with who said it, using
  the WeSpeaker model Omi's diarizer uses (ONNX via `sherpa-onnx`; get the model
  with `python scripts/download_models.py`). Voiceprints stay in `.runtime/speakers.db`.
- **Live translation:** when on, speech in another language is translated into
  `TRANSLATE_TARGET` (Arabic by default) and spoken. The wearer's own voice is
  never translated.

Settings are in the "Conversations", "Speaker identification" and "Live
translation" sections of `src/basira/config.py`. Set `USER_NAME` to the wearer's
name so facts read "Mohanad prefers..." instead of "the wearer prefers...".

## Face Recognition

"Who is this?" names people Basira knows ("Ahmed on your left"). This works
offline and needs no LLM. For anyone Basira doesn't know, it falls back to a
vision-LLM description. Known people are also announced automatically when
they come into view, at most once every 2 minutes each.

- **Models:** OpenCV's built-in YuNet (detection) and SFace (recognition), so
  no extra pip package is needed.
- **Download the models:** `python scripts/download_models.py`
- **Add people from photos** (useful for a caregiver):
  `python -m basira.tools.faces add "Ahmed" a.jpg b.jpg`
- **Other commands:** `list`, `remove NAME`, `test photo.jpg`
- **Privacy:** faces are stored only on the device, in `.runtime/faces.db`,
  and are never synced to Omi.

### Mobile app

The phone app in [mobile/](mobile/README.md) has an SOS button and SOS history,
and it adds people from the phone. You
can take a photo, choose one from the gallery, or use what the glasses see
now. It also lists and deletes saved people.

1. Run `python -m basira.api.mobile --serve`, or start Basira. Either one
   prints the address and pairing code.
2. In `mobile/`, run `npx expo start`.
3. Scan the QR code with **Expo Go** on your phone.

Setup: `pip install onnxruntime faster-whisper`. Set `GLASSES_AUDIO_URL` in
`config.py`. To test without the glasses, set `VOICE_COMMAND_SOURCE = "mic"`
and `pip install sounddevice`. For Deepgram, set `VOICE_COMMAND_STT = "deepgram"`
and the `DEEPGRAM_API_KEY` environment variable.

## Raspberry Pi 5 + Omi

Basira runs standalone on a Raspberry Pi 5 (8 or 16 GB):
- **Pi Camera Module 3 Wide:** real-time obstacle alerts.
- **Omi device over Bluetooth:** mic for voice commands, on-demand Omi Glass photos for describe/read, battery status, and the pendant / DevKit button (Omi Glass sends no button events).
- **Optional:** sync of the memory log to the wearer's Omi app, and Omi chat tools so the Omi app can ask Basira questions or send spoken messages through the glasses.

Setup, hardware list and config are in [docs/pi5_setup.md](docs/pi5_setup.md).

```bash
bash scripts/pi_setup.sh
python -m basira.omi.scan --photo --audio 5   # test the Omi device
python -m basira
```

## Third-Party Code

The glasses firmware and the voice-activity-detection code are adapted from
[Omi](https://github.com/BasedHardware/omi) by Based Hardware (MIT licence).
See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for what was reused and
what was changed.

## Notes

The configured camera stream is in `src/basira/config.py`. Emotion detection is optional and requires adding `models/emotion_model.tflite`.
