/*
 * Basira Glass firmware — Seeed Studio XIAO ESP32-S3 Sense.
 *
 * Streams the glasses' camera and microphone to the Basira Python services
 * over WiFi:
 *   http://<ip>:81/stream   MJPEG video  -> core/streamer.py -> YOLOv11 pipeline
 *   http://<ip>:81/capture  single JPEG  (debugging / still capture)
 *   http://<ip>:82/audio    raw PCM16 LE mono 16 kHz -> voice_command module
 *
 * ---------------------------------------------------------------------------
 * Provenance
 *   ADAPTED from Omi by Based Hardware — omiGlass/firmware/src/app.cpp
 *   https://github.com/BasedHardware/omi (commit 29b3c32)
 *   MIT, Copyright (c) 2024 Based Hardware Contributors (licenses/OMI-MIT.txt)
 *     - configure_camera(): taken from omiGlass, settings moved to config.h
 *     - microphone: omiGlass mic.cpp/mic.h used unchanged
 *     - LED inverted-logic convention: from omiGlass
 *   Omi code NOT used: BLE services, Opus encoding, OTA, battery monitoring,
 *   power button / deep sleep, photo-interval scheduling.
 *
 *   The MJPEG multipart framing follows Espressif's CameraWebServer example
 *   (Apache-2.0), as already used by Basira's ESP32-CAM firmware
 *   (hardware/esp32_camera/app_httpd.cpp).
 *
 *   ORIGINAL Basira code: WiFi setup, the two HTTP servers, the /stream,
 *   /capture and /audio handlers, and the mic -> HTTP bridge.
 * ---------------------------------------------------------------------------
 */
#include <Arduino.h>
#include <ESPmDNS.h>
#include <WiFi.h>

#include "config.h"
#include "esp_camera.h"
#include "esp_http_server.h"
#include "mic.h"

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Copy src/secrets.example.h to src/secrets.h and set your WiFi credentials"
#endif

static httpd_handle_t video_httpd = nullptr;
static httpd_handle_t audio_httpd = nullptr;
static volatile int video_clients = 0;
static volatile bool audio_client = false;

// ---------------------------------------------------------------------------
// Camera — from omiGlass configure_camera()
// ---------------------------------------------------------------------------
static bool configure_camera()
{
    camera_config_t config;
    config.ledc_channel = LEDC_CHANNEL_0;
    config.ledc_timer = LEDC_TIMER_0;
    config.pin_d0 = Y2_GPIO_NUM;
    config.pin_d1 = Y3_GPIO_NUM;
    config.pin_d2 = Y4_GPIO_NUM;
    config.pin_d3 = Y5_GPIO_NUM;
    config.pin_d4 = Y6_GPIO_NUM;
    config.pin_d5 = Y7_GPIO_NUM;
    config.pin_d6 = Y8_GPIO_NUM;
    config.pin_d7 = Y9_GPIO_NUM;
    config.pin_xclk = XCLK_GPIO_NUM;
    config.pin_pclk = PCLK_GPIO_NUM;
    config.pin_vsync = VSYNC_GPIO_NUM;
    config.pin_href = HREF_GPIO_NUM;
    config.pin_sccb_sda = SIOD_GPIO_NUM;
    config.pin_sccb_scl = SIOC_GPIO_NUM;
    config.pin_pwdn = PWDN_GPIO_NUM;
    config.pin_reset = RESET_GPIO_NUM;
    config.xclk_freq_hz = CAMERA_XCLK_FREQ;
    config.frame_size = CAMERA_FRAME_SIZE;
    config.pixel_format = PIXFORMAT_JPEG;
    config.fb_count = CAMERA_FB_COUNT;
    config.jpeg_quality = CAMERA_JPEG_QUALITY;
    config.fb_location = CAMERA_FB_IN_PSRAM;
    config.grab_mode = CAMERA_GRAB_LATEST;

    esp_err_t err = esp_camera_init(&config);
    if (err != ESP_OK) {
        Serial.printf("Camera init failed with error 0x%x\n", err);
        return false;
    }

    // Basira: flip on-sensor instead of omiGlass's orientation metadata
    sensor_t *s = esp_camera_sensor_get();
    s->set_vflip(s, CAMERA_VFLIP);
    s->set_hmirror(s, CAMERA_HMIRROR);

    Serial.println("Camera initialized.");
    return true;
}

// ---------------------------------------------------------------------------
// Video server (port 81) — Basira
// ---------------------------------------------------------------------------
#define PART_BOUNDARY "123456789000000000000987654321"
static const char *STREAM_CONTENT_TYPE = "multipart/x-mixed-replace;boundary=" PART_BOUNDARY;
static const char *STREAM_BOUNDARY = "\r\n--" PART_BOUNDARY "\r\n";
static const char *STREAM_PART = "Content-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n";

static esp_err_t stream_handler(httpd_req_t *req)
{
    char part_buf[64];
    esp_err_t res = httpd_resp_set_type(req, STREAM_CONTENT_TYPE);
    if (res != ESP_OK) {
        return res;
    }
    httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");

    video_clients++;
    Serial.println("[video] client connected");
    while (true) {
        camera_fb_t *fb = esp_camera_fb_get();
        if (!fb) {
            Serial.println("[video] frame capture failed");
            res = ESP_FAIL;
            break;
        }
        size_t hlen = snprintf(part_buf, sizeof(part_buf), STREAM_PART, fb->len);
        res = httpd_resp_send_chunk(req, STREAM_BOUNDARY, strlen(STREAM_BOUNDARY));
        if (res == ESP_OK) {
            res = httpd_resp_send_chunk(req, part_buf, hlen);
        }
        if (res == ESP_OK) {
            res = httpd_resp_send_chunk(req, (const char *) fb->buf, fb->len);
        }
        esp_camera_fb_return(fb);
        if (res != ESP_OK) {
            break;   // client went away
        }
        if (VIDEO_FRAME_INTERVAL_MS > 0) {
            delay(VIDEO_FRAME_INTERVAL_MS);
        }
    }
    video_clients--;
    Serial.println("[video] client disconnected");
    return res;
}

static esp_err_t capture_handler(httpd_req_t *req)
{
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) {
        httpd_resp_send_500(req);
        return ESP_FAIL;
    }
    httpd_resp_set_type(req, "image/jpeg");
    httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
    esp_err_t res = httpd_resp_send(req, (const char *) fb->buf, fb->len);
    esp_camera_fb_return(fb);
    return res;
}

// ---------------------------------------------------------------------------
// Audio server (port 82) — Basira
// Bridges omiGlass's mic callback to a chunked HTTP response. The handler runs
// on the audio server's own task and keeps pumping the mic until the client
// disconnects, so only one audio client is served at a time.
// ---------------------------------------------------------------------------
static httpd_req_t *audio_req = nullptr;
static volatile bool audio_send_ok = false;

static void on_mic_data(int16_t *data, size_t samples)
{
    if (audio_req == nullptr || !audio_send_ok) {
        return;
    }
    if (httpd_resp_send_chunk(audio_req, (const char *) data, samples * sizeof(int16_t)) != ESP_OK) {
        audio_send_ok = false;
    }
}

static esp_err_t audio_handler(httpd_req_t *req)
{
    if (!mic_is_running()) {
        httpd_resp_send_500(req);
        return ESP_FAIL;
    }
    httpd_resp_set_type(req, "application/octet-stream");
    httpd_resp_set_hdr(req, "X-Audio-Format", "pcm_s16le");
    httpd_resp_set_hdr(req, "X-Audio-Sample-Rate", MIC_SAMPLE_RATE_STR);
    httpd_resp_set_hdr(req, "X-Audio-Channels", "1");

    audio_req = req;
    audio_send_ok = true;
    audio_client = true;
    Serial.println("[audio] client connected");
    while (audio_send_ok) {
        mic_process();   // reads ~100 ms from I2S, calls on_mic_data()
    }
    audio_req = nullptr;
    audio_client = false;
    Serial.println("[audio] client disconnected");
    return ESP_FAIL;   // socket is already broken; let httpd close it
}

static void start_servers()
{
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.server_port = VIDEO_HTTP_PORT;
    config.ctrl_port = 32769;
    config.stack_size = 8192;
    httpd_uri_t stream_uri = {.uri = "/stream", .method = HTTP_GET, .handler = stream_handler, .user_ctx = nullptr};
    httpd_uri_t capture_uri = {.uri = "/capture", .method = HTTP_GET, .handler = capture_handler, .user_ctx = nullptr};
    if (httpd_start(&video_httpd, &config) == ESP_OK) {
        httpd_register_uri_handler(video_httpd, &stream_uri);
        httpd_register_uri_handler(video_httpd, &capture_uri);
        Serial.printf("Video server on port %d\n", VIDEO_HTTP_PORT);
    }

    config.server_port = AUDIO_HTTP_PORT;
    config.ctrl_port = 32770;
    httpd_uri_t audio_uri = {.uri = "/audio", .method = HTTP_GET, .handler = audio_handler, .user_ctx = nullptr};
    if (httpd_start(&audio_httpd, &config) == ESP_OK) {
        httpd_register_uri_handler(audio_httpd, &audio_uri);
        Serial.printf("Audio server on port %d\n", AUDIO_HTTP_PORT);
    }
}

// ---------------------------------------------------------------------------
// WiFi + status LED — Basira
// LED (inverted, per omiGlass): blinking = no WiFi, on = streaming, off = idle
// ---------------------------------------------------------------------------
static void connect_wifi()
{
    WiFi.mode(WIFI_STA);
    WiFi.setHostname(DEVICE_HOSTNAME);
    WiFi.setSleep(false);   // modem sleep adds large latency to streaming
    WiFi.setAutoReconnect(true);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

    Serial.printf("Connecting to WiFi '%s'", WIFI_SSID);
    while (WiFi.status() != WL_CONNECTED) {
        digitalWrite(STATUS_LED_PIN, !digitalRead(STATUS_LED_PIN));
        delay(250);
        Serial.print(".");
    }
    Serial.println();
    Serial.printf("WiFi connected. Video: http://%s:%d/stream  Audio: http://%s:%d/audio\n",
                  WiFi.localIP().toString().c_str(), VIDEO_HTTP_PORT,
                  WiFi.localIP().toString().c_str(), AUDIO_HTTP_PORT);

    if (MDNS.begin(DEVICE_HOSTNAME)) {
        Serial.printf("mDNS: http://%s.local\n", DEVICE_HOSTNAME);
    }
}

static void update_led()
{
    if (WiFi.status() != WL_CONNECTED) {
        digitalWrite(STATUS_LED_PIN, (millis() / 250) % 2);
    } else {
        digitalWrite(STATUS_LED_PIN, (video_clients > 0 || audio_client) ? LOW : HIGH);
    }
}

void setup()
{
    Serial.begin(115200);
    Serial.printf("\nBasira Glass firmware %s\n", FIRMWARE_VERSION);

    pinMode(STATUS_LED_PIN, OUTPUT);
    digitalWrite(STATUS_LED_PIN, HIGH);   // off

    if (!configure_camera()) {
        Serial.println("Continuing without camera.");
    }
    if (mic_start()) {
        mic_set_callback(on_mic_data);
    } else {
        Serial.println("Continuing without microphone.");
    }

    connect_wifi();
    start_servers();
}

void loop()
{
    update_led();
    delay(100);
}
