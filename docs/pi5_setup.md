# Basira on Raspberry Pi 5 + Omi

The Raspberry Pi 5 is Basira's brain. The Omi platform supplies the wearable
microphone, on-demand photos, the button and the battery status, and optionally
cloud sync.

## Why the video comes from a Pi camera

Obstacle alerts need 10+ frames per second with no network in the path.

- **Omi Glass** sends a photo over BLE in 200-byte chunks and takes seconds per
  image. That is fine for "describe" and "read", but far too slow for obstacles.
- **Pi Camera Module 3 Wide** on the Pi 5 CSI port gives Basira real-time frames
  with zero network latency. YOLO runs on these frames through NCNN.

| Job | Hardware | Link |
|---|---|---|
| Real-time obstacles, distance, colour, currency | Pi Camera Module 3 **Wide** (120°) | CSI ribbon (Pi 5 22-pin ↔ camera 15-pin, 30–50 cm, routed along the glasses arm) |
| Voice commands (mic) | Omi Glass or Omi pendant | BLE, Opus |
| High-quality stills for describe / read | Omi Glass camera | BLE photo on demand |
| Button (tap = describe, double = read, hold = who is this, hold 2 s = SOS) | Omi pendant / DevKit, or a GPIO button on the Pi | BLE / GPIO |
| Speech output | Bone-conduction headset | Bluetooth or USB audio (the Pi 5 has no 3.5 mm jack) |
| Power | 27 W USB-C PD power bank | USB-C |
| Cooling | Official Pi 5 Active Cooler | required: YOLO and the LLM keep the CPU busy |

**RAM.** 8 GB runs YOLO, Whisper small and `qwen2.5vl:3b` together. 16 GB gives
headroom for a larger vision model.

**Optional: Raspberry Pi AI HAT+ (Hailo).** Add it later if you want 30+ FPS
detection.

## 1. Install

Start from Raspberry Pi OS Bookworm 64-bit:

```bash
git clone <this repo> ~/Basira && cd ~/Basira
bash scripts/pi_setup.sh
```

The script does five things:

1. Installs picamera2, libopus, bluez and Tesseract 5 with Arabic + English
   data (offline text reading, see [ocr.md](ocr.md)).
2. Creates `.venv` with `--system-site-packages`.
3. Runs `pip install -e .[voice,omi,pi]`.
4. Downloads the face models, exports YOLO to NCNN, and downloads the Piper
   voices (English + Arabic).
5. Installs Ollama and pulls `qwen2.5vl:3b`.

## 2. Configure the Pi profile

Copy `.env.example` to `.env`, set `BASIRA_FRAME_SOURCE=picamera` and
`BASIRA_HEADLESS=true`, then run `basira-doctor`. Use `basira-doctor --probe`
when the camera and Ollama should be online. Hardware is reported as `NOT TESTED`
until it is verified on the target Pi.

```python
FRAME_SOURCE         = "picamera"
MODEL_PATH           = str(PROJECT_ROOT / "models" / "yolo11n_ncnn_model")
HEADLESS             = True
BUTTON_GPIO          = 17          # optional push button between GPIO17 and GND
OMI_ENABLED          = True
VOICE_COMMAND_SOURCE = "omi_ble"   # Omi mic → hands-free commands
SNAPSHOT_SOURCE      = "omi_glass" # describe/read use an Omi Glass photo (falls back to the Pi camera)
```

**SOS to a caregiver.** Put `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in
`~/Basira/.env` (see `.env.example`), then run `python -m basira.sos check`. With
`BUTTON_GPIO` set in `src/basira/config.py` (a BCM pin number), holding the button for 2 s sends the SOS. Omi Glass can't
trigger SOS with its button: its 2-second hold powers it off. Setup and a safe
test procedure are in [sos.md](sos.md).

**Text reading** ("read this", "اقرأ") runs offline with Tesseract. With
`SNAPSHOT_SOURCE = "camera"` and a Pi camera, it takes a high-resolution still
(`OCR_STILL_MAX_SIDE`). Measure it on your Pi with
`python -m basira.tools.ocr_bench live --runs 10` ([ocr.md](ocr.md)).

**Calibrate distance** for the new camera (click the head and feet of a person
standing 2 m away):

```bash
python -m basira.tools.calibrate --source picamera --save
```

## 3. Omi Glass firmware

Flash the **stock** omiGlass firmware onto a Seeed XIAO ESP32-S3 Sense. No
changes are needed, because Basira speaks the Omi BLE protocol:

```bash
cd hardware/omi_glass
pio run -t upload
```

If the device is paired with the Omi phone app, unpair it first. BLE allows
only one central device at a time.

Test the link from the Pi:

```bash
python -m basira.omi.scan                      # list devices
python -m basira.omi.scan --photo --audio 5    # saves .runtime/omi_photo.jpg and omi_audio.wav
```

**Alternative: WiFi glasses.** `hardware/basira_glass` is WiFi firmware for the
same board. It serves MJPEG and PCM over HTTP. To use it, set
`FRAME_SOURCE = "mjpeg"` and `VOICE_COMMAND_SOURCE = "glasses"`.

**Add family and friends from photos** (2–3 clear photos of each person):

```bash
python -m basira.tools.faces add "Ahmed" ahmed1.jpg ahmed2.jpg
```

## 4. Run

```bash
. .venv/bin/activate && python -m basira
```

This runs headless. Type a letter and press Enter for the same keys as the
desktop window: D, R, A, T, S, M, L, Q.

To start Basira at boot:

```bash
sudo cp scripts/basira.service /etc/systemd/system/
sudo systemctl enable --now basira
journalctl -u basira -f
```

## 5. Optional: sync to the Omi app

Sync is local-first and off by default. When on, Basira sends its text memory
log to the wearer's Omi account as conversations: scene notes, what was read,
and questions with their answers. Omi summarises them, and the wearer or a
caregiver sees the day in the Omi app. Images and audio never leave the Pi.

1. In the Omi app, create an app with the **External Integration** capability
   and install it. Note its app ID and API key, and the wearer's user ID.
2. Put these in `~/Basira/.env`. The systemd unit loads this file; for manual
   runs, `export` the same variables in your shell.
   ```
   OMI_APP_ID=...
   OMI_APP_SECRET=...
   OMI_UID=...
   ```
3. Set `OMI_SYNC_ENABLED = True` in `config.py`.

## 6. Optional: ask Basira from Omi chat (Basira as an Omi app)

With this on, Omi's chat can call Basira as a tool. The wearer, or a caregiver
signed into the wearer's Omi account, can ask things like:

- "What did I read today?"
- "Where did I see my keys?"
- "What's in front of me right now?"
- "Tell me through my glasses that lunch is ready." Basira speaks this aloud.

1. Set `OMI_APP_ENABLED = True` in `config.py`. Set `OMI_UID` in `.env`; the
   server refuses requests for any other Omi user.
2. Basira now serves the tools on `127.0.0.1:8765`. It listens only on the Pi
   itself, so Omi reaches it through an HTTPS tunnel. Cloudflare Tunnel is free:
   ```bash
   # install cloudflared (see developers.cloudflare.com), then:
   cloudflared tunnel --url http://127.0.0.1:8765
   ```
   This quick-tunnel URL changes on every restart. For daily use, create a
   named tunnel so the URL stays the same.
3. In the Omi app, open your Basira app (**External Integration** capability):
   - Set **App Home URL** to `https://<tunnel>`.
   - Set **Chat Tools Manifest URL** to `https://<tunnel>/.well-known/omi-tools.json`.
   - Save, and Omi fetches the tools.
4. Test from the Pi:
   ```bash
   curl -s localhost:8765/.well-known/omi-tools.json
   curl -s -X POST localhost:8765/tools/search -H 'Content-Type: application/json' -d '{"uid":"<OMI_UID>","query":"pharmacy"}'
   ```

| Tool | What it returns |
|---|---|
| `basira_recent_memory` | Log of the last N minutes (default 60) |
| `basira_search_memory` | Memories matching words, e.g. text that was read |
| `basira_today_log` | Today's log, for a day summary |
| `basira_current_view` | Objects detected now (direction, distance) and the latest scene note |
| `basira_speak` | Speaks a short message through the glasses |

## Feature map: Basira ↔ Omi

| Basira feature | Comes from |
|---|---|
| Obstacle / distance / danger / colour / currency / emotion | Basira (Pi camera + YOLO NCNN) |
| Hands-free voice commands | Omi mic over BLE → Silero VAD (from Omi) → Whisper / Deepgram |
| Face recognition (who is this, announcing known people) | Basira, offline (OpenCV YuNet + SFace); faces never leave the Pi |
| Describe, read text, who is this, ask | Basira + local Ollama, using an Omi Glass photo when available |
| Memory + daily recap | Basira SQLite, optionally synced to Omi conversations |
| Ask Basira from the Omi phone app | Basira chat tools (`omi/app_server.py`) |
| Button, battery warning | Omi BLE button / battery services |
| Speech output (EN + Egyptian Arabic) | Basira: edge-tts online, Piper offline |
