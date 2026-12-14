# Basira test report

Run on 5 November 2026, on Windows 11, Python 3.13.7, PyTorch 2.12.1+cu130.

**No test has run on a Raspberry Pi.** Camera, GPIO, Telegram, Ollama and the Pi itself were replaced
by fakes or skipped. A pass here means the logic is right against those fakes, not that the hardware works.

## Result

| | Before any change | Final |
|---|---|---|
| Python tests collected | 79 | 377 |
| Passed | 79 | 375 |
| Failed | 0 | 0 |
| Skipped | 0 | 2 |
| Mobile client tests (Node) | None | 8 passed |
| Duration | 62 s | 169 s |

Full output: `benchmarks/results/final_pytest_windows.txt`. Skipped tests are not counted as passed.

## Commands

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q -rs     # everything
.\.venv\Scripts\python.exe -m pytest tests -q -m "not slow"
cd mobile; npm test
npx expo export --platform android                    # proves the app bundles
```

On the Pi, `scripts/deploy/run_pi_validation.sh` runs the same suite, and the hardware tests run there.

## Skipped

| Test | Why | What it leaves unproven |
|---|---|---|
| `test_real_csi_camera_delivers_frames` | Needs a Raspberry Pi | Real CSI capture |
| `test_watchdog_is_only_fed_while_the_detector_lives` | Unix sockets, unavailable on Windows | The systemd watchdog signal |

## Coverage

| Area | File | Tests | Real or fake |
|---|---|---|---|
| API | `test_api.py` | 26 | Real sockets, real SOS in dry run, stub camera and detector |
| Modes, config, headless, buttons, scene client | `test_app_modes.py` | 32 | Real profiles; fake GPIO and Ollama |
| Benchmark metrics | `test_benchmark_metrics.py` | 11 | Real |
| Camera adapters | `test_camera_adapters.py` | 24 | Real video and images; fake Picamera2 with the real signatures |
| Config and monitor | `test_config_and_monitor.py` | 12 | Real |
| Deployment | `test_deployment.py` | 25 | Real scripts, fake `ssh` into a sandbox |
| Detection contract | `test_detection_contract.py` | 6 | Real |
| Detector decisions | `test_detector_logic.py` | 30 | Scripted model |
| Distance and depth | `test_distance_and_depth.py` | 31 | Real MiDaS weights, ONNX and TFLite |
| End to end | `test_e2e_simulation.py` | 8 | Real entry point, model and video; null audio |
| Faces and OCR | `test_face_and_ocr.py` | 22 | Real YuNet, SFace and EasyOCR |
| Inference | `test_inference_integration.py`, `test_model_manager.py`, `test_model_fallback.py` | 47 | Real models |
| Mobile contract | `test_mobile_contract.py` | 2 | Real client against a real server |
| Colour, currency, imports | `test_small_utils.py` | 21 | Real |
| SOS and database | `test_sos.py` | 40 | Real SQLite; scripted transport |
| Streaming | `test_streaming.py` | 3 | Fake MJPEG server |
| Voice | `test_voice_pipeline.py` | 37 | Real Piper and SAPI; scripted player |

Memory: `test_memory_stays_flat_over_many_frames` allows under 30 MB growth over 300 frames. That is
under a minute of running, not a soak test.

Safety guards in the suite:

- Every test runs in the simulation profile, which cannot build a real Telegram transport.
- A tripwire fails any test that tries to reach `api.telegram.org`.
- A test fails if an IP address or user path appears in `src/`.
- The release is scanned for secrets, with no exclusions.

## Checks outside the test suite

| Check | Result |
|---|---|
| Real audio through the sound card, Arabic and English | Played; `audio_output_ok` true. Status was read from the app, not confirmed by ear |
| Mobile app bundles with Metro for Android | Passed. Never opened on a phone |
| CUDA on the RTX 5060 | Passed, including NMS. Accuracy identical to CPU |
| aarch64 dependency resolution, Bookworm and Trixie | Passed with uv: every package has a prebuilt wheel. Nothing was installed on ARM |
| Full release build | Passed: both manifests verified, no private or Windows files |

## Defects fixed

The original seven are E1 to E7 in `docs/audit.md`. Writing and running these tests also found:

| Defect | Found by |
|---|---|
| Duplicate warning straight after a danger alert | `test_danger_zone_warns_once...` |
| MiDaS ONNX path normalised twice | Questioning a 0.88 agreement between two runtimes |
| Pi install impossible on Bookworm; untested OpenCV 5 | Resolving for aarch64 |
| Pressing SOS after a failed alert joined the dead alert and sent nothing | Reviewing my own code |
| Repeat SOS press got no spoken answer | Reviewing my own code |
| A hung detector still fed the watchdog | Reviewing my own code |
| A system service could not reach the audio session | Reviewing my own code, not yet tested on a Pi |
| Deploy could not remove files deleted locally, and resent everything | `test_files_removed_locally...` and review |
| My own test file tripped the secret scan, hidden by an exclusion | Building the real release |
| OCR could not work on the Pi: not installed, models needed internet | Reviewing OCR results |
| I switched preprocessing to letterbox on assumption; reverted | Measuring it |

## One existing test changed

`test_stale_frames_never_trigger_alerts` asserted that a 5-second-old frame produced no speech at all.
It now allows the new "camera lost" warning, because a frame that old means the camera has stalled.
It still asserts that no object is announced.

## Remaining limits

- Nothing has run on a Raspberry Pi. `setup_pi.sh`, `verify_pi.sh`, `run_pi_validation.sh` and
  `basira.service` have only been syntax-checked or inspected, not run.
- `deploy_pi.sh` ran against a sandbox: no real SSH, sudo, systemd or rsync. Its rsync branch has not run.
- No real Telegram message has been sent, and Ollama has never been called.
- No webcam was attached, so live webcam capture is untested.
- espeak-ng was not installed, so that fallback has not run.
- The mobile UI has no render tests and has never run on a device or with a screen reader.
- The "recorded video" is a shaky clip built from one photo. No real walking footage exists.
- The longest continuous run was 2 minutes. A 30-minute soak on the Pi is still required.
- Acceptance test (CSI camera to audio on the Pi): **not run.**
