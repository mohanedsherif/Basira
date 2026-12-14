# BASIRA Phase 1 — Test results

Date: 2026-12-11. Commits: `75e6230` (test fix, offline OCR, camera rotation in code) and `519e731`
(Phase 1: distance gate, scene-summary availability). Release candidate:
`dist/basira-core-519e731.tar.gz`, SHA-256 `d5ce8b8bc39b33379adc0fe5624ad256008171c2a93acd54f952714a2f6c1290`.

Three kinds of evidence, never mixed:

* **Windows dev checkout** — the repository on the development PC (Python 3.13.7, pytest 9.1.1).
* **Packaged release** — the archive extracted on the same PC, no `.git`, `app/models` as a
  junction to `models/` (the Pi installer makes it a symlink), run from a short path (Windows'
  260-character limit, `LongPathsEnabled=0`).
* **Raspberry Pi hardware** — **none run in Phase 1.** Pi access was not available; every hardware
  item is "not run".

Command everywhere: `python -m pytest tests -m "not hardware and not slow" --disable-warnings`
with `BASIRA_SOS_DRY_RUN=true`.

## 1. Full suites

| Environment | Code | Passed | Failed | Skipped | Deselected | Exit |
|---|---|---|---|---|---|---|
| Windows dev | `8ecc6a9` (before any change) | 864 | 1 | 3 | 2 | 1 |
| Windows dev | `75e6230` | 871 | 0 | 4 | 2 | 0 |
| Windows dev | `519e731` | **884** | **0** | 4 | 2 | 0 |
| Packaged release | `75e6230` (first try, long path, no `app/models`) | 809 | 8 | 50 | 2 | 1 |
| Packaged release | `75e6230` (short path + junction) | 817 | 0 | 51 | 2 | 0 |
| Packaged release | `519e731` (short path + junction) | **830** | **0** | 51 | 2 | 0 |
| Raspberry Pi | `112ff6b` (your run, `--maxfail=1`) | 250 | 1 | 3 | 2 | stopped |
| Raspberry Pi | `519e731` | not run | | | | |

* `884 − 871 = 13` and `830 − 817 = 13`: the Phase 1 tests (7 distance gate, 5 scene summary,
  1 from splitting a voice-cache test in two).
* Windows dev skips (4): unix sockets, POSIX permissions (Windows); Vosk audio sample not configured;
  LiteRT interpreter DLL blocked by Windows App Control.
* Packaged-release skips (51, counted from the log): model files Core does not ship (41:
  `yolo11n.pt` 22, face 12, MiDaS 5, EasyOCR 2); Node.js / mobile app absent (3); the 4 Windows
  skips above; installed-release checks of the Full edition and of a development checkout (2);
  git-history check without `.git` (1). None hides a failure: each has a stated reason.
* The 8 failures of the first packaged run were investigated: 7 `install_release` tests hit the
  270-character temp path (`FileNotFoundError` in `tarfile`); 1 model check read `app/models`, which
  only the Pi installer creates. Both conditions fixed in the setup (not in code); 0 failures after.

## 2. Previously failing test

`tests/test_detection_sequences.py::test_sequence_replay_end_to_end`, inside the packaged
`519e731` release with no `.git` (`git rev-parse` → `fatal: not a git repository`):

```
test_sequence_replay_end_to_end[new]    PASSED
test_sequence_replay_end_to_end[legacy] PASSED     # authentic c44a260 detector from the verified fixture
```

## 3. Tests added (all pass on Windows dev and in the packaged release)

| File | Tests | What they prove |
|---|---|---|
| `test_legacy_pipeline.py` | 17 | git / fixture / missing git / missing revision / corrupt and uncompilable source; corrupt never skips; a missed car still fails both pipelines |
| `test_face_and_ocr.py` | 4 | OCR never constructs EasyOCR (never downloads) without deployed weights; `download_enabled=False`; rejected weights are a clear error |
| `test_camera_adapters.py` | 3 | 180° Transform on video and OCR still by default; 0 = identity; other values rejected |
| `test_spec_distance.py` | 7 | default speaks no model metres; detector says "Someone is ahead of you" with known lens data; model is opt-in; failed/unreadable check blocks it; validated check still gives metres; mode validation |
| `test_detection_sequences.py` | 5 | camera lost / detection down → immediate "I can't see right now…"; no late summary after recovery; pending request without fresh frames times out; normal summary unchanged |

Guard check: the 5 scene-summary tests were run against the pre-Phase-1 `detector.py`:
5 failed, 1 passed (the control test that a normal summary still works). The tests detect the bug.

## 4. Stage 5 scenarios

| Scenario | Automated evidence (simulated frames, real decision code) | Hardware |
|---|---|---|
| Stationary person 60 s | A02 (far and close, 60 and 120 s) | not run (H1, H2) |
| Box jitter | A03, A04, boundary jitter 60 s | not run |
| Person moving closer | A07, A15, approach tests | not run (H3) |
| New person entering | A08, A14 | not run (H5) |
| Moving left/right | A05/A06, brief drift not news | not run (H4) |
| Temporary disappearance | A09, A11 | not run (H7) |
| Disappearance and return | A10 | not run (H7) |
| Head movement | A12 (one update per person) | not run (H6) |
| Two people, same class | A08, A14, two tracks | not run (H5) |
| Class flicker | A13, car/truck flicker | not run |
| Approaching vehicle | fast-approach car, approach soon enough | not run |
| Emergency during speech | voice: danger interrupts, critical interrupts reading | not run (H8) |
| Bluetooth failure | pygame player: no device reported, retried | not run (H9) |
| Camera disconnect | camera adapter reconnect; CAMERA_DOWN; scene summary "I can't see" | not run |
| Incorrect distance | distance gate tests: failed check ⇒ no metres | not run (Step 6) |

## 5. Performance

No change to camera, model, inference, threads or audio. Phase 1 adds two flag checks per
detector tick. **Not measured on the Pi.** Baseline until re-measured (Pi, `112ff6b`): 7.3 FPS,
45 ms median inference, 61 ms end-to-end, 604 MB. Procedure: `PHASE1_DEPLOYMENT.md`, H11.

## 6. Packaged release integrity (`519e731`)

* `.tar.gz.sha256` OK; `app/MANIFEST.sha256` OK; `models/MANIFEST.sha256` OK.
* `RELEASE`: `source_revision=519e731`, `source_commit=519e731629c04f0543ebc5ebb8f1b11786dc0805` (clean).
* App manifest lists the legacy fixture (`e7e8a242…`) and every changed module.
* Model files byte-identical to the `112ff6b` release (only `MODEL_MANIFEST.json`'s revision differs).
* `deployment/` lock files and `requirements*.txt` unchanged since `112ff6b`.

## 7. Not verified

Everything on the Pi: Picamera2 + the new rotation code, NCNN inference, Piper/aplay on the JBL
headset, Bluetooth loss and return, systemd, real latency/RAM/CPU, the distance check at 1–5 m,
and the wearer's experience of the alert policy. These are in `PHASE1_DEPLOYMENT.md` (H0–H11,
Step 6) and must be run under supervision before any claim.
