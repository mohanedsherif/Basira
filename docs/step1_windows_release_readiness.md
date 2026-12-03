# BASIRA Step 1: Windows release readiness

Date: 2026-12-03. Machine: Windows 11 development PC, Python 3.13.7 (`.venv`), Node 22.19.0.
Nothing was connected to, copied to or changed on the Raspberry Pi during this step.

## 1. Source

| | |
|---|---|
| Branch | `basira-phase1-safety-fixes` |
| Release commit | `644541ed4426c68fe0459592781ab8ebb92cb21a` (`644541e`): *Complete BASIRA detection and English voice assistant upgrade* |
| Previous commit | `c44a260` API: add restricted opt-in CORS for Expo Web |

This report was committed afterwards as a separate docs-only commit. `docs/` is not part of the release, so the
shipped files are the same at both commits.

## 2. Changes in the commit

The commit has 79 files: 22 modified and 57 added. Most of this was uncommitted work from the detection upgrade, the voice assistant, mobile authentication and Expo Web. It has been kept and committed as it was, apart from the fixes in §3.

- **Backend:** `config.py`, `app.py`, `api/server.py` (`/diagnostics`, `/voice`, `/voice/start`, `/voice/cancel`), `control/controller.py`, `perception/detector.py`, the new `perception/tracking.py` and `perception/hazard_specialist.py`, `inference/model_manager.py` (NMS settings), `camera/sources.py` (LIVE/RECORDED/SIMULATED badge), `speech/phrases.py`, `speech/voice.py`, and the new package `voice_assistant/` (recorder, Vosk transcriber, intents, assistant, check).
- **Mobile:** `App.js`, `src/api.js`, the new `credentials.js`, `voice.js`, `diagnostics.js` and `DiagnosticsPanel.js`, their tests, and the Expo Web dependencies in `package.json` and the lock file.
- **Scripts:** `scripts/deploy/build_release.py` and `run_graduation_benchmark.sh`; `scripts/benchmarks/benchmark_pipeline.py`; evaluation scripts (`compare_pipelines`, `evaluate_sequences`, `field_dataset`, `legacy_pipeline`, `make_charts`, `evaluate_accuracy`); hazard model scripts (`fetch_rod`, `prepare_hazard_dataset`, `train_hazard`, `evaluate_hazard`).
- **Tests:** `test_detection_sequences.py`, `test_hazard_specialist.py` and `test_voice_assistant.py` are new; the API, detector, end-to-end, mobile-contract and Pi-migration tests were updated.
- **Docs and evidence:** `docs/detection_audit.md`, `docs/graduation_report.md`, `docs/graduation_demo_checklist.md` and the figures in `docs/report/figures/graduation/`. Four PC result folders in `benchmarks/results/`: `accuracy_11n_vs_11s_x86`, `accuracy_ncnn416_baseline_x86`, `hazard_x86` and `pipeline_comparison`.
- **Small model metadata:** `models/hazard/hazard_classes.json` (the held-out gate) and `hazard_yolo11n_416.train.json` (training provenance). The weights files are not included.

**Left untracked and unchanged.** These are ambiguous, or are not part of this upgrade:

| File | Why it was not committed |
|---|---|
| `server.py` (repository root) | An older stand-alone copy of `src/basira/api/server.py`. It looks like a leftover from a zip export |
| `basira-mobile-voice.zip` | A hand-made bundle of older `App.js`, `api.js` and `server.py` |
| `yolo26n.pt` (repository root) | Byte-identical to the tracked `models/yolo26n.pt` (5.5 MB). Probably downloaded automatically by Ultralytics |
| `audit_reports/` | Audit documents from 28 Nov. They predate this upgrade; commit them separately if wanted |

Weights files that are now in `.gitignore`, so they cannot be committed by accident: `models/yolo11s.pt` and `models/hazard/*.pt`.

## 3. Bugs and problems fixed in this step

1. **The release builder would refuse to archive while any untracked file existed anywhere in the checkout.** The cause was `git status --porcelain` over the whole repository. This would have blocked Step 1 unless the stray files above were deleted or committed. The builder now treats the release as "dirty" only when a shipped path is modified, staged or untracked, so the guarantee that a release maps to exactly one commit still holds. Two new tests in `tests/test_pi_migration.py` cover both cases: an untracked file in shipped code still refuses the build, and an unrelated file does not.
2. **A real device identifier.** The Bluetooth MAC of the developer's headset was in `.env.example`, a comment in `config.py` and `tests/test_voice_assistant.py`. It has been replaced with `AA:BB:CC:DD:EE:FF` before it reached git history.
3. **Documentation gap.** The `GET /diagnostics` route was missing from the route list in the API server's docstring. It has been added.
4. The builder already shipped `scripts/models` in the uncommitted work. This is needed because `run_graduation_benchmark.sh` calls `scripts/models/evaluate_hazard.py`. The change was checked and kept.

## 4. Test results (final)

**Python**, full suite: `.venv\Scripts\python -m pytest -q`

```
5 failed, 774 passed, 4 skipped, 4 warnings in 305.43s
```

After the fixes, the affected suites were run again: `test_pi_migration.py`, `test_voice_assistant.py`, `test_api.py` and `test_mobile_contract.py`. Result: **319 passed, 1 skipped**. That includes the 2 new builder tests, so the full-suite total is now 776 expected to pass. The full suite was not re-run after the fixes.

**Mobile:** `cd mobile && npm test` gave **58 passed, 0 failed**.

### The 5 failures: all caused by Windows Application Control, not by code

Each failure was checked on its own. All five have the same root cause: Windows Application Control (WDAC / Smart App Control) refuses to load a native Python extension DLL. The error is:
`ImportError: DLL load failed while importing … : An Application Control policy has blocked this file.`

| Test | Blocked DLL | What it proves |
|---|---|---|
| `test_inference_integration.py::test_exported_model_matches_pytorch[yolo11n_224_ncnn_model]` | `ncnn` | NCNN matches PyTorch |
| `…[yolo11n_320_ncnn_model]` | `ncnn` | same |
| `…[yolo11n_416_ncnn_model]` (production model) | `ncnn` | same |
| `test_model_manager.py::test_thread_settings_survive_ultralytics_reset` | `ncnn` | NCNN thread count survives Ultralytics |
| `test_distance_and_depth.py::test_onnx_and_tflite_give_the_same_map` | `ai_edge_litert` (`_pywrap_litert_interpreter_wrapper`) | The test's `importorskip` passes because the top-level package imports, then the native interpreter fails. `depth.py` correctly falls back to ONNX, so the assertion sees backend `opencv`, not `tflite`. Depth is a full-edition feature and is off in core |

The tests were not changed, skipped or weakened. **They must pass on the Raspberry Pi**, where no such policy exists. Run them there with `bash scripts/deploy/run_pi_validation.sh` or with pytest in `~/basira/app`.

### The 4 skips: correct for Windows

| Skip | Reason |
|---|---|
| `test_app_modes.py:187` | Needs Unix sockets |
| `test_camera_adapters.py:255` | Needs Raspberry Pi camera hardware |
| `test_settings_store.py:63` | Needs POSIX file permissions |
| `test_voice_assistant.py:304` | Real Vosk transcription. Set `BASIRA_TEST_VOSK_PYTHON`, `_MODEL` and `_WAV` on the Pi |

## 5. Feature review

| Feature | State in the release | Default on the Pi |
|---|---|---|
| YOLO11n detection (NCNN 416, fallback NCNN 320) | Shipped. `models/yolo11n.pt` unchanged (sha256 `0ebbc80d…44ee1`, the same base hash recorded by the hazard training run) | **On, deployment default** |
| YOLO11s candidate | Weights not shipped. Exported and measured by `run_graduation_benchmark.sh` on the Pi | Not used |
| Tracking and duplicate suppression | `perception/tracking.py`, `detector.py` | On |
| Approach warnings (time to contact from box growth) | `BASIRA_APPROACH_WARNINGS` | On. Thresholds are provisional until tested on recorded Pi footage |
| Danger-alert prioritisation | A different hazard is never held back; the 1 s gap applies only to the same kind of object | On |
| Hazard specialist (EXPERIMENTAL) | `HAZARD_MODEL_PATH` is empty unless `BASIRA_HAZARD_MODEL` is set. Only classes with status `experimental` in the gate report are spoken, always as "Possible …". It never triggers "Danger" or approach warnings | **Off** |
| English voice assistant (Vosk) | Runs Vosk as a separate process in its own venv: `-I`, no shell, `nice 10`, a timeout and cancel | **Off** (`BASIRA_VOICE_ASSISTANT_ENABLED=false`). `GET /voice` reports why it is unavailable. It never stops the service |
| One-tap Start Recording (mobile) | `voiceStart` / `voiceStatus` / `voiceCancel` match the API, checked by `mobile/tests/voice_contract.mjs` and `test_mobile_contract.py` | — |
| Mobile authentication | Bearer token, PIN pairing, stored credentials (SecureStore on native). The Expo Web CORS opt-in is empty by default | — |
| Diagnostics view | `GET /diagnostics` and `DiagnosticsPanel.js`. The source badge comes from the camera adapter actually in use, never from a setting | — |
| Camera | Picamera2 (CSI) is unchanged. `source_mode()` was added for the badge | — |
| Bluetooth audio, SOS, systemd, profiles | Unchanged by this upgrade. `deployment/basira.service` and `config/profiles` were not changed | SOS simulation as before |

The mobile app is not part of the Pi archive. It runs on the Android phone through Expo Go.

## 6. Model and report integrity

| File | Present | Check |
|---|---|---|
| `models/yolo11s.pt` | yes, 19,313,732 B | sha256 `85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5` |
| `models/hazard/hazard_yolo11n_416.pt` | yes, 5,448,730 B | sha256 `92c1b512348a5878efe1a0e24836c0d4a460b39ebfea8c2585f7fcd984adf348`, the same as `weights_sha256` in `hazard_yolo11n_416.train.json` |
| `models/hazard/hazard_classes.json` | yes, valid JSON | sha256 `3e9c50eed7e6521f3437c00daf7711da4b0c5d8e3f0818b3b48ecb830ec357d2`. 8 classes are `experimental`; `pole`, `manhole` and `guard rail` are `unreliable`. The file says "NOT measured on the glasses" |
| `docs/detection_audit.md`, `docs/graduation_report.md`, `docs/graduation_demo_checklist.md` | yes | see below |
| `benchmarks/results/` | yes | committed result folders listed in §2 |

The figures in the report were compared with the result files:

- Near-hazard recall 72.7 % for 11n and 79.3 % for 11s, and the condition rows (68.0 / 60.1 / 27.8 and 74.1 / 67.9 / 39.5), match `accuracy_11n_vs_11s_x86/accuracy_summary.md`.
- The precision and recall per specialist class (for example stairs P 0.843 / R 0.78) match `hazard_classes.json`.

Every Pi measurement in `graduation_report.md` §6 is marked **"PI pending"** or **"not measured"**. The report and the demo checklist both say that BASIRA is not validated for independent navigation and never reports a path as safe.

## 7. Release builder and deployment scripts

Command: `.venv\Scripts\python scripts\deploy\build_release.py --edition core --out dist\release --archive`
(succeeded, source `644541e`, not dirty).

| Check | Result |
|---|---|
| Backend code, deploy scripts and benchmark modules included | The release lists exactly the 135 git-tracked files under the shipped paths, with no extra and no missing files. Includes `voice_assistant/`, `hazard_specialist.py`, `tracking.py`, `benchmark_pipeline.py`, `scripts/models/evaluate_hazard.py` and `run_graduation_benchmark.sh` |
| Contents equal the commit | 112 files are byte-identical to `git show 644541e:<path>`. 23 differ only by CRLF line endings from the Windows checkout (`core.autocrlf=true`), and their content is identical after removing the CRs. All `.sh`, `.service`, `.lock`, `config/` and `.env.example` files are LF, and no CRLF Python file has a shebang, so nothing on the Pi is affected |
| Optional hazard models | Not in the archive. Copy them separately (§9). `install_release.sh` only replaces model files named in the release manifest, so separately copied files on the Pi are kept |
| Pi configuration and data kept | `install_release.sh` moves the old app, changed models, the edition marker and a copy of `.env` (mode 600) into `~/basira/backups/<stamp>/`. It never touches `~/basira/data` or `~/basira/venv` |
| Model checksums | `models/MANIFEST.sha256` (11 entries) and `MODEL_MANIFEST.json`. `install_release.sh --check` verifies both before it installs |
| Rollback | `release-tool.sh --rollback [stamp]`. `--start` runs `health_gate.sh` and rolls back automatically if the service is unhealthy |
| Secrets | The builder's secret scan passed. The archive has no `.env`, `*.pt`, `*.zip`, `*.sqlite3`, datasets or face data. A grep of the staged diff for tokens, keys, private keys and email addresses found nothing. Private-range IPs appear only as test fixtures and placeholders |
| No SSH needed | The build is local. Transfer is a single `scp` with password authentication |
| Deployment unit tests | `test_pi_migration.py` passes (part of the 319 above) |

## 8. Release archive

| | |
|---|---|
| Archive | `dist\basira-core-644541e.tar.gz` (135,712,881 bytes, 129 MB) |
| SHA-256 | `7bf779aa26fb71fff97ae0640c42d7283e857e34bf0ee0a48e4c94cf7f972cb3` |
| Checksum file | `dist\basira-core-644541e.tar.gz.sha256`. Verified with `sha256sum -c`: **OK** |
| Manifest | `dist\basira-core-644541e.manifest.json`. Commit `644541ed…`, branch `basira-phase1-safety-fixes`, pins for bookworm and trixie |
| Contents | 150 files: `app/` (136 manifest entries including `RELEASE`) and `models/` (YOLO11n NCNN 416 and 320, Piper English and Arabic voices, `MODEL_MANIFEST.json`). Extracted into a scratch folder; both `MANIFEST.sha256` files verify; the 10 `.sh` files have mode 755 |

Older archives in `dist\` were left as they were.

## 9. Files to transfer separately (Step 2, optional, for the graduation benchmark)

| File on the PC | Destination on the Pi | SHA-256 |
|---|---|---|
| `models\yolo11s.pt` | `~/basira/models/yolo11s.pt` | `85a76fe8…502d5` |
| `models\hazard\hazard_yolo11n_416.pt` | `~/basira/models/hazard/hazard_yolo11n_416.pt` | `92c1b512…adf348` |
| `models\hazard\hazard_classes.json` | `~/basira/models/hazard/hazard_classes.json` | `3e9c50ee…357d2` |

These are needed only for `run_graduation_benchmark.sh` and for trying the specialist. The core service runs without them.

## 10. Unresolved issues and work that needs the Pi

- **NCNN and LiteRT tests** (the 5 failures above) can only run on the Pi.
- **Vosk is not installed by any script.** The voice assistant expects `~/basira-stt/venv` with `vosk` and the model `~/basira-stt/vosk-model-small-en-us-0.15`. It has to be set up by hand on the Pi, then checked with `python -m basira.voice_assistant.check`. Until then, `GET /voice` reports the assistant as unavailable and the rest of the service is unaffected.
- **Every performance figure on the Pi is pending:** latency of 11n, 11s and the specialist, pipeline per frame, accuracy on the Pi, alert-to-audio time, a 30-minute CSI soak, and Bluetooth delay.
- **The NCNN exports of 11s and the specialist** are made on the Pi by `run_graduation_benchmark.sh`, which needs a working torch and torchvision pair in the Pi venv. A mismatch between the two has broken this path before.
- Approach thresholds, the per-class danger ratios and the specialist's real-world accuracy are all **provisional** until they are measured on head-mounted Pi footage.
- The full Python suite was not re-run after the fixes in §3. Only the affected suites were.
- Untracked files left for the owner to decide on: `server.py`, `basira-mobile-voice.zip`, `yolo26n.pt` at the repository root, and `audit_reports/`.

## Status

The only failing tests are blocked by a Windows OS policy, they are kept, and they are scheduled to run on the Pi. The release was built from a clean commit, and its checksum, manifests and contents have been verified against git. No Pi-side measurement has been claimed.

**READY FOR STEP 2**
