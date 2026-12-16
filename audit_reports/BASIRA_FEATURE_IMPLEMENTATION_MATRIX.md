# BASIRA: Feature Implementation Matrix

Date: 2026-12-16. HEAD `4a58404`; feature code identical to installed release `74fb463`.
Evidence and file references: `BASIRA_COMPLETE_FEATURE_AUDIT.md`. Gap IDs: `BASIRA_FEATURE_GAPS.md`.

## 1. Main matrix

| # | Feature | Implementation status | Model | Configuration (default → deployed `basira-full`) | Release 74fb463 | Desktop tests | Pi tests | Android tests | Missing work | Priority | Readiness |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Clothing colour | **PROTOTYPE, DISABLED** | None (HSV rules on YOLO person box) | `BASIRA_CLOTHING_COLOR_ENABLED` false → false | Included | 58 pass (synthetic images, detector logic with fakes) | None | n/a (no UI) | Colour constancy, validation on Pi frames | P1 (validation), P2 (algorithm) | Can be switched on; **not validated** |
| 2 | Cloud OCR: English printed | **COMPLETE (code), not validated** | OpenAI `gpt-6-luna` (configurable) via backend | `BASIRA_OCR_PROVIDER` `pi_easyocr` → `pi_easyocr` (needs `mobile_cloud` in `.env`) | Pi side included; backend runs on the PC; app from source | Pi 36 + 67 + 2 contract, backend 63, mobile `ocr` 23: all with a **fake model** | None (burst never captured on the Pi) | None (iPhone path planned; Android TLS risk) | One real end-to-end run with an approved corpus | P1 | Ready for a **controlled real test** |
| 3 | Cloud OCR: Arabic printed | **COMPLETE for Arabic-only lines; mixed lines PARTIAL** | same | same | same | same (fake) | None | None | Mixed-script voice routing (GAP-OCR-01); real test | P1/P2 | Controlled real test after GAP-OCR-01 for mixed text |
| 4a | Cloud OCR: English handwriting | **PROTOTYPE** (general prompt only) | same | same | same | No handwriting test exists | None | None | Corpus measurement | P1 | Unknown |
| 4b | Cloud OCR: Arabic handwriting | **PROTOTYPE** | same | same | same | None | None | None | Corpus measurement; may be infeasible at required accuracy | P1 | Unknown, highest risk |
| 5 | Face recognition | **PARTIAL** (CLI enrolment, direction-keyed identity) | YuNet 2023mar + SFace 2021dec (ONNX, OpenCV) | `BASIRA_FACE_RECOGNITION` false → **true** | Included, **switched on** | 14 face tests pass (real weights, one public photo); API list/delete | Presence of model files only | List/delete UI exists, never run on a device | Track-ID association, mobile enrolment with consent, margin/quality gate, FAR/FRR study | P1 | **On in deployment without validation**; not ready |
| 6 | Egyptian currency | **MISSING** (disabled heuristic "banknote-like region" only) | None exists | `BASIRA_CURRENCY_DETECTION` false → false | Heuristic code only | 3 heuristic unit tests (synthetic patch) | None | None | Dataset, trained classifier, on-demand integration | P1 | Not implementable by configuration |
| 7 | Depth / obstacles | **PROTOTYPE, DISABLED** | MiDaS v2.1 Small TFLite (LiteRT) | `BASIRA_DEPTH_ESTIMATION` false → false | Model + runtime included | 31 (grid logic synthetic; MiDaS real weights ONNX on PC; TFLite test **skipped**: App Control) | Presence of model + LiteRT import only | n/a | Fix staleness/alignment (P0), walking validation, CPU budget | P0 / P1 | **Must not be enabled** before GAP-DEPTH-01 |
| 8 | Accurate distance | **DISABLED** (on-device check failed; direction-only active) | KITTI pinhole JSON (person, car); calibration file (absent/failed) | `BASIRA_DISTANCE_MODE` auto → auto (Pi `.env` set auto on 2026-12-05) | Included | 40 + gating tests pass (arithmetic, gating, optics) | One user-run check: **126.7 % error, rejected** | n/a | Hardware ranging or face-size for people; calibration-tool fixes | P0 (keep off) / P1 | Not achievable with current hardware at 0.5-3 m |
| 9 | SOS | **PARTIAL** | n/a | `BASIRA_SOS_DRY_RUN` true → true | Included | 50 SOS + API tests pass (fake transport) | DB opens; dry-run mode check | Long-press UI exists; device run unknown | Location, contacts, longer retries, phone fallback, real delivery test | P1 | Safe in dry run; **not an emergency service yet** |

## 2. Separate validation statuses

Legend: ✅ done with evidence · ⚠️ partial · ❌ not done · n/a

| # | Feature | Source verification | Model availability | Desktop testing | Pi testing | Android testing | Accuracy validation | Performance validation | Safety validation | Release readiness |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Clothing colour | ✅ traced end to end | n/a (no model) | ⚠️ synthetic only | ❌ | n/a | ❌ | ⚠️ PC 0.8 ms/person | ⚠️ danger-first logic tested; not on device | ❌ |
| 2 | OCR EN printed | ✅ | ⚠️ remote model, docs only | ⚠️ fake model | ❌ | ❌ | ❌ | ❌ | ⚠️ priority tested; burst blind time unmeasured | ❌ |
| 3 | OCR AR printed | ✅ | ⚠️ | ⚠️ fake model | ❌ | ❌ | ❌ | ❌ | ⚠️ | ❌ |
| 4a | OCR EN handwriting | ✅ (no specific code) | ⚠️ | ❌ | ❌ | ❌ | ❌ | ❌ | ⚠️ | ❌ |
| 4b | OCR AR handwriting | ✅ (no specific code) | ⚠️ | ❌ | ❌ | ❌ | ❌ | ❌ | ⚠️ | ❌ |
| 5 | Face recognition | ✅ | ✅ local + release | ⚠️ real weights, one photo | ❌ (presence only) | ❌ | ❌ no FAR/FRR | ⚠️ PC 37 ms/crop | ❌ identity swap risk | ❌ (but enabled) |
| 6 | Currency | ✅ | ❌ none exists | ⚠️ heuristic only | ❌ | ❌ | ❌ | ❌ | ❌ false positives expected | ❌ |
| 7 | Depth | ✅ | ✅ TFLite in release | ⚠️ PC, general photos (61 % firing) | ❌ (presence only) | n/a | ❌ | ⚠️ PC 68 ms | ❌ stale-map defect | ❌ |
| 8 | Distance (metric) | ✅ | ⚠️ KITTI JSON only | ✅ gating and arithmetic | ⚠️ one failed check | n/a | ❌ failed 126.7 % | n/a | ✅ metres correctly refused | ❌ (by design) |
| 9 | SOS | ✅ | n/a | ✅ state machine, fake transport | ⚠️ DB + dry-run mode only | ❌ | n/a | n/a | ⚠️ dry run verified; real delivery never | ❌ for real use |

## 3. Test results (this audit, Windows dev PC, 2026-12-16)

| Suite | Command | Result |
|---|---|---|
| Python, full | `..\graduationProject\.venv\Scripts\python -m pytest -q -rsfE -p no:cacheprovider` (worktree root) | **1105 passed, 4 failed, 5 skipped** in 6 min 28 s |
| Cloud OCR backend | `cloud\ocr_backend\.venv\Scripts\python -m pytest -q -p no:cacheprovider` | **63 passed** |
| Mobile | `npm test` in `mobile/` (existing `node_modules`, no install) | **114 passed**, 0 failed |

**Failures (4), all one cause, none in the nine features:**
`test_inference_integration.py::test_exported_model_matches_pytorch[yolo11n_224|320|416_ncnn_model]`
and `test_model_manager.py::test_thread_settings_survive_ultralytics_reset`:
`ImportError: DLL load failed while importing ncnn: An Application Control policy has blocked this file.`
Windows App Control blocks the NCNN DLL on this PC. NCNN runs on the Pi (the deployed detector),
where these tests belong. This is environmental, not a code defect.

**Skipped (5):**

| Test | Reason |
|---|---|
| `test_app_modes.py:187` | Unix sockets (POSIX only) |
| `test_camera_adapters.py:290` | Needs Raspberry Pi hardware (`-m hardware`) |
| `test_distance_and_depth.py:182` (ONNX vs TFLite MiDaS) | LiteRT DLL blocked by App Control on this PC |
| `test_settings_store.py:63` | POSIX file permissions |
| `test_voice_assistant.py:304` | Needs a Vosk model and a recorded WAV |

Pi verification reported by the user (25 passed, 0 failed, 2 skipped): the two skips are most likely
"sentence heard by a person" (non-interactive run) and "no Hailo accelerator" (`verify_pi.sh:119, 176`).
**Not confirmed:** the Pi output was not available to this audit.

## 4. Test quality per feature

| Feature | Tests rely on | Real component exercised | Missing |
|---|---|---|---|
| Clothing | Synthetic painted images; fake detector inputs | Real `clothing_color` code and detector gating | Any real camera frame; any lighting variation from a real sensor |
| Cloud OCR | `FakeOpenAI`, local fake HTTP server, Node stand-in service, picamera2 fake | Real Pi API, real JS worker, real backend app, real OpenAI SDK against a fake server | A real model answer; real camera burst; real phone networking/TLS |
| Face | One public photo (`zidane.jpg`), single embedding, same-image probe | Real YuNet/SFace weights | Multiple people, real enrolment, FAR/FRR, lighting/angle/distance, glasses |
| Currency | One synthetic note-shaped patch | Heuristic only | Any banknote image; any negative set |
| Depth | Synthetic grids; one public photo for MiDaS | Real MiDaS ONNX on PC | Walking footage; Pi TFLite run; timing on Pi |
| Distance | Synthetic samples; fake picamera2 optics | Real gating code | Any real measured distance that passed |
| SOS | Fake transports and clocks | Real SQLite store, real state machine | A real Telegram send; real phone; power-loss test on the Pi |

Hard-coded outputs: none found that would make a test pass regardless of the code; the fakes return
controlled answers and the assertions check the handling.

## 5. Performance (measured vs estimated)

| Item | Value | Kind |
|---|---|---|
| Clothing, one person | 0.79 ms median, 1.22 ms p95 | **Measured, PC** (x86, 16 threads) |
| Face YuNet + SFace, 640 × 360 crop | 36.8 ms median, 43.8 ms p95, OpenCV sequential | **Measured, PC** |
| MiDaS TFLite 256, 2 threads | 68 ms median | **Measured, PC** (earlier benchmark) |
| Detector with preview on | 6.95-7.43 FPS | **Measured, PC** (earlier) |
| Any of the above on the Pi 5 | — | **Not measured.** Expect Pi Cortex-A76 to be several times slower per call (**estimate**) |
