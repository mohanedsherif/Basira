# BASIRA Phase 1: Implementation Report

Date: 2026-12-16. Worktree `dev/basira-mobile-ocr`, branch `basira-mobile-ocr`.

| Item | State |
|---|---|
| Six audit reports | Committed alone: `dfa6f68 docs: add nine-feature audit reports` |
| Phase-1 code, tests, scripts, results, these reports | **Uncommitted, for your review** (no `git add .`; nothing pushed, merged or deployed) |
| Raspberry Pi, `~/basira/.env`, release 74fb463 bundle, backups | Not touched |
| Paid API calls, real SOS messages | None |
| Pre-existing uncommitted changes left as they were | `mobile/package.json`, `mobile/package-lock.json` (your `@expo/ngrok` dev dependency); an untracked file named `tbasira-full-5942642` followed by a garbled character (16 KB, 14 Dec), which looks like a mistyped `tar` output name: check and delete it yourself if it is not needed |

Test results and measurements: `BASIRA_FEATURE_TEST_RESULTS.md`. Plans: `BASIRA_CURRENCY_TRAINING_PLAN.md`,
`BASIRA_DISTANCE_FEASIBILITY.md`, `BASIRA_SOS_COMPLETION_PLAN.md`.

## Safety switches after phase 1

| Feature | Default in code | `basira-full` profile | Change |
|---|---|---|---|
| Face recognition | off | **now `false`** (was `true`) | profile changed in the repository only; the Pi is unchanged and your start command already disables it |
| Depth / obstacle warnings | off | off | unchanged; must stay off (§2 result) |
| Metric depth fusion | off | off | unchanged |
| Metric distance | only from a validated calibration | **`BASIRA_DISTANCE_MODE=off`** (was unset = auto; changed in the Phase 2 review) | calibration now also needs the same model and consistent samples |
| Clothing colour | off | off | method changed to "lab" for evaluation; still off |
| Currency | off | off | unchanged; heuristic to be replaced (plan) |
| SOS | dry run | dry run | unchanged |

---

## 1. Task 1: face identity by tracked person

### Before
`detector.py` stored each face result under `f"{label}_{direction}"` (for example `person_ahead`)
for 3 s and gave it to any person in that third of the view. Two people on one side could swap
names; a stranger stepping into a recognised person's place inherited the name; a slow result
was stored whenever it finished; one recognition was enough; and the best of two similar enrolled
matches was announced. A recognised name also silenced the whole person alert for 30 s (BUG-012),
and the face database reload could race with recognition (BUG-023).

### After
| Change | Location |
|---|---|
| New pure-logic module: identity belongs to a **track id**; each job carries a token (track id, track epoch, submit time); results for a vanished track, a changed epoch, or older than `FACE_RESULT_MAX_AGE` (1.5 s) are dropped and counted | `src/basira/perception/face_identity.py` |
| Track epoch changes (name, votes and pending results dropped) when the person **overlaps another person** (box IoU ≥ 0.20, where the IoU tracker can swap ids) or was **unseen for more than 0.5 s** (the tracker may have re-matched someone else) | `FaceIdentityAssociator.observe/invalidate`, `plan_people` |
| A face crop that **contains part of another person** (more than 10 % of the crop) is not sent to recognition | `plan_people` |
| **Temporal confirmation:** a name needs `FACE_CONFIRM_REQUIRED` (2) of the last `FACE_CONFIRM_WINDOW` (3) recognitions of that track, the latest agreeing and **no other name** in the window | `_decide` |
| A contradicting result (another enrolled person, or a face matching nobody) removes the name **at once**; "no face" (turned away) is neutral | `finish_job` |
| `FaceRecognizer.identify()`: MATCH only above `FACE_MATCH_THRESHOLD` (0.363) **and** a lead of `FACE_MATCH_MARGIN` (0.06) over the next enrolled person, otherwise AMBIGUOUS (no name); faces smaller than `FACE_MIN_FACE_PX` (40 px, untuned) are not recognised. `recognise()` kept for existing callers | `face_recognizer.py` |
| Database reload builds the list aside and swaps it in one assignment (BUG-023) | `reload_database` |
| Names are attached only from the associator; a name confirmed after the person was announced anonymously is said once per track ("Ahmed is ahead of you"), and not repeated within `FACE_ANNOUNCEMENT_COOLDOWN` if the same person is re-tracked | `detector.py: _announce_identity` |
| The person alert is no longer silenced by the name cooldown (BUG-012) | `detector.py: _speak_object` |
| Face work only for COCO person tracks (not the experimental hazard tracker); emotion results also attached by track | `detector.py: _handle_object` |
| Diagnostics: `faces` block (tracks, named, accepted/stale/invalidated counters) | `detector.diagnostics()` |
| Recognition stays fully offline (local ONNX files, local `.npz` database) | test `test_offline_recognition_needs_no_network` |

New settings (`config.py`): `BASIRA_FACE_MATCH_MARGIN`, `BASIRA_FACE_MIN_FACE_PX`,
`BASIRA_FACE_CONFIRM_REQUIRED`, `BASIRA_FACE_CONFIRM_WINDOW`, `BASIRA_FACE_RESULT_MAX_AGE`,
`BASIRA_FACE_RECHECK_SECONDS`, `BASIRA_FACE_REASSIGN_GAP` (added in the Phase 2 review).
`BASIRA_FACE_IDENTITY_TTL` is no longer used.

### Regression tests (`tests/test_face_identity.py`, 22 tests)
Two people in the same direction keep their own names; crossing people never receive each
other's name and are re-confirmed afterwards; a tracker id swap during overlap names nobody; a
stranger in a recognised person's place is not named; unknown faces stay anonymous; late results
after the person left and slow results are dropped; ambiguous matches name nobody; contradiction
removes a name. Mutation check: disabling the overlap reset, or the reset itself, makes 2 and 5
of these tests fail respectively (they are not vacuous).

### Remaining blockers
False-accept / false-reject rates are **unmeasured**: thresholds 0.363 / 0.06 / 40 px are
OpenCV's published value and untuned starting points. Needs the consenting-participant test
(validation plan §5) on the Pi camera, plus enrolment from the app (B4) and consent records.
Face recognition stays off until then.

---

## 2. Task 2: depth safety blockers

### Before
A MiDaS map was stamped with its **completion** time, accepted for up to 2.5 s, and its obstacle
cell was compared with the **current** frame's YOLO boxes. No age or latency was measured. The
ONNX fallback changed OpenCV's thread count for the whole process.

### After
| Change | Location |
|---|---|
| `DepthResult`: map + source **frame id**, **monotonic capture time** of the source frame, that frame's COCO boxes (fractions), submit/finish times, processing ms | `detector.py` |
| A map is used only if its **source frame** is at most `BASIRA_DEPTH_MAX_AGE` (0.6 s) old; stale maps are counted, never spoken | `_current_depth` |
| YOLO suppression uses the boxes of the map's **own** frame; each map is checked once (by frame id) | `_check_path_obstacle` |
| Metric fusion (off) may use only maps ≤ 0.25 s old | `_process_frame` |
| Measured and shown in diagnostics: submitted, completed, failed, skipped while busy, rejected stale, checked, spoken; processing time and age-at-use summaries | `depth_diagnostics()` |
| Bounded work kept: one job at a time, at most every `DEPTH_INTERVAL`; job submitted after the frame's boxes exist | `_submit_depth` |
| No process-wide `cv2.setNumThreads` in the ONNX fallback | `depth_estimator.py` |
| The Pi run-time comment ("0.2-0.3 s/run") replaced by "not measured" | `config.py` |

Tests: `tests/test_depth_freshness.py` (12): an old-frame map never speaks even if it just
finished; stale maps counted once; each map checked once; suppression by the source frame's
boxes and not by current ones; a stale current frame never speaks; ages reported; the job carries
its frame id, capture time and boxes; only one job at a time; fusion ignores maps that are not
nearly current.

### Investigation of the 61 % activation (`scripts/evaluation/evaluate_depth_obstacles.py`)
On pedestrian-view photos with obstacle labels (ROD hazard split, 600 tuning + 600 held-out
test images), the current rule fires on 67 % of test images with precision 0.30, when 29 % of
images contain a labelled obstacle in the path: **no better than chance**. The **wall rule**
(top cell as close as the bottom) causes almost all activations (63.5 % alone): it assumes a
downward-tilted camera with floor at the bottom of the view. A floor-profile candidate tuned on
the separate split reduces false activation to 11 % but finds only 16 % of obstacles (precision
0.36). **No single-image rule tested here is good enough to speak.** The runtime rule was
therefore **not** replaced (a weaker rule that fires less often would only look safer). Full
numbers: `BASIRA_FEATURE_TEST_RESULTS.md` §2.

### Remaining blockers
Depth must stay off. Required next: recorded walking footage from the glasses on the Pi with
frame-level obstacle labels (validation plan §7), temporal rules evaluated on sequences, and Pi
CPU cost. A range sensor (distance study) may replace monocular depth for obstacle range. YOLO
danger and approach warnings are unchanged.

---

## 3. Task 3: OCR language handling

### Before
The Pi labelled each line by majority script; a mixed line ("مخرج Exit") went whole to one Piper
voice, which skips the other script (GAP-OCR-01). Long text was cut mid-word with no notice
(GAP-OCR-02). A repeated line was dropped by the speech de-duplication (GAP-OCR-08). The Pi
accepted 4-5 photos that the backend refuses (GAP-OCR-05).

### After
| Change | Location |
|---|---|
| `segment_by_script`: each line split into Arabic and English spans in reading order; Arabic-Indic digits go to the Arabic voice; numbers, punctuation and `[?]` stay attached to a neighbouring span (cut at the last space between scripts); nothing dropped, reordered or translated | `src/basira/speech/language_segments.py` |
| All three reading paths (cloud/phone result, repeat, on-Pi EasyOCR) speak through one helper; each span goes to its own Piper voice; English-only mode of the legacy readers unchanged | `controller.py: _read_lines` |
| Cut at a word boundary (never a fragment such as "Li"), then "The text continues. The full text is shown in the Basira app" after the text | `cut_at_word`, `phrases.READ_TRUNCATED` |
| Read text is never de-duplicated in the speech queue (alerts still are) | `voice.py: _enqueue` |
| Start-up check: `OCR_CAPTURE_COUNT` ≤ 3 with `mobile_cloud` | `config.py: validate` |
| Backend instruction: text may be printed or handwritten, transcribe only what is visible, never a guess | `cloud/.../vision.py` (response conventions; your verbatim instruction text unchanged) |

Preserved: three-image burst, one Responses API call, job/claim architecture, preview pausing,
reading priority below every alert.

Tests: `tests/test_language_segments.py` (18), `cloud/ocr_backend/tests/test_language_responses.py`
(19): Arabic-only, English-only, mixed, numbers/punctuation, harakat, handwritten answers
(neat, partly unreadable, Arabic, nearly illegible), unreadable handwriting not spoken, no text,
whitespace-only, over-long text, malformed answers, the model's language label not trusted.
Updated: `test_cloud_ocr.py` (the old assertion encoded the defect), `test_mobile_ocr.py` (cap).

### OpenAI model compatibility (official documentation, read 2026-12-16)
`gpt-6-luna` (developers.openai.com/api/docs/models/gpt-6-luna): model id `gpt-6-luna`, marked
Latest; input text and image; `v1/responses` supported; Structured Outputs listed as a supported
feature; `reasoning.effort` supports none/low/medium/high/xhigh/max. The Structured Outputs guide
shows the exact `text.format = {type: "json_schema", name, schema, strict: true}` shape the backend
uses. **Not confirmed:** the image-token multiplier for `gpt-6-luna` (the vision guide does not
list it), so the cost below is a bound. Abuse-monitoring logs are kept up to 30 days even with
`store=false` (your-data guide).

### Real test commands and cost (NOT run: needs your approval and an API key)
```powershell
cd "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
# 1. Free: check the corpus and the script with a stand-in (no OpenAI call, numbers are not measurements)
.venv\Scripts\python.exe benchmark.py --corpus D:\ocr_corpus --variants 3:high:2304 --out results\dry_run.json --dry-run
# 2. PAID (only after approval): one variant, every corpus entry once; prints the call count first
.venv\Scripts\python.exe benchmark.py --corpus D:\ocr_corpus --variants 3:high:2304 --out results\real_run_1.json --yes
# 3. End to end with the phone: run_local.py checks the key and model with one free
#    GET /v1/models/gpt-6-luna before serving (CLOUD_OCR_LOCAL_TEST_GUIDE.md)
.venv\Scripts\python.exe run_local.py --host <PC Wi-Fi IPv4> --cert <cert.pem> --key <key.pem>
```
Corpus format: `<corpus>/manifest.json` with 3-photo bursts and ground truth
(`benchmark.py` docstring); take bursts with `scripts/deploy/capture_ocr_burst.py` on the glasses.
Include Arabic-only, English-only, mixed lines, numbers, Arabic and English handwriting, blank
pages and blurred bursts.
Cost per reading (3 photos, one request), at $0.10 / 1M input and $0.50 / 1M output tokens:
images are 2304 × 1296 → 72 × 41 = 2952 patches of 32 px, above the 2500-patch cap documented
for comparable models, so each image is resized to at most about 2500 patches; with an
**assumed** multiplier of 1.2 (the value documented for gpt-5.6-luna and gpt-6-astra, not for
gpt-6-luna) that is ≤ 3000 tokens per image → ≤ 9000 image tokens + about 1000 instruction tokens
→ **≤ $0.0010 input + ≤ $0.0003 output (600 output tokens) ≈ $0.0013 per reading**. A 100-reading
validation corpus therefore costs in the order of **$0.15-0.20**, plus any reasoning tokens
(billed as output) if `reasoning.effort` is set above `none`. Check the real `usage` numbers the
backend logs after the first approved call.

### Remaining blockers
No real recognition has ever been run: accuracy on Arabic, English, mixed, handwriting is unknown
until the approved corpus run (validation plan §2). Whether Piper's Arabic voice reads ASCII digits
well inside Arabic spans must be listened to on the Pi.

---

## 4. Task 4: clothing colour

### Review of the prototype (before)
Fixed regions in the YOLO box, per-pixel HSV hue bands, share/margin abstention, skin guard on
the lower region, darkness and over-exposure gates, 3-of-4 temporal agreement, once per track,
silent after warnings. Missing: illumination correction, robust handling of dark and shadowed
pixels (HSV saturation is unstable there), background rejection.

### After (method `"lab"`, `BASIRA_CLOTHING_METHOD`, original kept as `"hsv"`)
| Change | Why |
|---|---|
| Shades-of-gray (p = 6) colour-cast estimate from the frame, gains clamped to 0.75-1.35, **skipped when one vivid hue fills ≥ 30 % of the view** (a red wall is not a red light) | casts from indoor light; the guard came from a measured failure (red wall precision 0.36 before it) |
| CIELAB nearest-reference classification (several shades per colour), lightness weighted 0.35, pixels far from every reference count as no colour; achromatic threshold scales with lightness | shadows change L more than hue; unknown colours abstain |
| Pixels matching the background just beside the box removed (if ≤ 50 % of the region) | person turned sideways, arms out |
| In dim scenes (median V < 85) a 70 % majority is required | colours drift in the dark |
| Illuminant gains computed once per frame, shared by all people | cost |

Kept unchanged: regions, skin guard, multi-person handling by track id with other boxes masked,
3-of-4 stabilisation, Arabic/English phrases, danger priority.

### Comparison (same images; SYNTHETIC; held-out seed; `benchmarks/results/clothing_color/`)
| | hsv (before) | lab (after) |
|---|---|---|
| Precision of spoken colours (share 0.55) | 0.578 | **0.623** |
| Precision at share 0.85 / claim rate | 0.599 / 0.345 | **0.682 / 0.505** |
| Wrong claims, share of all regions | 0.291 | **0.253** |
| Patterned shirt given one colour | 0.312 | **0.275** |
| Colour of the other person (2-person scenes, of 108) | 4 | **2** |
| Time per person, dev PC | 0.62 ms | 2.64 ms |

Worse or not better: warm indoor light (0.548 vs 0.555), patterned false claims at share
0.65-0.75, 4× slower (still under 5 ms on the PC; Pi unmeasured). **Neither method is close to the
90 % precision gate.** Dominant remaining errors: white → gray, orange → brown, purple → blue,
brown/gray → black (dim light and shadows).

Tests: `tests/test_clothing_lab.py` (14) plus the existing 63 unchanged.

### Remaining blockers
Real-frame validation on the Pi camera (validation plan §1) is the only acceptable evidence.
Likely next steps: drop or restrict "brown" and "gray" claims (precision 0.31 / 0.40), and
abstain in dim scenes. Stays off.

---

## 5-7. Prepared, not implemented

* Currency: `BASIRA_CURRENCY_TRAINING_PLAN.md` (no download, no training).
* Distance: `BASIRA_DISTANCE_FEASIBILITY.md`. **Implemented** from it: calibration-tool corrections
  (runtime preprocessing shared with the detector via `inference/detection.py: runtime_predict`,
  model identity stored and enforced, 4 % edge margin, pinhole-consistency check, evidence frames
  and JSON, camera-height warning), `tests/test_calibration_tool.py` (10). Metric distance stays off.
* SOS: `BASIRA_SOS_COMPLETION_PLAN.md` (no SOS code changed).

## Hardware acceptance still required (none of it done)

| Feature | Acceptance on the Pi |
|---|---|
| Face | consenting participants; FAR ≤ 1 %, correct-name rate reported by distance; no wrong name in multi-person scenes |
| Depth | labelled walking footage; precision/recall above chance by a margin set in the plan; detector FPS ≥ 95 % with depth on |
| OCR | approved real corpus; mixed-language lines heard with both voices; reading latency |
| Clothing | real-frame matrix, precision ≥ 90 % per enabled colour, 0 wrong-person in 30 scenes |
| Distance | `BASIRA_DISTANCE_FEASIBILITY.md` §6 |
| Currency, SOS | their plans |
| Performance | detector FPS, latency and temperature with each feature on vs off, on the Pi |
