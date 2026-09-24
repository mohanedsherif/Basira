/*
 * Basira Glass — build-time configuration.
 *
 * ---------------------------------------------------------------------------
 * ADAPTED from Omi by Based Hardware — omiGlass/firmware/src/config.h
 * https://github.com/BasedHardware/omi (commit 29b3c32)
 * MIT, Copyright (c) 2024 Based Hardware Contributors (licenses/OMI-MIT.txt)
 *
 * Reused as-is : XIAO ESP32-S3 Sense camera pin map, PDM mic pins and mic
 *                sample settings, status-LED pin.
 * Changed      : camera settings tuned for continuous WiFi streaming instead
 *                of one BLE photo every 30 s (frame rate over battery life).
 * Removed      : BLE / OTA / Opus / battery / power-state configuration.
 * Added (Basira): WiFi streaming ports and image-orientation flags.
 * ---------------------------------------------------------------------------
 */
#ifndef BASIRA_CONFIG_H
#define BASIRA_CONFIG_H

// ── Device ──────────────────────────────────────────────────────────────────
#define DEVICE_HOSTNAME "basira-glass"   // mDNS name: http://basira-glass.local
#define FIRMWARE_VERSION "1.0.0"

// ── WiFi streaming (Basira) ─────────────────────────────────────────────────
// Port 81 /stream matches the old ESP32-CAM firmware, so Config.STREAM_URL
// and core/streamer.py work unchanged. Audio runs on its own HTTP server so a
// long-lived video stream never blocks the audio stream (one task per server).
#define VIDEO_HTTP_PORT 81   // GET /stream (MJPEG), GET /capture (one JPEG)
#define AUDIO_HTTP_PORT 82   // GET /audio  (raw PCM, see below)
#define VIDEO_FRAME_INTERVAL_MS 0   // extra delay between frames; 0 = as fast as possible

// ── Camera (Omi values changed for streaming) ───────────────────────────────
#define CAMERA_FRAME_SIZE FRAMESIZE_VGA   // 640x480 — same as omiGlass
#define CAMERA_JPEG_QUALITY 12            // omiGlass: 25 (smaller BLE photos)
#define CAMERA_XCLK_FREQ 20000000         // omiGlass: 6 MHz (power saving)
#define CAMERA_FB_COUNT 2                 // omiGlass: 1; 2 buffers = smoother stream

// omiGlass mounts the camera upside down and tags photos for the phone app to
// rotate. Basira's Python pipeline expects upright frames, so flip on-sensor.
#define CAMERA_VFLIP 1
#define CAMERA_HMIRROR 1

// ── Microphone (from omiGlass) ──────────────────────────────────────────────
// Streamed as raw little-endian signed 16-bit mono PCM (no Opus).
#define MIC_CLK_PIN 42           // PDM clock
#define MIC_DATA_PIN 41          // PDM data
#define MIC_SAMPLE_RATE 16000
#define MIC_SAMPLE_RATE_STR "16000"   // HTTP header value; keep in sync
#define MIC_BUFFER_SAMPLES 1600  // 100 ms per read
#define MIC_GAIN 2

// ── XIAO ESP32-S3 Sense pins (from omiGlass) ────────────────────────────────
#define PWDN_GPIO_NUM -1
#define RESET_GPIO_NUM -1
#define XCLK_GPIO_NUM 10
#define SIOD_GPIO_NUM 40
#define SIOC_GPIO_NUM 39
#define Y9_GPIO_NUM 48
#define Y8_GPIO_NUM 11
#define Y7_GPIO_NUM 12
#define Y6_GPIO_NUM 14
#define Y5_GPIO_NUM 16
#define Y4_GPIO_NUM 18
#define Y3_GPIO_NUM 17
#define Y2_GPIO_NUM 15
#define VSYNC_GPIO_NUM 38
#define HREF_GPIO_NUM 47
#define PCLK_GPIO_NUM 13

#define STATUS_LED_PIN 21   // inverted: LOW = on

#endif // BASIRA_CONFIG_H
