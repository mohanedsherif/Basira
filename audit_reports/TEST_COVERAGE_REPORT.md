# BASIRA — Test Coverage Report

Audit date: 2026-11-21 · Commit `c2db1a4` · Windows 11, Python 3.13.7, torch 2.12.1+cu130, Ultralytics 8.4.84, Node 22.19.0

## 1. Results

### 1.1 Python suite (`pytest tests`)

Run with nothing written to the project tree: `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`, and the runtime directory, Ultralytics config and pytest temp directory all redirected to the session scratchpad.

| | Count |
|---|---|
| Collected | 477 |
| **Passed** | **474** |
| **Skipped** | **2** |
| **Failed** | **1** (environment, ENV-01) |
| Errors | 0 |
| Duration | 309 s (first run) |

How the numbers were obtained:
1. The first run gave 471 passed, 4 failed, 2 skipped.
2. Three of those failures (`test_pi_migration.py::test_install_release_check_install_upgrade_and_rollback`, `…refuses_while_the_service_runs`, `…refuses_a_tampered_release`) were `FileNotFoundError` on a path exactly **260 characters** long. That is the Windows MAX_PATH limit, caused by the long scratchpad temp directory chosen for this audit (ENV-03).
3. With a short `--basetemp`, the same three tests **passed** (`3 passed, 94 deselected in 8.22 s`).

**Final: 474 passed, 2 skipped, 1 failed.**

**The one failure is an environment issue, not an application defect:**
- Test: `tests/test_distance_and_depth.py::test_onnx_and_tflite_give_the_same_map` (assertion at line 192, `'opencv' == 'tflite'`).
- Cause: **Windows Application Control (WDAC / Smart App Control) blocks the LiteRT DLL** (`ai_edge_litert\_pywrap_litert_interpreter_wrapper`: "An Application Control policy has blocked this file").
- BASIRA's depth loader handles this correctly: it reports "No TFLite runtime" and falls back to the ONNX model through OpenCV (`depth_estimator.py:97-114`).
- The test's guard `pytest.importorskip("ai_edge_litert")` imports only the package, not the blocked native module, so the test does not skip. Improvement: `importorskip("ai_edge_litert.interpreter")`.
- On the Pi (aarch64 Linux) this policy does not exist. The test should be run there.

Skipped:
- `tests/test_camera_adapters.py:255` needs Raspberry Pi hardware (`@pytest.mark.hardware`).
- `tests/test_app_modes.py:187` needs Unix sockets (systemd notify).

Warnings: 4 deprecation warnings from EasyOCR's use of `torch.ao.quantization` (removed in torch 2.10+ per the warning text). This is a **future compatibility risk** for EasyOCR on newer torch.

### 1.2 Mobile (`node --test mobile/tests/api.test.mjs`)

**8 / 8 passed**, 0 failed, 94 ms. These test `mobile/src/api.js` only (URL normalisation, request IDs, error mapping, SOS wording). **The React Native UI (`App.js`) has no tests and was not run in this audit.**

## 2. Tests per file

| File | Tests | Area |
|---|---|---|
| test_pi_migration.py | 57 (≈97 with parametrisation) | torch pairing, locks, release build, install/rollback sandbox, profiles |
| test_sos.py | 36 | SOS state machine, transport, persistence |
| test_voice_pipeline.py | 32 | queue, priority, cache, engines |
| test_detector_logic.py | 31 | alerts, confirmation, stale frames, health |
| test_app_modes.py | 29 | profiles, headless, GPIO, scene, entry point |
| test_distance_and_depth.py | 27 | calibration, MiDaS |
| test_api.py | 23 | auth, routes, SOS, faces |
| test_face_and_ocr.py | 22 | YuNet/SFace, EasyOCR (real models) |
| test_camera_adapters.py | 21 | Picamera2 (fake), video, images, synthetic |
| test_deployment.py | 18 | deploy scripts, service |
| test_model_manager.py | 15 | format detection, loading |
| test_e2e_simulation.py | 8 | camera → announcement, memory |
| test_model_fallback.py | 8 | fallback, failures |
| test_benchmark_metrics.py, test_config_and_monitor.py, test_small_utils.py | 7 each | metrics, config, utilities |
| test_detection_contract.py | 6 | detection data contract |
| test_inference_integration.py | 4 | real model inference |
| test_streaming.py | 3 | MJPEG parsing and reconnect |
| test_mobile_contract.py | 2 | API ↔ app contract |

## 3. Coverage by module

Line coverage **could not be measured**: `coverage` / `pytest-cov` are not installed, and installing packages was not allowed. The table below maps tests to modules by reading the code.

| Module | Tested? | Gaps |
|---|---|---|
| `perception/detector.py` | well (logic, stale, health, camera loss) | danger cooldown across objects (BUG-004), medium-class danger (BUG-013), face suppression (BUG-012), summary while stale (BUG-016) |
| `perception/alerts.py` | well | — |
| `speech/voice.py`, `tts.py` | well | mute vs danger (test **asserts the unsafe behaviour**), synthesis blocking danger (BUG-011), language switch caching (BUG-010), `main()` exit code (BUG-005) |
| `services/sos.py` | very well | cancel during sending (BUG-002), `request_id` after failure (BUG-003; `test_request_id_is_idempotent_after_the_cooldown` asserts the current behaviour) |
| `api/server.py` | well | negative Content-Length (BUG-022), lat/lon range |
| `camera/sources.py` | well **with a fake Picamera2** (`tests/fake_picamera2.py`) | real Picamera2 semantics (`capture_array(wait=…)` timeout, mode switch) only on hardware |
| `camera/streamer.py` | moderate | — |
| `inference/*` | well | — |
| `perception/face_recognizer.py`, `ocr_reader.py` | real models on Windows | reload race, deskew direction, offline download |
| `perception/color_detector.py`, `currency_detector.py`, `emotion_detector.py` | minimal | accuracy never measured; emotion model missing |
| `perception/depth_estimator.py` | well (Windows ONNX) | TFLite path blocked here (ENV-01) |
| `control/*` | moderate (GPIO mocked) | real gpiozero on the Pi |
| `utils/performance_monitor.py` | basic | — |
| `scripts/deploy/*.sh` | sandbox runs on Windows Git Bash | `verify_pi.sh` checks that cannot fail (BUG-005/008/025) are not tested; `run_pi_validation.sh` exit status not tested |
| `mobile/App.js` | **none** | entire UI, SOS flow, reconnection, SecureStore |
| `hardware/` firmware | **none** | — |

## 4. Misleading mocks and limits of the evidence

- **Picamera2 is a fake** (`tests/fake_picamera2.py`). The tests prove the adapter's logic, not that libcamera behaves the same way.
- **Audio uses `NullPlayer` / stubs.** "Missing audio device" tests prove the code does not crash. They do not prove a user is informed: no other channel exists.
- **GPIO is mocked.** No test drives a real pin.
- **SOS never touches Telegram** (correct). The live path is tested against mocked `requests`.
- **The install/rollback tests run in a Git Bash sandbox on Windows**, not on Debian. The emulated ARM64 run (`benchmarks/results/emulated_arm64_trixie/`) covered the install path up to `check_torch.py` only.
- Two tests encode unsafe behaviour as correct: `test_mute_silences_new_speech` (BUG-001) and `test_request_id_is_idempotent_after_the_cooldown` (BUG-003).

## 5. Hardware-dependent tests

| Test | Needs | Status |
|---|---|---|
| `test_camera_adapters.py::test_real_csi_camera_delivers_frames` | Pi + IMX708 | skipped (NOT TESTED) |
| Pi acceptance P-02…P-19 (`BASIRA_TEST_RESULTS.md` §5) | Pi, camera, speaker, phone, buttons | all NOT TESTED |

## 6. Missing tests, by priority

| # | Test to add | Covers |
|---|---|---|
| T1 | Muted engine still speaks `danger` and system-failure phrases | BUG-001 |
| T2 | Two different objects in the danger zone within 8 s both get a danger phrase | BUG-004 |
| T3 | Cancel during `SENDING` cannot end as `cancelled` when the provider accepts | BUG-002 |
| T4 | Same `request_id` after a `failed`/`unknown` event creates a new alert | BUG-003 |
| T5 | A danger `say()` while the engine synthesises a long text starts within N ms of synthesis end, or is not blocked | BUG-011 |
| T6 | Language switch to `ar` keeps danger phrases cached | BUG-010 |
| T7 | `python -m basira.speech.voice --say` exits non-zero when playback fails | BUG-005 |
| T8 | `run_pi_validation.sh` exits non-zero when pytest fails | BUG-007 |
| T9 | `setup_pi.sh` aborts when the apt simulation shows `Remv` or an upgrade | BUG-006 |
| T10 | Negative Content-Length gets 400 | BUG-022 |
| T11 | Hardware (Pi): CSI cable fault → spoken warning ≤ 4 s and recovery; model file corrupted at runtime → fallback; speaker unplugged → status `audio_output_ok=false` and the app shows it; SOS with Wi-Fi down → `retrying` then `failed` spoken | safety failure paths on real hardware |
| T12 | Mobile UI: SOS long press → status; offline banner; reconnect after a Pi restart (Jest + React Native Testing Library, or a manual script on a device) | mobile |
| T13 | Low-light frames (synthetic gamma 0.2) → detection recall | FR-05 baseline |
