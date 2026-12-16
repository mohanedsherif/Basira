# BASIRA: Feature Completion Roadmap

Date: 2026-12-16. Based on `BASIRA_COMPLETE_FEATURE_AUDIT.md` and `BASIRA_FEATURE_GAPS.md`.
Effort is in engineer-days (d) for one developer familiar with the code, excluding waiting for
approvals or hardware delivery. All estimates are estimates.

## Recommended order

| Step | What | Why first | Tasks |
|---|---|---|---|
| 0 | Safety hygiene on the Pi (no code) | Removes an unvalidated feature from use and confirms metres/depth stay off | A3, A4, check `.env` |
| 1 | Pi performance baseline | Every later decision needs real Pi FPS/latency/temperature | F7 |
| 2 | Cloud OCR to a validated state | Closest to done; small fixes, then one controlled real run | B5 → F1 (→ B6 for Android) |
| 3 | SOS to a usable emergency feature | High user value, mostly integration work | B1, B3, B2 → F6, E2 |
| 4 | Face recognition correctness | Already switched on in deployment | C4, B4 → F3 |
| 5 | Clothing colour | Cheap at runtime, needs accuracy work | C5 → F2 |
| 6 | Depth go/no-go | P0 defect, high false-alarm risk; may end in "not for users" | C1, C2 → F4 → (C3) |
| 7 | Distance | Not achievable in software at 0.5-3 m; hardware decision | C6 → F5 → E1 |
| 8 | Egyptian currency | Longest (data + training); start data collection in parallel from step 2 | D1 → F8 |

---

## A. Ready to enable without code changes

| ID | Task | Dependencies | Acceptance criteria | Effort | Risks |
|---|---|---|---|---|---|
| A1 | Switch the Pi to `BASIRA_OCR_PROVIDER=mobile_cloud` **for a supervised test only** | Backend running with an approved key; phone token; iPhone with the local CA trusted | Plan §2 smoke test passes (one English printed sign read correctly end to end) | 0.25 d | Paid calls; images leave the device (OpenAI keeps abuse logs ≤ 30 days) |
| A2 | `BASIRA_CLOTHING_COLOR_ENABLED=true` **for recorded-frame evaluation only** | none | Detector FPS unchanged within 5 % (plan §1) | 0.1 d | Wrong colours if heard by users before F2 |
| A3 | Decide the face flag: `BASIRA_FACE_RECOGNITION=false` in `~/basira/.env` until F3 passes (recommended), or keep on with no enrolments | none | `/status` and the start-up banner show the chosen state; `ls ~/basira/data/faces` recorded | 0.1 d | None |
| A4 | Keep `BASIRA_SOS_DRY_RUN=true`, `BASIRA_DEPTH_ESTIMATION=false`, `BASIRA_DISTANCE_MODE` ≠ `model`; keep the failed calibration file | none | `verify_pi.sh` SOS check passes; `/diagnostics` `distance.metres` says "none" | 0.1 d | None |

Not in A: depth (P0 defect), currency (no model), metric distance (failed validation).

## B. Configuration or integration work

| ID | Task | Dependencies | Acceptance criteria | Effort | Risks |
|---|---|---|---|---|---|
| B1 | SOS location: `expo-location` in the app; send lat/lon, accuracy and fix age with `POST /sos`; never delay the SOS for a fix (≤ 5 s budget, else last known or none) | Expo SDK 58 module; permission text | Dry-run alert row has coordinates within 50 m of a reference fix outdoors; SOS still created within 1 s with location denied | 1.5 d | Permission denial; indoor fixes poor; Expo Go permission prompts differ per OS |
| B2 | Emergency contacts: table + API + app screen (add, test, remove); per-contact Telegram chat ID | B1 optional | Contact test message accepted by Telegram (F6); removal stops sending | 2.5 d | Secrets in the DB; contacts must start the bot chat first |
| B3 | SOS resilience: retry every 60 s up to 30 min after the fast attempts, spoken "still trying"; phone fallback (send from the app over its own network, or open a prefilled SMS composer); `delayLongPress` 1.5-2 s with a 3-5 s cancellable countdown | B2 | Network-outage simulation of 10 min: alert accepted after reconnection; countdown cancels cleanly; no duplicate without the "POSSIBLE REPEAT" label | 3 d | Duplicate alerts; SMS composer needs a user tap |
| B4 | Face enrolment in the service: `POST /faces/enroll` (uses the detector's frames, no second camera owner), names in EN/AR, explicit consent step and record, app screen; delete confirmation | C4 | Enrol, recognise, delete from the app on the Pi; the `.npz` and consent record are gone after delete | 4 d | Biometric data handling; enrolment quality on the glasses camera |
| B5 | OCR fixes: split mixed-script lines by script for Piper (GAP-OCR-01); cut at a word boundary + spoken "text continues" (GAP-OCR-02); limit Pi count to the backend's 3 and put the real count in the instruction (GAP-OCR-05); allow repeated reading lines (GAP-OCR-08) | none | New unit tests; a mixed line is spoken as two voices; long text says it was shortened | 1.5 d | Splitting may break mid-phrase numbers; keep numbers with the surrounding script |
| B6 | Backend with a publicly trusted certificate (managed host), needed for Android Expo Go | Approval for hosting and cost | Android Expo Go reading succeeds without any trust change on the phone | 1 d | Hosting cost; data leaves the home network; key management |
| B7 | `verify_pi.sh` functional smoke checks: one MiDaS inference, one YuNet run on a bundled image, SOS dry-run round trip | none | Checks fail when the model is corrupted | 0.75 d | none |

## C. Algorithm or model improvements

| ID | Task | Dependencies | Acceptance criteria | Effort | Risks |
|---|---|---|---|---|---|
| C1 | **Depth staleness/alignment (P0):** stamp maps with the source frame time, reject maps older than `MAX_FRAME_AGE`, suppress using that frame's YOLO boxes | none | Unit tests: a map older than 1 s never triggers speech; suppression uses same-frame boxes | 1 d | Fewer depth checks (needs depth < 1 s) |
| C2 | Depth CPU budget: `DEPTH_THREADS=1`, remove the process-wide OpenCV thread change, pause depth when detector FPS < floor or temp > 80 °C | F7 | Detector FPS with depth on ≥ 95 % of FPS with depth off on the Pi | 0.5 d | Slower depth |
| C3 | Depth heuristic redesign (only if F4 shows promise): floor-plane or row-profile model adapted to the measured mount pitch; temporal consistency over ≥ 3 maps; "possible obstacle" wording | F4 | Plan §7 thresholds met | 4 d | May still fail: monocular relative depth on a head mount |
| C4 | Face: key identity by track ID; second-best margin ≥ 0.05-0.08; face ≥ 40 px and yaw limit; fix BUG-012 and BUG-023 | none | Unit tests for two people in one third; FAR measured in F3 | 2.5 d | Threshold tuning needs consenting data |
| C5 | Clothing: per-person gray-world/white-patch normalisation; thresholds fitted on recorded frames; optional "patterned" phrase | Recorded frames (F2 data) | Plan §1 gates met | 3 d | Lighting variety in Egypt (strong sun, mixed indoor) |
| C6 | Distance: calibration tool saves frames + boxes + optics; uses the runtime preprocessing and model; ≥ 3-5 % truncation margin; experimental face-size distance for frontal faces | none | A re-run produces a diagnosable record; face-size estimate evaluated in F5 | 1 d + 4 d (face size) | Face-size works only for frontal faces |

## D. Model training

### D1. Egyptian banknote recogniser

| Item | Proposal |
|---|---|
| Classes | 5, 10, 20, 50, 100, 200 EGP, **separate classes for paper and polymer issues** where both circulate (10 and 20 EGP), front and back folded into the denomination; plus `not_a_note` (rejection) and optionally `other_currency`. 1 and 0.5 EGP notes only if still encountered in use. Confirm the current issue list with the Central Bank of Egypt before collecting data |
| Data sources | (1) Own photographs of notes the team owns, both sides, taken **with the glasses camera** and a phone; (2) public datasets (search Kaggle/Roboflow for "Egyptian currency"), each checked for licence, issue (paper vs polymer) and leakage; (3) negatives: receipts, cards, book covers, packaging, phones, other currencies. No scraping of images with unclear rights |
| Volume | ≥ 300 images per denomination-issue class across ≥ 5 physical notes each, ≥ 1500 negatives |
| Splits | Grouped by **physical note and session** (no near-duplicate frames across splits): 70/15/15; a separate test set recorded on the glasses only |
| Augmentation | Rotation 0-360°, perspective, partial crops (≥ 50 % visible), folds/creases, blur, brightness/contrast, colour temperature, JPEG compression; **no hue shift** beyond small amounts (colour is a cue) |
| Architecture | Option 1 (recommended): on-demand **classifier** on the centre crop (YOLO11n-cls or MobileNetV3-Small, 224 px). Option 2: YOLO11n **detector** with denomination classes at 320 px, if notes are not held centrally |
| Export | NCNN (same runtime as the detector, already on the Pi), alternatively ONNX or TFLite (LiteRT already installed) |
| Pi cost | **Estimate:** a 224 px nano classifier on the Pi 5 CPU is in the order of 10-30 ms per run; run on demand ("what note is this"), 3-5 frames, majority vote |
| Decision rule | Speak only if ≥ 3 of 5 frames agree, top probability ≥ calibrated threshold and margin ≥ 0.2; else "not sure, hold the note flat in front of you" |
| Metrics | Per-class precision and recall, confusion matrix (especially 5/50, 10/100, 20/200), unknown-rejection rate on negatives, accuracy by condition (rotation, fold, lighting) |
| Gate | Precision ≥ 98 % per spoken class, recall ≥ 90 %, false acceptance on negatives ≤ 1 %, zero confusion between denominations that differ by 10× in the glasses test set |
| Effort | Data 6-8 d, training/export 2-3 d, integration (on-demand action, API, app button, voice intent) 2 d, validation 2 d: **12-15 d** |
| Risks | Polymer notes reflect light; worn notes; dataset licences; counterfeit detection is **out of scope** and must not be claimed |

## E. Additional hardware

| ID | Task | Options (verify datasheets before purchase) | Acceptance criteria | Effort | Risks |
|---|---|---|---|---|---|
| E1 | Range sensor for spoken metres | (a) Multizone ToF, e.g. ST VL53L5CX/VL53L8CX: 8 × 8 zones, I2C, ~4 m range, ~60° field; (b) single-point LiDAR, e.g. Benewake TF-Luna/TFmini-S: narrow beam, ~0.2-8/12 m, UART; (c) stereo depth camera, e.g. Luxonis OAK-D Lite: USB, heavier and more power | Plan §8 thresholds at 0.5-5 m, outdoors and indoors | Evaluation 3-5 d, integration 3-5 d | Sunlight degrades ToF; narrow beam misses off-axis objects; weight/power on glasses |
| E2 | Physical SOS button on GPIO | Momentary switch to a GPIO pin and ground | 2 s hold creates exactly one alert; a brush does not | 0.5 d | Wiring on a head-worn device |

## F. Real-world validation

| ID | Validation | Procedure | Effort |
|---|---|---|---|
| F1 | Cloud OCR corpus (EN/AR printed, EN/AR handwriting, mixed, numbers, low light, blur, blank) | Plan §2 | 2-3 d |
| F2 | Clothing colour matrix | Plan §1 | 2 d |
| F3 | Face FAR/FRR with consenting participants | Plan §5 | 2-3 d |
| F4 | Depth supervised walking | Plan §7 | 3-5 d |
| F5 | Distance at 0.5-5 m | Plan §8 | 2 d |
| F6 | SOS controlled real delivery | Plan §9, explicit approval, consenting recipient | 0.5 d |
| F7 | Pi combined performance | Plan §10 | 1-2 d |
| F8 | Currency glasses test set | D1 gate | inside D1 |

## Remaining effort (estimate)

| Group | Effort |
|---|---|
| A | ≈ 0.5 d |
| B | ≈ 14 d |
| C | ≈ 16 d |
| D | 12-15 d |
| E | 6-11 d (plus delivery time) |
| F | 13-18 d |
| **Total** | **≈ 60-75 engineer-days** (roughly 12-15 weeks for one developer). A graduation-scope subset (steps 0-5: OCR, SOS, face, clothing validated; depth/distance/currency documented as limitations) is **≈ 30-35 d** |
