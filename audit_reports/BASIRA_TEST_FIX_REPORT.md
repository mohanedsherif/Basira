# BASIRA — Test-fix report: suite runs without git; offline OCR; camera rotation in code

Date: 2026-12-11 · Commit: `75e6230` (parent `8ecc6a9`) · Branch: `basira-phase1-safety-fixes`
Release archive: `dist/basira-core-75e6230.tar.gz`, SHA-256 `18b5eafa931046cbcb4b9d0fa8ec0ec3043058afb5ecac25b7aa8fab74ea384c`

All results below come from Windows (development PC). **Nothing here was run on the Raspberry Pi.**

## A. Root causes

| # | Failure | Root cause | Introduced by |
|---|---|---|---|
| 1 | `test_sequence_replay_end_to_end` (Pi, `fatal: not a git repository`) | `scripts/evaluation/legacy_pipeline.py` read the pre-upgrade detector with `git show c44a260:…`. Release archives contain no `.git` by design (`build_release.py` ships an allow-list). | pre-existing |
| 2 | `test_legacy_pipeline_is_the_pre_upgrade_detector` (same cause) | Never reached on the Pi: `--maxfail=1` stopped the run at #1. Reproduced on Windows in a git-less copy. | pre-existing |
| 3 | `test_onnx_and_tflite_give_the_same_map` (Windows) | The test guarded on `import ai_edge_litert` (package) but the code loads `ai_edge_litert.interpreter`, whose DLL Windows App Control blocks. Reproduced on a clean worktree of `8ecc6a9`. | pre-existing |
| 4 | Release suite hung at `test_easyocr_reads_english_for_real` | Core ships no EasyOCR weights. `OcrReader._load()` created an empty folder and `easyocr.Reader` (default `download_enabled=True`) started an **internet download** (stalled at 10 MB `temp.zip`). Offline-first violation in product code, not only in the test. | pre-existing |
| 5 | Deploying any new release would drop the Pi's 180° camera fix | The fix (`Transform(hflip=1, vflip=1)`) exists only as a local edit on the Pi's `112ff6b`; the codebase had no rotation at all. `install_release.sh --install` moves the whole `~/basira/app` into a backup and installs the new one. | n/a (deployment gap) |

Commit `c44a260` is available in this repository's history (`c44a260228b8…`, 2026-11-28). Its
`src/basira/perception/detector.py` is git blob `0864614e393e1dd50b7a31c791622272ed8f0783` (31,132 bytes).

## B. Files changed (commit `75e6230`, 16 files)

| File | Why |
|---|---|
| `scripts/evaluation/legacy_pipeline.py` | Source from git, else a shipped fixture; both verified against the pinned blob id. Clear `LegacyDetectorUnavailable` / `LegacyDetectorCorrupt` errors instead of `CalledProcessError`; no half-built module left in `sys.modules`. |
| `scripts/evaluation/legacy/detector_c44a260.py.txt` (new) | Byte-exact `git cat-file blob 0864614e…`; `git hash-object` reproduces the id. |
| `.gitattributes` | `scripts/evaluation/legacy/*.py.txt -text`: `core.autocrlf=true` on this PC would otherwise alter the bytes. |
| `scripts/evaluation/evaluate_sequences.py`, `compare_pipelines.py` | Docstrings/help: "git or verified copy". |
| `tests/test_detection_sequences.py` | Replay split into `[new]` (always runs) and `[legacy]` (skips only on `LegacyDetectorUnavailable`); assertions unchanged, factored into `check_replay`. |
| `tests/test_legacy_pipeline.py` (new, 17 tests) | The nine required cases (see D). |
| `tests/test_distance_and_depth.py` | Guard `importorskip("ai_edge_litert.interpreter", exc_type=ImportError)`; assertions unchanged. |
| `src/basira/perception/ocr_reader.py` | Requires `craft_mlt_25k.pth` + `arabic.pth` in `MODELS_DIR/easyocr`; `download_enabled=False`; clear `RuntimeError` (the controller already says "Reading failed"). |
| `tests/test_face_and_ocr.py` | Real-EasyOCR fixture skips when weights are absent; 4 new offline tests (fake `easyocr`, no network). |
| `src/basira/config.py`, `src/basira/camera/sources.py`, `.env.example` | `BASIRA_CAMERA_ROTATION` (0/180, **default 180**) → `libcamera.Transform(hflip=1, vflip=1)` on the video AND still configuration. |
| `tests/fake_picamera2.py`, `tests/test_camera_adapters.py` | Fake `libcamera.Transform`; 3 tests (default 180 on video + OCR still, 0 = identity, other values rejected). |
| `tests/test_pi_migration.py` | Archive tests skip with a reason when no `git` executable exists. |

Unrelated user files were not touched or committed: `audit_reports/BASIRA_TEST_RESULTS.md` (modified by you), `AGENT/`, the other `audit_reports/*.md`, `basira-mobile-voice.zip`, `server.py`, `yolo26n.pt`.

## C. Legacy comparison behaviour

| Environment | Source used | Test outcome |
|---|---|---|
| Git checkout with `c44a260` | `git show` (blob id checked) | runs |
| Release without `.git` (Pi) | shipped fixture (blob id checked) | **runs** |
| Git present, revision missing | fixture | runs |
| No git executable | fixture | runs |
| No git history AND no fixture | none | explicit `SKIPPED` with the reason |
| Fixture/source bytes differ from the pin, or source fails to compile | none | **fails** (`LegacyDetectorCorrupt`), never skips |

## D. Test evidence (Windows, Python 3.13.7, pytest 9.1.1)

Command (as on the Pi): `pytest tests -m "not hardware and not slow" --disable-warnings` with `BASIRA_SOS_DRY_RUN=true`.

| Run | Passed | Failed | Skipped | Deselected |
|---|---|---|---|---|
| Dev checkout before any change (`8ecc6a9`) | 864 | 1 (#3) | 3 | 2 |
| Dev checkout, commit `75e6230` | **871** | **0** | 4 | 2 |
| Extracted archive `75e6230` (no `.git`), first attempt | 809 | 8 | 50 | 2 |
| Extracted archive `75e6230`, short path + `app/models` junction | **817** | **0** | 51 | 2 |

* The 8 failures of the first archive attempt were investigated, not assumed: 7 `install_release` tests hit Windows' 260-character path limit (path 270 chars, `LongPathsEnabled=0`); 1 model check reads `app/models`, which the Pi installer creates as a symlink to `~/basira/models`. Rerun from a shorter path with a junction mirroring that symlink: 0 failures. The app manifest was re-verified before the rerun.
* Previously failing test inside the archive: `test_sequence_replay_end_to_end[new]` PASSED, `[legacy]` PASSED (from the fixture, no git). Detection, legacy, alert-policy and detector-logic files inside the archive: 121 passed, 1 skipped (the git-history-only check).
* Archive skips (51) are expected for Core on Windows: no `yolo11n.pt`, face, OCR or MiDaS models in Core; LiteRT DLL blocked; no Node.js; POSIX-only tests; Vosk audio not configured.
* Archive integrity: `.tar.gz.sha256` OK; `app/MANIFEST.sha256` and `models/MANIFEST.sha256` OK; fixture listed (`e7e8a242…`); built from a clean commit (`source_revision=75e6230`, no `+dirty`).
* Every model file is byte-identical to the `112ff6b` release; only `MODEL_MANIFEST.json`'s `source_revision` field differs.

**Not covered:** the Pi itself (Picamera2, libcamera, NCNN, audio, systemd). `test_onnx_and_tflite_give_the_same_map` is skipped on this PC and its models are not in Core, so it currently runs nowhere.

## E. Regression risks

* Detector code is unchanged by this fix; the legacy detector is evaluation-only (scripts/), not shipped into the runtime.
* `OcrReader` now refuses to start without deployed weights; before, it downloaded them. A Full-edition device with weights behaves the same (verified: real EasyOCR read passes with `download_enabled=False`).
* Camera: the 180° Transform is now default code. A different, upright-mounted Picamera2 setup would need `BASIRA_CAMERA_ROTATION=0`. Not yet seen on hardware: confirm upright video **and** an upright OCR still on the Pi.

## F. Rollback

* Code: `git revert 75e6230` (one commit). Backups of every pre-change file: `.runtime/backup_test_fix_2026-12-11/` (gitignored).
* Pi: not modified. After a future install, `bash ~/basira/release-tool.sh --rollback` restores the previous app folder (the installer moves, never deletes; `.env` is copied, `data/` untouched).

## G. Remaining issues

* Pi run not repeated with this commit; Pi results are still the 250 passed / 1 failed (stopped) run on `112ff6b`.
* The Pi's local camera edit was described to me, not read: compare it before installing (`PHASE1_DEPLOYMENT.md`, step 1).
* Followed by Phase 1 commit `519e731` (distance and scene-summary behaviour); release candidate `basira-core-519e731` (see `PHASE1_*` reports).
