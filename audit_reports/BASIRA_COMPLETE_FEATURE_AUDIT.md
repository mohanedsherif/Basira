# BASIRA: Complete Feature Audit (nine requirements)

Date: 2026-12-16. Branch `basira-mobile-ocr`, HEAD `4a58404`. Audit only: no production source
code was changed, nothing was deployed, committed, merged or pushed. No paid API call, no real SOS,
no camera images uploaded.

## 0. Evidence base and limits

| Source | What it can prove | What it cannot prove |
|---|---|---|
| Source code at HEAD `4a58404` (read in full for every feature module) | What is implemented and connected | Behaviour on real frames |
| Release bundle `dist/release-74fb463` | What the Pi was given | What the Pi actually has in `~/basira/.env` |
| Python suite on the Windows dev PC (section 11) | Logic, gating, state machines, real-model plumbing on PC | Pi speed, Pi accuracy, real camera |
| Cloud backend suite, mobile suite | Request shape, auth, limits, error mapping | Real OpenAI accuracy, real phone networking |
| Earlier reports in `audit_reports/` and `docs/` | User-run Pi observations recorded there | Anything they did not record |
| User statement (this task) | Live capture, detection, pairing, audio, preview at 5/10 FPS, recording; Pi verify 25/0/2 | Any of the nine features below |

**Release vs. source.** `cmp` of every feature file between `dist/release-74fb463/app/src` and HEAD
(`distance.py`, `clothing_color.py`, `face_recognizer.py`, `currency_detector.py`,
`depth_estimator.py`, `detector.py`, `sos.py`, `controller.py`, `server.py`, `calibrate.py`,
`register_face.py`, `sources.py`, `voice.py`, `config.py`) shows them **identical**;
`git diff --stat 74fb463 HEAD -- src cloud mobile config` is empty. Commits after 74fb463 changed
tests and documentation only. Everything below therefore describes the installed release, **if**
the Pi's `~/basira/app` is that bundle unmodified (not verifiable from here: no Pi access).

**Deployed profile.** The bundle is `basira-full` (`config/profiles/basira-full.env`, identical in
the bundle). It sets: `OCR_PROVIDER=pi_easyocr`, **`FACE_RECOGNITION=true`**,
`DEPTH_ESTIMATION=false`, `CLOTHING_COLOR_ENABLED=false`, `CURRENCY_DETECTION=false`,
`COLOR_DETECTION=false`, `SOS_DRY_RUN=true`; `DISTANCE_MODE` is not set (default `auto`). The Pi's
`~/basira/.env` overrides these; its contents are unknown to this audit (it was last documented on
2026-12-05 as setting `BASIRA_DISTANCE_MODE=auto`).

**Hardware validation of the nine features: none.** Pi verification (`scripts/deploy/verify_pi.sh`)
checks for these features only that the face and MiDaS model files exist, that LiteRT imports,
that the SOS database opens and that SOS is in dry-run mode (`verify_pi.sh:132-155`). Those are
presence checks, not functional checks.

---

## 1. Clothing colour recognition

**Status: PROTOTYPE, DISABLED.** Implemented and wired end to end; never run on Pi frames.

### Pipeline (traced)

Camera frame → YOLO person box (`detector.py:1043-1107`) → tracker ID → `_update_clothing`
(`detector.py:892-937`, called **after** every COCO alert of the frame, `detector.py:1129-1130`) →
`describe_clothing` (`clothing_color.py:203-238`) → `ClothingColorTracker` 3-of-4 agreement
(`clothing_color.py:241-273`) → `_clothing_may_speak` gate (`detector.py:939-950`) →
`phrases.clothing_phrase` (`phrases.py:191`) → `voice.say(..., "low")` → also in scene summary
(`detector.py:977-990`).

### Algorithm (actual)

* **Not** segmentation, pose, clustering or LAB. Fixed rectangles inside the YOLO person box:
  upper body = 20-45 % of box height × central 50 % of width (whole body visible), or
  0.7-1.5 box-widths below the box top when the legs are cut off; lower body = 58-75 % of height ×
  central 40 %, only for a whole, standing (height ≥ 1.8 × width) box (`clothing_color.py:44-55, 175-200`).
* Region resampled to 32 × 32 by nearest neighbour (no averaging: stripes stay stripes), pixels
  inside any other detection's box removed; < 60 % visible → no claim (`:125-148`).
* Per-pixel **HSV rule classification** into 11 colours (`classify_pixels`, `:86-116`): achromatic if
  S < 45 or chroma < 25 → white (V ≥ 170) / black (V < 65) / gray; hue bands for red, orange, yellow,
  green, blue, purple, pink (magenta); orange/yellow darker than a threshold → brown; V < 50 → black.
* Winner must have ≥ 55 % share and ≥ 25 points lead (`CLOTHING_MIN_SHARE`, `CLOTHING_MIN_MARGIN`);
  otherwise "mixed or patterned" → **no claim** (silent, not announced as "mixed").
* Skin guard (YCrCb range) on the **lower** region only, against bare legs read as orange/brown/pink.
* Scene gate: median V of the frame ≥ 50, else "too dark"; > 30 % clipped white → "overexposed".

### Requirement checklist

| Requirement | Status | Evidence |
|---|---|---|
| Detects people first | Yes | Only `label == "person"` boxes (`detector.py:904`) |
| Upper vs lower clothing | Yes (geometric) | `clothing_regions` |
| Samples clothing, not skin/hair/background | **Partly**: geometric guess only | Central-width bands; skin guard only below; no segmentation |
| Multiple people independently | Yes, by tracker ID, at most 2 sampled per frame | `CLOTHING_MAX_PEOPLE = 2` (`config.py:303`) |
| 11 colours | Yes, exactly black, white, gray, red, blue, green, yellow, orange, brown, pink, purple | `test_exactly_the_eleven_required_colours` |
| Lighting conditions | **Weak**: darkness and over-exposure gates only; no white balance / colour constancy | `scene_brightness`, `OVEREXPOSED_V` |
| Mixed colours / uncertain | Silent (no claim), never announced as "mixed" or "patterned" | `_region_color` returns `None` |
| Stabilised across frames | Yes: 3 of the last 4 samples, ≥ 0.3 s apart | `ClothingColorTracker` |
| No repeat of unchanged clothing | Yes: once per track; same (upper, lower) pair not again for 60 s | `detector.py:925-930` |
| Arabic and English | Yes (masculine predicate form) | `CLOTHING_COLORS`, `clothing_phrase` |
| Danger first | Yes: runs after the frame's alerts; low priority; silent 3 s after any danger/approach warning | `detector.py:939-950`; `test_danger_in_the_same_frame_comes_first_and_silences_clothing` |
| Scene summary | Yes, up to two people | `_clothing_sentences` |
| Real-time cost | Claimed < 1 ms/person (NumPy on 32 × 32); see section 10 for the PC measurement; **Pi not measured** | — |

### Likely confusions (from the algorithm, not observed)

1. **Warm indoor light**: no white balance, so a white shirt under tungsten light can reach S ≥ 45
   and fall in the orange/yellow band (H 8-34) → "orange"/"yellow".
2. **Shadows and dark navy/dark green** fall below V 50-65 → "black".
3. **Beige, khaki, tan** fall in the orange/yellow-dark bands → "brown" or "orange".
4. **Background through the box**: a person turned sideways, or walking with arms out, leaves
   background inside the central band; furniture or a wall behind them is then sampled.
5. **Bags, scarves, held objects** not detected by YOLO are counted as clothing (blockers are only
   other YOLO detections).
6. **Torso skin** (sleeveless, open shirt) is not guarded (skin guard disabled on the upper region
   on purpose, `clothing_color.py:229-232`).
7. **Hair/beard** of a close person when the box top is the forehead (legs-cut-off geometry is
   derived from the box width; a tilted head or hood shifts it).
8. **Camera auto white balance** on the IMX708 changes with the scene; no per-frame correction.

### Accuracy test matrix (to run on Pi frames; none run yet)

Dimensions: 11 colours (one plain garment each, upper and lower) × 4 lighting conditions
(daylight outdoors, indoor LED cool, indoor tungsten warm, dim < 100 lux) × 3 distances
(1.5 m, 2.5 m, 4 m; whole body only at ≥ 4.2 m for a level camera) × occlusion (none, bag strap,
another person 30 % overlapping) × people count (1, 2, 3). Minimum: 11 × 4 × 3 = 132 single-person
cells, ≥ 5 samples each; plus 20 two-person and 10 three-person scenes; plus 30 negatives
(patterned shirts, mixed colours) which must produce **no** claim.

Metrics: per-colour precision (spoken colour correct / spoken), recall (spoken / plain-colour
samples), abstention rate, confusion matrix, wrong-person attribution rate (multi-person),
false claim rate on patterned garments. Proposed gate: precision ≥ 90 % per colour that is kept
enabled, wrong-person attribution 0 in the 30 multi-person scenes, false claim on patterned ≤ 10 %.

**Verdict.** Enabling needs only `BASIRA_CLOTHING_COLOR_ENABLED=true` (code and dependencies are in
74fb463, no model file). Being *accurate* needs algorithm work first: colour constancy (gray-world
or white-patch normalisation on the person box), lighting-dependent thresholds, and validation.
Recommendation: algorithm improvements + validation before enabling for users.

---

## 2-4. Cloud OCR (English printed, Arabic printed, handwriting)

**Status:** pipeline implemented end to end and integration-tested with OpenAI replaced by a
stand-in. **No real OpenAI request, no Pi burst capture, no real phone run has ever happened**
(`CLOUD_OCR_TEST_RESULTS.md:6-23`, `LIVE_PREVIEW_FINAL_AUDIT.md:6-10`). The packaged profile uses
`pi_easyocr`; `mobile_cloud` needs `BASIRA_OCR_PROVIDER=mobile_cloud` in the Pi's `.env`.

### Pipeline (traced)

1. Request (`controller.py:135-144`): app button, voice assistant or GPIO → `_read_on_phone`
   (`:212-263`). Refused at once with a spoken reason if no phone worker is "ready".
2. Capture (`sources.py:459-547`, `capture_burst`): one autofocus scan in video mode (bounded
   `OCR_AUTOFOCUS_TIMEOUT` 1.5 s) → **one** switch to a 2304 × 1296 still configuration
   (`queue=False`, `buffer_count=2`) → 3 captures 500 ms apart → **one** switch back. Fresh frames
   are guaranteed by `queue=False` and strictly increasing `SensorTimestamp` (`:530-532`). Burst
   bounded by `OCR_CAPTURE_TIMEOUT` 5 s; total span ≤ 2 s enforced by `config.py:613-615`. Live video
   (and therefore obstacle detection) is paused for the whole burst; the pause is measured
   (`still_interruptions_ms`). Video-mode restore failure → camera reopen.
3. Quality (`ocr_capture.py:94-115`): per-frame darkness / exposure / blur / contrast hints and
   duplicate detection; all frames unusable → job fails `images_unusable`.
4. Job (`ocr_jobs.py`): images attached to the job ID; the phone claims it with a claim token,
   downloads the JPEGs (≤ 3 MiB each), result accepted only from the claim holder, once; deadline
   45 s; 2 claims; rate 6/min.
5. Phone (`mobile/src/cloudOcr.js`): HTTPS only (`cloudOcr.js:31-32`; plain HTTP only for
   localhost/emulator), bearer token from secure store, multipart with all images + `job_id`.
6. Backend (`cloud/ocr_backend`): token (SHA-256 digests, constant-time compare), rate limit
   (6/min, 300/day), Content-Length, multipart limits, full JPEG decode, duplicate-job guard, then
   **one** Responses API call with all images (`vision.py:165-184`), strict JSON schema, `store=False`,
   no tools, `max_retries=0`, 25 s timeout. Output validated (`validate_output`, `vision.py:125-162`):
   wrong shape → 502, empty "completed" → `no_text`, `[?]` → uncertain, bidi/control characters
   stripped, 8000-char cap.
7. Back on the Pi (`controller.py:308-357`): each line spoken by `voice.read_aloud(text, language)`
   at "reading" priority (persistent, yields to alerts); `[?]` spoken as "unclear word"; uncertain
   result announced; failures mapped to spoken phrases.

### Verification checklist

| Item | Result | Evidence |
|---|---|---|
| Three distinct photographs | Code yes; **Pi not run** | `capture_burst`, `SensorTimestamp` check |
| Only intended mode switches | Code yes: 1 out, 1 back | `sources.py:500-541` |
| Autofocus and freshness verified | AF bounded scan, result recorded; freshness by timestamps | `_autofocus`, `:530-532` |
| Capture failures handled | Yes → job `camera_failed`, spoken | `controller.py:254-256` |
| Images belong to the right job | Yes (claim token, job ID) | `tests/test_mobile_ocr.py` |
| Backend sends all images in one request | Yes | `test_service.py` request-shape tests |
| Configured model supports image input + structured output | **Documented, not re-verified**: `gpt-6-luna` per OpenAI docs read 2026-12-14 (`CLOUD_OCR_TEST_RESULTS.md:64`); `run_local.py` checks the model ID with a free `GET /v1/models/<model>` before serving | — |
| English / Arabic / mixed printed | Prompt says so; **0 real readings** | — |
| English / Arabic handwriting | **No specific handling**; entirely model-dependent; **0 evidence** | — |
| Numbers and punctuation preserved | Prompt instruction only; validator does not alter text except whitespace/control chars | `clean_line` |
| Arabic reading order | Delegated to the model; bidi overrides stripped | `vision.py:92, 118` |
| No translation / invention | Prompt instruction only; not measurable without a corpus | — |
| Unreadable / uncertain | `[?]` + `uncertain` + spoken notice | `controller.py:300-305, 338-339` |
| Blank image → no text | Pi pre-check (unusable) + model status `no_text` | `assess_burst`, `validate_output` |
| Duplicate text across photos | **Prompt only** ("compare the photographs"); no code-level de-duplication | — |
| Text treated as data | Prompt says ignore instructions; schema-only output; no tools; text only spoken | `vision.py:57, 173-181` |
| Result returned to the original job | Yes (claim holder, job ID, once) | `ocr_jobs.py`, tests |
| Correct Piper voice per language | **Defect for mixed lines**: a line with both scripts is labelled `unknown` (`vision.py:148-149`) and `read_aloud` uses the English voice for anything not `ar` (`voice.py:196-198`) → the Arabic part is read by the English voice | GAP-OCR-01 |
| Long text without truncation | **Defect**: speech budget 800 chars (`OCR_MAX_SPOKEN_CHARS`), cut mid-word, **no spoken notice** (`controller.py:330-337`); the app does show the full text | GAP-OCR-02 |
| Speech never blocks danger | Yes: "reading" priority yields to alerts (voice pipeline tests) | `test_voice_pipeline.py` |
| Keys and tokens protected | OpenAI key only on the backend (hidden input in `run_local.py`); phone token hashed on the backend; Pi API token in secure store | `run_local.py`, `credentials.js` |
| Retention / logging | Backend: memory only, no image/text in logs; **OpenAI keeps abuse logs up to 30 days even with `store=False`** (documented) | `app.py` docstring, `CLOUD_OCR_TEST_RESULTS.md:56` |
| Timeout / cancel / retry / network failure | Job deadline 45 s, claim 40 s × 2, backend 25 s, OpenAI `max_retries=0`, cancel refuses late results; all fault codes mapped | tests, `test_provider_faults.py` |
| Rate limit / size limits | Backend 6/min, 300/day, 4 MiB/image, ≤ 3 images; Pi 6/min, 3 MiB | `settings.py`, `config.py:146-153` |
| Preview pauses | Yes, fail-closed | `LIVE_PREVIEW_FINAL_AUDIT.md` O1-O3 |
| Detection resumes after capture | Yes by design (video mode restored or camera reopened); **Pi pause length unmeasured** | `sources.py:536-541` |
| Danger priority over OCR speech | Yes (speech); but **during the burst no detection happens at all** (≈ AF ≤ 1.5 s + 2 switches + 1 s) | design |

Minor inconsistencies: the instruction text says "You will receive three photographs" even when the
burst was cut short (fewer images); the Pi accepts `OCR_CAPTURE_COUNT` up to 5 (`config.py:609`)
but the backend refuses more than 3 (`OCR_MAX_IMAGES=3`) → `wrong_image_count`; identical lines
queued while an earlier identical line is still waiting are dropped by the speech de-duplication
(`voice.py:208-215`).

### TLS between Expo Go and the Windows local backend

`run_local.py` serves HTTPS only on a private address with a local CA (`scripts/share_ca_once.py`);
the app accepts only `https://` for the cloud URL. No certificate-verification bypass exists in the
app or backend (searched for `rejectUnauthorized`, `NODE_TLS`, `verify=False`, `trustAll`).
`usesCleartextTraffic: true` (`mobile/app.json:36`) is for the plain-HTTP LAN API to the Pi, not
for the backend. **Risk (unverified):** Android apps do not trust user-installed CAs by default
and Expo Go is a prebuilt app, so the local-CA setup most likely works on iPhone (profile + full
trust) but not on Android Expo Go. That matches the iPhone-only plan for the cloud OCR demo. A
backend with a publicly trusted certificate removes the problem; do **not** disable verification.

### Mock vs real

All recognition results in tests come from `FakeOpenAI` / `CountingFakeOpenAI` / a local fake HTTP
server. `cloud/ocr_backend/benchmark.py` exists for a real run but needs `--yes`, a key and an
approved image set: **not run**.

### Readiness per text type

| Text type | Implementation | Real evidence | Readiness |
|---|---|---|---|
| English printed | COMPLETE (code, integration-tested with a fake model) | none | Not validated; ready for a controlled real test |
| Arabic printed | COMPLETE for Arabic-only lines | none | Not validated; ready for a controlled real test |
| Mixed Arabic/English | PARTIAL (GAP-OCR-01 voice routing) | none | Fix before validation of mixed text |
| English handwriting | PROTOTYPE (no handling beyond the general prompt) | none | Unknown; corpus decides |
| Arabic handwriting | PROTOTYPE | none | Unknown; highest risk |

Validation corpus, metrics and the run procedure: `BASIRA_PI_FEATURE_VALIDATION_PLAN.md` §2.

---

## 5. Face recognition

**Status: PARTIAL.** Recognition works on PC with real weights; enrolment is CLI-only; identity is
associated by direction, not by track; **switched ON in the deployed `basira-full` profile**
without any validation.

### Models (present locally and in the release)

| Model | File | Size | Runtime | Input / output |
|---|---|---|---|---|
| YuNet face detector (2023-03) | `models/face_detection_yunet_2023mar.onnx` | 0.23 MB | OpenCV `FaceDetectorYN` (OpenCV 4.11 on the Pi per lock file) | Any size (set per crop); rows: box, 5 landmarks, score |
| SFace recogniser (2021-12) | `models/face_recognition_sface_2021dec.onnx` | 38.7 MB | OpenCV `FaceRecognizerSF` (OpenCV DNN, CPU) | 112 × 112 aligned crop → 128-d embedding |

### Pipeline (traced)

Person box → `_submit_face` on the single-worker "face" pool, only when no face job is running
(`detector.py:705-707, 1178-1204`) → upper 65 % of the person box (`face_recognizer.py:170-178`) →
YuNet, largest face (`:82-97`) → `alignCrop` (5-point alignment) → SFace feature, L2-normalised →
cosine against each enrolled template; best score ≥ `FACE_MATCH_THRESHOLD` 0.363 (`:122-142`) →
result stored under the key `f"{label}_{direction}"` for 3 s (`detector.py:703, 1170-1176, 1194-1200`)
→ `person_phrase` with the name (`phrases.py:123`) → once per 30 s per name.

### Checklist

| Requirement | Status | Evidence |
|---|---|---|
| Face detection | Yes (YuNet, default OpenCV score threshold) | `cv2.FaceDetectorYN.create(..., (320, 320))` |
| Alignment | Yes (SFace `alignCrop`) | `:99-106` |
| Embedding | Yes, 128-d | `:108-120` |
| Enrolment | **CLI only** (`python -m basira.tools.register_face`), 10-20 frames averaged into one template | `register_face.py` |
| Storage | `.npz` per person in `RUNTIME_DIR/faces` (`~/basira/data/faces` on the Pi); not encrypted; default file permissions | `save_enrollment` |
| Matching + threshold | Best score ≥ 0.363 (OpenCV's published SFace cosine threshold) | `:137-141` |
| Unknown rejection | Yes by threshold; **no margin to the second-best match**, no face-quality gate (size, blur, pose) | — |
| Multiple people | One face job at a time; others are skipped while it runs | `_emotion_busy` |
| Tracking / identity association | **No**: keyed by label + direction third; two people in the same third can swap names within 3 s | `detector.py:1170-1176` (the comment admits it) |
| Arabic and English names | Yes (both stored) | `save_enrollment` |
| Mobile registration | **Missing** | `FEATURE_GAP_MATRIX.md` FR-20 |
| Mobile deletion | Yes (`DELETE /faces/<id>`), **no confirmation dialog** (BUG-029) | `App.js:617-623`, `server.py:494-506` |
| Deletion removes data | Yes: unlinks the `.npz` and reloads; release backups do not copy `~/basira/data` (`install_release.sh:12-14`) | — |
| Persistent storage / recovery | Yes; corrupt or wrong-size files skipped | tests |
| Offline | Yes, fully local | — |

Other defects still present: a recognised face suppresses the routine "Someone ahead" phrase for
30 s (BUG-012, `detector.py:750-756`; danger warnings are separate and still spoken); the database
reload rebuilds the list in place while recognition iterates it (BUG-023,
`face_recognizer.py:62-75`); `FACE_MIN_SIZE` checks the crop size, not the face size (`:88`);
`register_face` opens the camera itself, so it fails while the service holds the CSI camera
(stop the service first; its docstring does not say so).

**"Never name someone just because they are the nearest match":** satisfied in the narrow sense
(a threshold is required) but not in the strong sense: with two enrolled people who look alike,
the higher of two above-threshold scores is announced with no ambiguity check.

**Tests:** `test_face_and_ocr.py` uses the real weights but a single public photo (Ultralytics
`zidane.jpg`), one embedding per person, and probes the same image. That proves the plumbing, not
accuracy. No false-accept/false-reject measurement exists.

**Consent and biometric protection:** enrolment requires the person in front of the camera (CLI),
which implies presence but records no consent. Embeddings are biometric data stored unencrypted.
The API is bearer-token protected on a LAN, over plain HTTP.

**Pi:** CPU cost of YuNet + SFace on the Pi is **not measured**. In the running service OpenCV is
sequential: Ultralytics calls `cv2.setNumThreads(0)` on import (`ultralytics/utils/__init__.py:144`),
so the face worker uses one core. Measured on the dev PC (x86): 36 ms median per 640 × 360 crop,
single-threaded; the Pi 5 figure is expected to be several times higher (**estimate**, not measured).
Whether any face is enrolled on the Pi is unknown (`ls ~/basira/data/faces`).

---

## 6. Egyptian currency recognition

**Status: MISSING** (denomination recognition). What exists is a **disabled heuristic** that only
says a banknote-like region *might* be there, with a colour guess.

* `currency_detector.py:36-82`: a region counts as a note if its aspect ratio is 1.5-3.5, its area
  is 1-40 % of the frame, ≥ 15 % of its pixels fall in one of five guessed HSV ranges, and its Canny
  edge density is 8-55 %.
* `estimate_denomination` (`:85-106`) returns "Banknote, possibly red/green/blue/orange" from the
  mean hue. **No denomination is ever stated** (`test_currency_never_claims_a_value`).
* Scan (`detector.py:1141-1154, 1206-1223`): whole-frame Canny + external contours every 3 s on a
  background thread, spoken at "medium" priority, 5 s cooldown.

| Requirement | Status |
|---|---|
| Trained classifier / detector | None. No model file anywhere on the dev PC or in the release |
| Template matching / OCR of numerals | None |
| Denominations supported | **None** |
| Similar denominations, rotation, folds, wear, lighting | Not handled; notes held upright (portrait) fail the aspect test |
| Rejects unrelated rectangles | **No**: any coloured, textured rectangle (book cover, packaging, phone case, poster) passes |
| Rejects other currencies | No |
| Uncertain → say so | It always hedges ("possibly"), but on non-notes too |
| Arabic and English | Yes (colour wording only) |
| Danger priority | Spoken at "medium"; **does not check the frame-freshness gate** (`alerts_allowed`) |
| Counterfeit detection | None, and none is claimed |

The HSV ranges are not traceable to reference images of Egyptian notes; the paper vs polymer
(10 and 20 EGP polymer issues) difference is not represented.

**Verdict:** a dedicated, trained model is necessary. Proposal: `BASIRA_FEATURE_COMPLETION_ROADMAP.md` D1.

---

## 7. Depth estimation and obstacle detection

**Status: PROTOTYPE, DISABLED.** Model and runtime are installed on the Pi; the obstacle logic has
never run on walking footage; a PC benchmark shows a high firing rate on ordinary photos.

### Model and runtime

MiDaS v2.1 Small, 256 × 256 RGB input, ImageNet normalisation; output relative **inverse** depth
(bigger = closer), no units. Release ships `midas_v21_small_256.tflite` (66.3 MB, LiteRT
`ai-edge-litert` 2.3.0 in the Trixie lock, XNNPACK, `DEPTH_THREADS=2`); the ONNX (OpenCV DNN)
fallback file is **not** in the release (dev PC only). Each map is divided by its 95th percentile
(`depth_estimator.py:151-155`), so values are comparable only *within* a frame.

### Execution (traced)

`_process_frame` → `_submit_depth` at most every `DEPTH_INTERVAL` 1.0 s, one job at a time
(`_depth_busy`), on a 256 × 256 copy (`detector.py:519-539`) → map stored with the **completion**
time → `_current_depth` accepts a map up to **2.5 × interval = 2.5 s** old (`:541-546`) →
`_check_path_obstacle` (`:548-574`), only when the current YOLO frame is fresh → 3 × 3 grid over the
lower-middle of the image (x 20-80 %, y 40-95 %); a column is blocked if its top cell is ≥ 0.8 × as
close as its bottom ("floor at the feet") cell, or a cell is ≥ 25 % closer than its row median →
2 consecutive maps → 4 s cooldown → skipped if a YOLO box covers the cell centre → "Obstacle
ahead/left/right" at **high** priority.

### Findings

| Question | Answer |
|---|---|
| Does inference execute? | On PC yes (tests with real weights, `test_distance_and_depth.py:141-206`). On the Pi: model present (verify check), **never run** |
| Speed | PC (x86, 2 threads): TFLite median 68 ms, p95 70 ms; ONNX 151 ms (`benchmarks/results/depth_x86/depth_results.json`). The "Pi 5: ~0.2-0.3 s/run" comment in `config.py:335` is **not backed by a measurement in the repository** |
| Relative or metric | Relative, per-frame normalised. Metric fusion exists (`_fuse_with_depth`) but is off (`DEPTH_METRIC_FUSION=false`) and unvalidated |
| Stale maps rejected | Only beyond 2.5 s; YOLO frames are rejected beyond 1.0 s (`MAX_FRAME_AGE`). At 1.4 m/s walking, 2.5 s is 3.5 m of travel |
| Map aligned to the frame | **No**: a map from an older frame is checked against the current frame's YOLO boxes; the timestamp is completion, not capture |
| Bounded work | Yes (one job, interval) |
| Competes with YOLO | Yes: 2 LiteRT threads + 3 NCNN threads on 4 Cortex-A76 cores, plus preview encode and face. Not measured on the Pi. In the ONNX fallback (file not shipped in the release), `cv2.setNumThreads(2)` would apply process-wide (`depth_estimator.py:75-77`) |
| Obstacles in the corridor / unknown objects | Yes, heuristic (above) |
| Large stationary obstacles (walls) | "top as close as bottom" rule; assumes a **downward-tilted** camera so the bottom row is floor near the feet (`depth_estimator.py:25-33`); a level head-mounted camera often has no floor in the bottom row |
| Low obstacles, stairs, drop-offs | **Not implemented** (no floor-plane model, no discontinuity test) |
| Approaching objects | Not from depth (approach comes from YOLO box growth) |
| Transparent / reflective | Known monocular-depth failure; not handled |
| False alarms | PC benchmark: the path check fires on **61 %** of 200 general photos (`obstacle_rate_on_general_photos: 0.61`). Not walking scenes, but a strong warning sign. Decision unchanged under brightness change 90-91 %, noise 92 % |
| Danger warnings preserved | YOLO path is not blocked (asynchronous), but CPU contention may lower detector FPS (to be measured); depth obstacle speech is "high", not "danger" |
| Camera loss / inference failure | Exceptions printed, map not updated, later rejected as stale; no user notice that depth stopped |

**Verdict:** not ready to enable for users. Fix staleness and alignment first, then a supervised
walking validation; it may well show that monocular relative depth is not reliable enough for
spoken obstacle warnings on this mount.

---

## 8. Accurate distance estimation

**Status: DISABLED by design after a failed on-device check; direction-only fallback active.**
Metric metres are spoken only from a **validated** on-device calibration file
(`distance.py:393-430`); the KITTI model is an explicit opt-in (`DISTANCE_MODE=model`) and is refused
after a failed or unreadable check (`spoken_distance_model`, `:438-449`). Tests cover this gating
(`test_spec_distance.py:289-343`).

### What exists

| Kind | Implementation | Status |
|---|---|---|
| 1. Relative depth | MiDaS (section 7) | Off |
| 2. Box-size heuristics | Close range from the box's share of the frame (`DANGER_ZONE_RATIOS`), approach from box growth (time to contact) | **Active** (proxies, never spoken as metres) |
| 3. Class-specific monocular metres | Pinhole `H_class × focal_ratio / box_height_ratio` for person, car, bus, truck, bicycle, motorcycle with `REAL_HEIGHTS` (`distance.py:508-518`); KITTI-fitted effective heights for person (1.83 m) and car (1.70 m) (`models/distance/distance_model.json`) | Code present; not spoken without a validated check |
| 4. Calibrated metric | `tools/calibrate.py`: `--spec` (focal ratio from the IMX708 datasheet 4.74 mm / 1.4 µm and libcamera `ScalerCrop`) or `fit` (≥ 3 distances, leave-one-out); gate: mean error ≤ 15 % | Only on-device check (2026-12-05) **failed: 126.7 %** |
| 5. Extra hardware | None | Missing |

Optics handling is correct in code: focal ratio follows the sensor mode and crop (full 2304 × 1296
mode → `ScalerCrop` height 2592 rows → ratio 1.306, vertical FOV 41.9°; the 1536 × 864 crop would be
1.959); a calibration is invalidated if the running `ScalerCrop` differs (`distance.py:303-308`,
`detector.py:462-471`); the 180° transform is a flip and does not change the crop. Truncated boxes
(touching top/bottom within 1 %) get no metres.

### Why the 2026-12-05 check failed (analysis)

Recorded (`BASIRA_TEST_RESULTS.md:110-113`, `calibrate --spec --distances 3 4`, YOLO11s,
2304 × 1296): 3 m → box 0.428 of frame height; 4 m → 0.208.

1. **The two samples contradict the pinhole model whatever the focal length.** For the same
   standing person the box ratio must scale as 1/distance: 0.428 / 0.208 = 2.06, against 4/3 = 1.33
   expected. So at least one sample was not a whole-body box of that person at that distance
   (partial body, a different person or object, or wrong tape distance). The datasheet value was
   not the main problem: a 1.75 m person at 3 m should fill about 0.76 of the frame (1.75 × 1.306 / 3).
2. **Geometry makes whole-body samples at 3-4 m nearly impossible with a level head-mounted
   camera.** At about 1.6 m height and 41.9° vertical FOV the lower frame edge meets the floor at
   1.6 / tan(20.95°) ≈ **4.2 m**. Closer than that, a standing person's feet are outside the frame.
   The tool accepts any box ending more than 1 % above the bottom edge (`calibrate.py:50`), and a
   YOLO box for a body cut by the frame often ends a few pixels short of the edge. A cut-off body
   can therefore be accepted as "whole".
3. **Calibration and runtime see different boxes.** The tool calls `models.predict(frame)` on the
   full frame (Ultralytics letterbox) (`calibrate.py:45`); the runtime squashes the 4:3 frame to
   416 × 416 and rescales (`detector.py:1048, 1086`). The check used YOLO11s; the runtime uses
   YOLO11n 416 NCNN. Different preprocessing and model give different box tightness.
4. **No evidence was kept.** The tool saves neither frames nor boxes, so the failure cannot be
   diagnosed after the fact.
5. Camera pitch (looking down or up) changes the projected height and is not modelled; there is
   no IMU.

Root cause: **not established**. (1) shows the measurement itself was inconsistent; (2)-(4) are code
and procedure weaknesses that plausibly explain it.

### Is reliable metric distance achievable with the single IMX708?

* **0.5-3 m (the range that matters most for a walking user): not with height-based estimation for
  people.** At 0.5 m the frame covers about 0.38 m vertically; at 3 m about 2.3 m, but feet are out of
  view below 4.2 m. A person's height cannot be observed there.
* **Objects:** possible only for whole objects of low height variance; chairs (75-110 cm), tables,
  doors and dogs vary 20-40 %, which alone breaks a 15 % target.
* **People by face size:** YuNet landmarks give eye distance (adult interpupillary distance varies
  roughly ±6-10 %); usable only for a frontal face, about 0.5-4 m. Unimplemented; a possible
  software-only improvement for "person" alone.
* **Ground-contact angle:** needs the feet visible (≥ 4.2 m) plus a known camera height and pitch
  (no IMU).

Conclusion: **general, accurate spoken metres at 0.5-5 m are not realistically achievable with the
current single camera and models.** Keep direction-only and close-range/approach warnings, and
treat metres as a hardware feature (`BASIRA_FEATURE_COMPLETION_ROADMAP.md` E1).

Acceptance thresholds, the 0.5-5 m procedure and the reporting format:
`BASIRA_PI_FEATURE_VALIDATION_PLAN.md` §8.

---

## 9. SOS and emergency notifications

**Status: PARTIAL.** The core (durable record, honest states, retries, idempotency, cancel,
dry run) is well built and tested; location, contacts and alternative channels are missing; no real
send has ever been made.

### Trace

* **Triggers:** mobile "Hold to send SOS" (`App.js:514-520`, `onLongPress`, React Native default
  ≈ 500 ms, no countdown); GPIO hold button (`buttons.py:413-416`, 2 s hold; GPIO disabled by default,
  no pin configured); voice: **deliberately refused** with a spoken instruction to use the button
  (`intents.py:8-9, 43, 110`; `VOICE_SOS_REFUSED`).
* **Request:** `POST /sos` with `request_id` (≤ 64 chars), message ≤ 500 chars, optional
  latitude/longitude (`server.py:467-479`). **The app never sends a location** (`App.js:435`:
  `client.sos({ requestId, message })`; no `expo-location` in `package.json`). No GPS hardware.
* **Record:** `SosStore` in SQLite, WAL, `synchronous=FULL`, history table, schema version
  (`sos.py:132-254`). Alert written **before** any send.
* **States:** `pending → sending → accepted | retrying | failed | unknown`, plus `dry_run`,
  `cancelled` (`sos.py:7-18`). Mapping to the requested vocabulary: sent ≈ `accepted` (provider
  accepted), `delivery_unknown` ≈ `unknown` (a timeout after the request left). **No state means
  delivered or read**, correctly.
* **Idempotency/duplicates:** same `request_id` joins the same alert; repeat presses within 60 s
  join; a retry after an `unknown` outcome is not re-sent automatically; a resend after a possible
  delivery is labelled "POSSIBLE REPEAT".
* **Retries:** 5 attempts, backoff 5/10/20/40 s (≈ 75 s plus send timeouts), Telegram 429
  `retry_after` honoured; then `failed`/`unknown` and the user hears "could not be sent" at danger
  priority. **No retry after that window**: an alert raised during a longer outage is never sent.
* **Recovery:** an alert interrupted in `sending` becomes `retrying` with `maybe_sent` on start.
* **Transport:** Telegram Bot API to **one** chat ID from `.env` (`TELEGRAM_CHAT_ID`); real
  transport only with dry run off, credentials present and profile ≠ simulation (`build_transport`).
  The token never appears in logs (`sos.py:103-105`).
* **Spoken feedback:** "Emergency alerts are in test mode, nothing was sent" / "saved, still trying"
  / "sent to the server" / "could not be sent" (`phrases.py:66-70`), at high/danger priority.
* **Mobile UI:** status line, cancel while pending/retrying, history list with cancel, test-mode
  banner (`App.js:401-453, 522-570`).

### Missing / weak

| Item | State |
|---|---|
| Location | Missing (no phone location, no GPS) |
| Emergency contact management | Missing (single chat ID in `.env`, not editable from the app) |
| SMS / call / push fallback | Missing |
| Recipient acknowledgement | Not possible with the Bot API alone; correctly not claimed |
| Offline phone path | Missing: if the Pi has no internet, the phone (which may) does not send |
| Long outages | Alert gives up after ≈ 75 s |
| Accidental activation | Default long press, no countdown (BUG-029, still present for the long press) |
| Real delivery test | **Never done** (dry run everywhere; no record of a live send) |

---

## 10. Cross-feature integration and Pi 5 performance

### Concurrency and resources (from code)

| Concern | Finding |
|---|---|
| Concurrent camera access | One owner (`sources.py`, `_device_lock` for still captures). `register_face` and `calibrate` open the camera themselves → only with the service stopped |
| Buffer mutation | Face and currency take `frame.copy()`; depth takes a resized copy; clothing reads synchronously in the detector thread. Preview uses the processed frame (LIVE_PREVIEW audit) |
| Unbounded threads/queues | None found: single-worker pools with busy flags for face, currency, depth, on-demand; speech queue capped |
| Races | BUG-023 (face DB reload); `_run_exclusive` not atomic (BUG-024); busy flags are plain booleans set in one thread and cleared in another (benign with one detector thread) |
| Stale model results | Face identity 3 s by direction (swap risk); depth 2.5 s (alignment risk); currency ignores freshness |
| CPU oversubscription | NCNN 3 + LiteRT 2 + face worker (OpenCV sequential, 1 core) + Piper synthesis + preview encode on 4 cores. **Not measured on the Pi** |
| Thermal | `THERMAL_SOFT_LIMIT` 80 °C halves the inference rate above it; throttling not measured with extra features |
| Speech starvation / repeats | Priority queue with TTLs; clothing once per track; currency every ≥ 5 s while a note-like region is visible (repeat risk) |
| Danger suppression | None found by design; BUG-012 suppresses only the routine person phrase |
| Privacy/auth | Bearer token on every route except `/health`, `/pair`; plain HTTP on LAN (documented); face templates unencrypted |

### Measurements available

| Metric | Value | Where | Kind |
|---|---|---|---|
| Detector FPS (PC, CUDA, preview on) | 6.95-7.43 | `LIVE_PREVIEW_FINAL_AUDIT.md` | Measured, **PC** |
| MiDaS TFLite median / p95 (x86, 2 threads) | 68 / 70 ms | `depth_results.json` | Measured, **PC** |
| Clothing colour, one person (`describe_clothing`) | median 0.79 ms, p95 1.22 ms | this audit, 200 runs | Measured, **PC** |
| Face: YuNet + align + SFace on a 640 × 360 crop | median 36.8 ms, p95 43.8 ms (single-threaded) | this audit, 100 runs | Measured, **PC** |
| Everything on the Pi with any of these features on | — | — | **Not measured** |

PC micro-benchmark script: scratch file `bench_features.py` (not committed); dev PC x86, 16 logical
CPUs. These figures only rank relative cost; they are not Pi figures.

### Recommended scheduling on Pi 5 without an accelerator

| Class | Features | Rule |
|---|---|---|
| Continuous, highest priority | YOLO + danger/approach/close-range alerts | Never paused except by the OCR burst |
| Continuous, piggy-backed | Clothing colour (cheap, on existing person tracks) | ≤ 2 people per frame, after alerts |
| Periodic, budgeted | Face (only for new tracks or every ≥ 2 s per track, 1 OpenCV thread); depth (≤ 1 Hz, 1-2 threads, only in an explicit "walking assist" mode) | Paused automatically if detector FPS drops below a floor (e.g. 6 FPS) or temperature > 80 °C |
| On demand, mutually exclusive | OCR burst; currency recognition ("what note is this"); face enrolment (service-integrated) | One at a time (`_run_exclusive`), spoken start/stop; detection resumes immediately after |
| Event-driven | SOS | Independent thread; never waits for any perception work |

---

## 11. Test execution (this audit, Windows dev PC)

| Suite | Result |
|---|---|
| Python, full (`pytest -q -rsfE`) | **1105 passed, 4 failed, 5 skipped** (6 min 28 s) |
| Cloud OCR backend | **63 passed** |
| Mobile (`npm test`) | **114 passed** |

All 4 failures: `ImportError: DLL load failed while importing ncnn: An Application Control policy
has blocked this file` (Windows App Control on this PC; NCNN detector tests). None concern the nine
features. Skips: Unix sockets, Pi hardware, LiteRT DLL (same policy), POSIX permissions, Vosk
recording. Commands, skip reasons and the per-feature test-quality assessment:
`BASIRA_FEATURE_IMPLEMENTATION_MATRIX.md` §3-§4. **No test result here is hardware acceptance.**
