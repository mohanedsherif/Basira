# BASIRA — Feature Gap Matrix and Requirements Traceability

Audit date: 2026-11-21 · Commit `c2db1a4`

Status words:
- **IMPLEMENTED**: code exists and automated tests exercise it (on Windows or in simulation)
- **PARTIALLY IMPLEMENTED**: some of the requirement exists, or it is built differently from the specification
- **MISSING**: no code
- **BROKEN**: code exists but cannot work as shipped
- **DISABLED**: code exists but is switched off in both Pi editions
- **NOT TESTED**: never run on the Raspberry Pi or the target hardware

**No feature has been run on the Raspberry Pi.** Every row below is NOT TESTED on Pi hardware as well, whatever its other status. Requirement text is from `docs/report/Basira_TM471_PartA23511175.docx`, chapter 3.

## 1. Functional requirements (FR-01 to FR-20)

| ID | Requirement (report) | Implementing files | Status | Test evidence | Limitations | Work to complete |
|---|---|---|---|---|---|---|
| FR-01 | Detect and classify ≥40 COCO categories in real time | `perception/detector.py`, `inference/model_manager.py`, `config.py:212-272` (57 entries, 54 are COCO classes) | **IMPLEMENTED** (Windows); NOT TESTED on Pi | `test_detector_logic.py` (31), `test_inference_integration.py`, `test_e2e_simulation.py::test_camera_to_announcement`; desktop benchmark 15.5 ms median at 416 px | `door`, `stairs`, `motorbike` cannot be produced (BUG-028). No tracking. In low-latency mode, low-priority classes are detected but not announced (`detector.py:251-255`) | Pi live-camera test (P-05) |
| FR-02 | Estimate distance in metres | `perception/distance.py`, `tools/calibrate.py`, `detector.py:277-314` | **PARTIALLY IMPLEMENTED / DISABLED** | `test_distance_and_depth.py` (27), `test_detector_logic.py::test_no_metres_without_calibration` | Metres only with a validated calibration file and only for 6 classes (`distance.py:24`). `basira-core.env:22` forces `DISTANCE_MODE=off`. No calibration exists for the IMX708. The pinhole estimate is single-object-height based. MiDaS is relative only | Calibrate on the IMX708 at the deployed resolution, validate in the field, then enable |
| FR-03 | Dominant colour of target classes | `perception/color_detector.py`, `detector.py:528-530` | **DISABLED** (`basira-core.env:15`, `basira-full.env:24`) | `test_small_utils.py` (unit only) | Fixed HSV ranges, no white balance or lighting compensation; says "unknown" (BUG-018) | Validation on real frames; fix BUG-018 |
| FR-04 | Urgent alert when an object covers >30% of the frame | `detector.py:374-386`, `config.py:156-157` | **PARTIALLY IMPLEMENTED** | `test_detector_logic.py::test_danger_zone_warns_once_and_replaces_the_normal_phrase` | Only `danger`/`high` classes (BUG-013). Global 8 s cooldown (BUG-004). Requires temporal confirmation first (`detector.py:523-525`). Silenced by mute (BUG-001) | Fix BUG-001/004/013 |
| FR-05 | Night vision: CLAHE when light is low | — (CLAHE exists only in `ocr_reader.py:46` for OCR) | **MISSING** | none | No brightness measurement and no enhancement in the detection path. The IMX708's auto-exposure is the only low-light handling | Implement mean-luminance detection, apply CLAHE/gamma before resize, then measure on dark footage |
| FR-06 | Facial emotion (report: DeepFace) | `perception/emotion_detector.py`, `detector.py:619-645` | **BROKEN / DISABLED**: the model file `models/emotion_model.tflite` does not exist (confirmed `ls models/`); `EMOTION_DETECTION=false` in both editions | `test_face_and_ocr.py` (stubbed paths only) | TFLite FER2013, not DeepFace. No model source pinned | Choose and license a model, add it to the release, validate. Or drop the requirement formally |
| FR-07 | OCR (report: Google Cloud Vision) and read aloud | `perception/ocr_reader.py` (EasyOCR, offline), `controller.py:71-95`, `camera/sources.py:284-291` (IMX708 still) | **PARTIALLY IMPLEMENTED**: offline EasyOCR instead of Cloud Vision; enabled in **full** only, off in core (`basira-core.env:9`) | `test_face_and_ocr.py::test_easyocr_reads_english_for_real` (Windows, real model); `scripts/evaluation/evaluate_ocr.py` | Deskew suspect (BUG-020); may try to download (BUG-021); Pi speed unknown | Pi test P-16 with real signs, Arabic and English |
| FR-08 | Recognise enrolled faces and announce names | `perception/face_recognizer.py` (YuNet + SFace), `tools/register_face.py` | **IMPLEMENTED** in **full** (Windows); OFF in core | `test_face_and_ocr.py` (real models on Windows) | Identity keyed by direction (`detector.py:533`); 30 s suppression bug (BUG-012); reload race (BUG-023); enrolment only through the CLI on the Pi | Pi test P-17 with consenting people; false-accept measurement |
| FR-09 | Banknotes by shape, edges and colour | `perception/currency_detector.py`, `detector.py:582-597, 647-664` | **DISABLED**, heuristic only ("Phase 2: replace with a trained classifier", line 4) | none specific | Guessed HSV ranges; denomination is only a colour guess; high false-positive risk | Trained classifier, or present as a prototype only |
| FR-10 | Arabic, English or both | `speech/voice.py:124-146`, `speech/tts.py` (Piper `ar_JO-kareem`, `en_US-lessac`, espeak-ng fallback) | **IMPLEMENTED** (Windows); NOT TESTED on Pi (no speaker) | `test_voice_pipeline.py::test_arabic_goes_to_the_arabic_voice`, `test_both_languages_speak_both`, `test_piper_really_synthesises` | Default is `en` (`config.py:152`). A runtime switch loses caching (BUG-010) and is not persisted | Fix BUG-010; listening test with native speakers |
| FR-11 | Phrases pre-generated at startup, cached, <50 ms playback | `voice.py:198-228, 398-414`; prewarm in `setup_pi.sh:194-197` | **PARTIALLY IMPLEMENTED**: offline WAV cache prebuilt at **setup**, not at startup (`PREWARM_AUDIO = not LOW_LATENCY`, `config.py:153`) | `test_voice_pipeline.py::test_prewarm_synthesises_each_phrase_once`, `test_urgent_phrases_are_in_the_prewarm_set` | Playback latency **not measured** anywhere; Pi has no speaker | Measure say()→audio-start on Pi with a speaker |
| FR-12 | Priority queue; danger overrides lower | `voice.py:27-28, 124-146, 175-188, 330-344` | **IMPLEMENTED with defects** | `test_danger_interrupts_lower_priority_playback`, `test_alert_queue_stays_bounded_but_danger_always_gets_in` | Mute drops danger (BUG-001); synthesis blocks the thread (BUG-011) | Fix BUG-001/011 |
| FR-13 | Configurable per-class cooldown | `config.py:212-272` (4th tuple field), `detector.py:515, 544` | **PARTIALLY IMPLEMENTED**: hard-coded in `config.py`; not configurable by env, API or app | `test_repeat_announcement_waits_for_the_cooldown` | Changing it requires editing code | Expose through a profile or settings file |
| FR-14 | Summary on user command | `detector.py:394-409`, `controller.py:36-37, 97-116`, GPIO `buttons.py:27`, API `commands/summary`, app button | **IMPLEMENTED** (simulation) | `test_scene_summary_on_request`, `test_summary_command` | Lost while the camera is down (BUG-016) | Fix BUG-016 |
| FR-15 | Mobile shows live detections via WebSocket | `mobile/App.js:115-142` (HTTP polling every 2 s), `api/server.py` `GET /detections` | **PARTIALLY IMPLEMENTED**: polling, not WebSocket; up to 2 s stale | `mobile/tests/api.test.mjs` (8/8), `tests/test_mobile_contract.py` | No push; no background updates | Accept polling formally, or add SSE/WebSocket |
| FR-16 | GPS turn-by-turn voice navigation | — | **MISSING** | none | No `expo-location`, no maps, no routing | Out of scope unless re-planned (large) |
| FR-17 | Emergency alert with GPS via push and SMS | `services/sos.py` (Telegram only), `api/server.py:146-171`, `mobile/App.js:160-174, 219-234`, GPIO hold `buttons.py:36-38` | **PARTIALLY IMPLEMENTED**: Telegram Bot API only, **dry run by default**; no SMS, no push; **the app never sends a location** (no `expo-location`; `App.js:165` sends only a message) | `test_sos.py` (36), `test_api.py` SOS tests; dry run only | BUG-002, BUG-003; the Pi needs internet for Telegram; GPIO SOS has no location | Add the phone location, fix BUG-002/003, do one consented live send (P-12) |
| FR-18 | Caregiver view: live feed and alert history | `mobile/App.js` (latest alert, detections list) | **PARTIALLY IMPLEMENTED**: no video feed, no SOS history screen (`sosList` unused), no caregiver role, LAN only | contract tests | — | SOS history screen; remote access is a design decision |
| FR-19 | Adjust language, confidence, mute and feature toggles remotely | API `POST /settings` (language, confidence, voice_rate), `commands/mute`; app: language and mute only | **PARTIALLY IMPLEMENTED**: no confidence control in the app, no feature toggles anywhere, settings not persisted | `test_settings_validate`, `test_confidence_is_clamped` | BUG-014 | Add persistence and safe ranges |
| FR-20 | Register faces from the app | `GET /faces`, `DELETE /faces/<id>` only; enrolment is `tools/register_face.py` on the Pi | **PARTIALLY IMPLEMENTED** (list/delete) / **MISSING** (registration) | `test_faces_list_and_delete` | Deletion without confirmation (BUG-029) | Enrolment endpoint with a consent step |

## 2. Non-functional requirements (NFR-01 to NFR-10)

| ID | Requirement | Implementation | Status | Evidence | Note |
|---|---|---|---|---|---|
| NFR-01 | Detection → voice onset ≤100 ms | Cached audio, priority queue, `voice.py` | **NOT TESTED**; **at risk by design** | Desktop: detection-ready median 40 ms after frame decode (stream benchmark). Audio onset not measured | Temporal confirmation (2 of 3 inferences, `config.py:109-111`) at a 0.132 s interval adds about 130-260 ms for any detection below 0.70 confidence. The 100 ms target holds only for "instant" detections (≥0.70) with cached audio |
| NFR-02 | YOLO <50 ms per frame on target | NCNN 416 px, 3 threads | **NOT TESTED on Pi** | Desktop only: 15.5 ms median, p95 18.4 ms (AMD Ryzen, **not a Pi**) | See the Pi plan in `PERFORMANCE_AUDIT.md` |
| NFR-03 | Reconnect to ESP32-CAM within 3 s | `camera/streamer.py` (retry 0.25 s); CSI adapter reopens (`sources.py:80-114`) | **IMPLEMENTED** (simulation); production now uses CSI | `test_streaming.py`, `test_picamera2_reopens_after_cable_failure` (fake Picamera2), desktop stream run with 2 forced reconnects | Real CSI unplug test P-09 not done |
| NFR-04 | 99% API uptime during demo | systemd `Restart=on-failure`, `WatchdogSec=30` (`deployment/basira.service`) | **NOT TESTED** | `test_watchdog_is_only_fed_while_the_detector_lives` | Soak test P-14 not done |
| NFR-05 | JWT with ≥1 h expiry and refresh | Static bearer token (`api/server.py:84-87`) | **MISSING** (different design) | `test_everything_else_requires_the_token` | Token never expires and cannot be rotated from the app |
| NFR-06 | HTTPS for all app↔backend traffic | Plain HTTP (`api/server.py`), `usesCleartextTraffic: true` (`mobile/app.json:34`) | **MISSING** | — | Token can be sniffed on shared Wi-Fi |
| NFR-07 | No visual UI on the glasses; voice only | `control/headless.py`, `pi.env:3` `DISPLAY=false` | **IMPLEMENTED** | `test_headless_*` (4 tests) | — |
| NFR-08 | Android and iOS without platform code | Expo SDK 57 app | **PARTIALLY IMPLEMENTED / NOT TESTED** | Only Node contract tests of `src/api.js`; the UI never ran in this audit | Build and run on one Android and one iOS device |
| NFR-09 | ≥4 h battery | — | **MISSING / NOT TESTED** | none | No battery hardware or monitoring code; only under-voltage flags are read (`performance_monitor.py:31-40`) |
| NFR-10 | Spring Boot backend, 100 WebSocket clients | Python stdlib `ThreadingHTTPServer` | **MISSING** (architecture changed) | — | Document the change; the requirement no longer matches the design |

## 3. Features named in the audit brief beyond FR/NFR

| Feature | Status | Evidence |
|---|---|---|
| YOLO11n NCNN loading and fallback | IMPLEMENTED (Windows); NOT TESTED on Pi | `model_manager.py:296-352`, `test_model_fallback.py` (8). Ultralytics 8.4.84 NCNN backend attribute `backend.net` verified (`ultralytics/nn/backends/ncnn.py:34`) |
| PyTorch/torchvision NMS check | IMPLEMENTED | `scripts/deploy/check_torch.py`; emulated ARM64 PASS (`BASIRA_TEST_RESULTS.md` E-07) |
| Low-light processing | **MISSING** | FR-05 |
| Moving-obstacle handling (approach speed, tracking) | **MISSING** | No tracker, `track_id` unused; no box-growth logic |
| Stale-frame protection | IMPLEMENTED | `detector.py:472-476`, `test_stale_frame_never_speaks` |
| Camera-failure announcement | IMPLEMENTED (simulation) | `detector.py:198-216`, `test_lost_camera_is_announced_and_repeated`; silenced by mute (BUG-001) |
| MiDaS depth | DISABLED (61% path-obstacle false-fire on general photos per `basira-full.env:14-15`) | `depth_estimator.py`; model in full release |
| Scene description (VLM/Ollama) | DISABLED; Ollama not installed (by instruction) | `scene_describer.py`; falls back to the YOLO summary |
| CLIP embeddings | **MISSING** | no code (grep) |
| Voice commands / push-to-talk / microphone | **MISSING** | no code; the Pi has no capture device (ENV-05) |
| GPIO buttons | IMPLEMENTED (gpiozero; mocked tests); NOT TESTED | `control/buttons.py`, `GPIO_ENABLED=false` by default, pins 0 (unwired) |
| ESP32-S3 / XIAO smart-glasses link | **MISSING** | `hardware/esp32_camera` is Espressif's stock CameraWebServer configured for **AI-Thinker** (`CameraWebServer.ino:25`), not XIAO ESP32-S3; no button or command protocol to the Pi |
| Bluetooth | **MISSING** | no code |
| Battery / power management | **MISSING** | only throttling/under-voltage reading |
| AI HAT+ / Hailo acceleration | **MISSING** | `verify_pi.sh:114-118` only runs `hailortcli identify` if present |
| SQLite SOS persistence, retries, restart recovery | IMPLEMENTED with defects (BUG-002/003) | `sos.py`, `test_sos.py` (36) |
| Local HTTP API with token | IMPLEMENTED | `api/server.py`, `test_api.py` (23) |
| Offline-first operation | IMPLEMENTED for detection and voice; SOS needs internet | `YOLO_OFFLINE`, `YOLO_AUTOINSTALL=false` (`model_manager.py:190-201`) |

## 4. Does the Core release contain what it needs?

| Need | In core release? | Source |
|---|---|---|
| YOLO11n NCNN 416 and 320 | yes | `build_release.py:63-66`, `BASIRA_RELEASE_MANIFEST.md` |
| Piper EN and AR voices | yes | `build_release.py:67-70` |
| ultralytics, torch+cpu, torchvision+cpu, ncnn, onnxruntime, piper-tts, pygame, opencv | yes | `deployment/requirements-pi-trixie-core.lock` (47 pins) |
| EasyOCR, face models, MiDaS, LiteRT | no, by design (core profile switches these features off) | `basira-core.env:8-12` |
| Emotion model | **not in any release** (does not exist) | — |

## 5. Counts

Counting the 20 FRs and 10 NFRs (30 requirements):

| Status | FR | NFR | Total |
|---|---|---|---|
| IMPLEMENTED (Windows/simulation only) | 4 (FR-01, 08, 10, 14) | 2 (NFR-03, 07) | 6 |
| IMPLEMENTED with confirmed defects | 1 (FR-12) | 0 | 1 |
| PARTIALLY IMPLEMENTED | 9 (FR-02, 04, 07, 11, 13, 15, 17, 18, 19) + FR-20 partly | 1 (NFR-08) | 11 |
| DISABLED in both editions | 2 (FR-03, 09) | 0 | 2 |
| BROKEN (model missing) | 1 (FR-06) | 0 | 1 |
| MISSING | 2 (FR-05, 16) | 4 (NFR-05, 06, 09, 10) | 6 |
| NOT TESTED only (no conclusion possible) | 0 | 3 (NFR-01, 02, 04) | 3 |
| **Tested on Raspberry Pi** | **0** | **0** | **0** |

FR-02 is counted as partial although it is also disabled in core. FR-20 is counted under partial (list/delete exists; registration is missing).

Requirements that exist **only in documentation**: FR-05, FR-16, NFR-05, NFR-06, NFR-09, NFR-10, plus SMS/push in FR-17 and WebSocket in FR-15. These must be either implemented or formally re-scoped in the final report.
