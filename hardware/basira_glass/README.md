# Basira Glass firmware (XIAO ESP32-S3 Sense)

This firmware turns a Seeed Studio XIAO ESP32-S3 Sense (camera + built-in PDM
mic) into Basira's glasses. It is adapted from Omi's
[omiGlass firmware](https://github.com/BasedHardware/omi/tree/main/omiGlass/firmware)
(MIT). See [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md) for what
was reused.

omiGlass sends one photo every 30 s plus Opus audio over BLE to the Omi phone
app. Basira Glass streams continuously over WiFi to the local Python services:

| Endpoint | Content | Consumer |
|---|---|---|
| `http://<ip>:81/stream` | MJPEG, 640x480 | `core/streamer.py` → YOLOv11 (`Config.STREAM_URL`) |
| `http://<ip>:81/capture` | one JPEG | debugging |
| `http://<ip>:82/audio` | raw PCM, signed 16-bit LE, mono, 16 kHz | `voice_command/` (`Config.GLASSES_AUDIO_URL`) |

The video endpoint matches the old ESP32-CAM firmware (`hardware/esp32_camera`),
so the YOLO pipeline needs no changes. Audio runs on a separate server so the
two long-lived streams don't block each other.

## Build and flash

1. `cp src/secrets.example.h src/secrets.h` and set your WiFi name and password
   (`secrets.h` is git-ignored).
2. `pio run -t upload` then `pio device monitor`. The serial log prints the IP.
3. Put that IP in `STREAM_URL` and `GLASSES_AUDIO_URL` in `src/basira/config.py`
   (or try `http://basira-glass.local:81/stream`).

On Windows, if the build fails with `xtensa-esp32s3-elf-g++: error: CreateProcess`,
the project path is too long for the toolchain: build from a short path
(e.g. `subst P: <this folder>` and run `pio run` from `P:\`).

Quick checks: open `http://<ip>:81/stream` in a browser. For audio:
`curl -s http://<ip>:82/audio --output mic.raw` for a few seconds, then
`ffplay -f s16le -ar 16000 -ch_layout mono mic.raw`.

## LED

Blinking: no WiFi · On: a client is streaming · Off: connected, idle.

## Settings

Everything is in `src/config.h`. If the image is upside down for how your
camera is mounted, change `CAMERA_VFLIP` / `CAMERA_HMIRROR`.
