# BASIRA: Feature Gaps (nine requirements)

Date: 2026-12-16. HEAD `4a58404` = release `74fb463` for all feature code. Priorities:
**P0** safety or critical blocker · **P1** major functionality blocker · **P2** accuracy, performance
or reliability · **P3** enhancement or documentation. "Repro" commands run from the worktree root on
the dev PC with the project venv unless marked *Pi*.

Totals: P0 2 · P1 14 · P2 19 · P3 10.

---

## P0

### GAP-DEPTH-01: Depth obstacle check uses maps up to 2.5 s old, not aligned to the frame
* **Where:** `src/basira/perception/detector.py:519-546` (`_submit_depth`, `_current_depth`); `:548-574`.
* **Evidence:** the map is stamped with its completion time and accepted while
  `now - depth_ts <= 2.5 * DEPTH_INTERVAL` (2.5 s); YOLO frames are refused after 1.0 s
  (`MAX_FRAME_AGE`). The map is compared with the *current* frame's YOLO boxes.
* **Effect if enabled:** at 1.4 m/s a warning can describe the scene from 3.5 m earlier, or be
  suppressed by a YOLO box that is no longer where the obstacle was.
* **Repro:** read the code; unit test: produce a map, advance the clock 2.4 s, check it is still used.
* **Fix:** stamp the map with the source frame's capture time (`frame_ts`), reject maps older than
  `MAX_FRAME_AGE`, and suppress by YOLO boxes from the same frame (keep the boxes with the snapshot).
  Blocks enabling depth.

### GAP-DIST-01: Metric distance failed its only on-device check and cannot work at 0.5-3 m with the current camera
* **Where:** `src/basira/perception/distance.py`, `src/basira/tools/calibrate.py`;
  `audit_reports/BASIRA_TEST_RESULTS.md:110-113`.
* **Evidence:** 126.7 % mean error (3 m → box 0.428, 4 m → 0.208; ratio 2.06 against 1.33 expected).
  A level camera at ~1.6 m with 41.9° vertical FOV sees the floor only from ≈ 4.2 m, so whole-body
  boxes closer than that are impossible.
* **Effect:** a spoken metre value that is wrong in the dangerous direction (object reported
  farther than it is). Currently prevented: metres are off unless a check passes (`distance.py:393-449`).
* **Fix:** keep metres disabled (do **not** set `BASIRA_DISTANCE_MODE=model`, do not delete the failed
  calibration file); pursue hardware ranging (roadmap E1) or face-size for people only (roadmap C6).
  Do not enable spoken metres until the validation plan §8 passes.

---

## P1

### GAP-OCR-03: Cloud OCR has never run against the real model, the Pi camera or a real phone
* **Where:** whole `mobile_cloud` path; `audit_reports/CLOUD_OCR_TEST_RESULTS.md:6-23`.
* **Evidence:** every recognition result in tests is a stand-in; `benchmark.py` never run with `--yes`.
* **Fix:** the validation plan §2, after explicit approval of cost and images.

### GAP-OCR-06: Handwriting (English and Arabic) has no handling and no evidence
* **Where:** `cloud/ocr_backend/basira_cloud_ocr/vision.py:25-66` (general prompt only).
* **Fix:** measure on the handwriting part of the corpus; if CER is too high, test a stronger
  configured model (`OPENAI_VISION_MODEL`) or `detail=original`; report handwriting as unsupported if
  it still fails.

### GAP-CLO-01: Clothing colour never validated on Pi frames
* **Where:** `perception/clothing_color.py`; `docs/clothing_color.md`; tests are synthetic images only.
* **Fix:** recorded-frame validation (plan §1) before enabling for users.

### GAP-FACE-01: Face recognition is ON in the deployed profile without any validation
* **Where:** `config/profiles/basira-full.env` (`BASIRA_FACE_RECOGNITION=true`), shipped in 74fb463.
* **Evidence:** profile file; no false-accept/false-reject measurement anywhere.
* **Effect:** YuNet + SFace run for every person (CPU cost, unmeasured); if anyone is enrolled, names
  can be announced, including swapped names (GAP-FACE-03).
* **Repro (Pi):** `grep FACE_RECOGNITION ~/basira/.env ~/basira/app/config/profiles/basira-full.env; ls ~/basira/data/faces`.
* **Fix:** decide explicitly: set `BASIRA_FACE_RECOGNITION=false` in `~/basira/.env` until validated,
  or keep it on with no enrolments.

### GAP-FACE-02: No enrolment from the mobile app; CLI enrolment needs the service stopped
* **Where:** `api/server.py:494-506` (GET/DELETE only); `tools/register_face.py:304` opens the camera.
* **Fix:** `POST /faces/enroll` inside the running service (uses the detector's frames, no second
  camera owner), with an explicit consent step and name entry in both languages.

### GAP-FACE-03: Identities are cached by direction, not by track
* **Where:** `detector.py:703` (`object_key = f"{label}_{dir_en}"`), `:1170-1176`, `:1194-1200`.
* **Effect:** two people in the same third of the view can receive each other's name for up to 3 s.
* **Repro:** unit test with two person tracks in the centre third and one recognised face.
* **Fix:** key by `track.id`; re-identify on a new track; expire with the track.

### GAP-CUR-01: No Egyptian denomination recognition exists
* **Where:** `perception/currency_detector.py:1-106`; `tests/test_small_utils.py:45` asserts no value is claimed.
* **Evidence:** no model file anywhere (searched the whole `dev` folder); denomination = colour word.
* **Fix:** roadmap D1 (dataset, trained classifier, on-demand integration). Do **not** enable the
  heuristic for users: it reports any coloured, textured rectangle as a possible banknote.

### GAP-DEPTH-02: Path-obstacle heuristic fires on 61 % of general photos
* **Where:** `perception/depth_estimator.py:172-207`; `benchmarks/results/depth_x86/depth_results.json`.
* **Fix:** walking-footage validation (plan §7); likely redesign (floor-plane fit, temporal
  consistency, tilt compensation) or abandon spoken depth warnings.

### GAP-DIST-05: Accurate metres at 0.5-3 m need additional hardware
* **Where:** design limit (section 8 of the main audit).
* **Fix:** roadmap E1 (ToF / LiDAR / stereo evaluation).

### GAP-SOS-01: SOS carries no location
* **Where:** `mobile/App.js:435` sends only `{ requestId, message }`; no `expo-location` in
  `mobile/package.json`; no GPS on the Pi.
* **Fix:** add `expo-location` (foreground permission, timeout ≤ 5 s, send last known fix with its
  age and accuracy; never block the SOS on location), include them in `POST /sos`; the server already
  accepts and formats latitude/longitude (`server.py:475-477`, `sos.py:327-330`).

### GAP-SOS-02: No emergency contact management
* **Where:** `config.py:507-508` (one `TELEGRAM_CHAT_ID` from `.env`).
* **Fix:** contacts table (name, channel, chat ID), API + app screen, a per-contact test message.

### GAP-SOS-03: Alerts give up after ≈ 75 s of failures
* **Where:** `services/sos.py:369-376`, `SOS_MAX_ATTEMPTS=5`, `SOS_RETRY_BASE=5`.
* **Effect:** an SOS raised during a Wi-Fi/internet outage longer than about a minute is never sent,
  even after connectivity returns (the user is told it failed).
* **Fix:** keep retrying with capped backoff (e.g. every 60 s for 30 min) while telling the user
  "still trying"; and let the phone send through its own network (GAP-SOS-04).

### GAP-SOS-06: Real delivery never tested
* **Where:** all tests use fake transports; profiles keep dry run.
* **Fix:** plan §9 controlled test with a consenting recipient, after approval.

### GAP-X-01: No Pi performance figure exists with any of the nine features on
* **Where:** benchmarks are PC-only for depth/face/clothing; the Pi has run only detection, preview,
  audio and recording.
* **Fix:** plan §10 incremental benchmark (one feature at a time, detector FPS / p95 / temperature).

---

## P2

| ID | Gap | Where | Fix |
|---|---|---|---|
| GAP-OCR-01 | Mixed Arabic+English lines are labelled `unknown` and read by the **English** Piper voice | `vision.py:148-149`; `voice.py:196-198`; `controller.py:336-337` | Split mixed lines into same-script runs and speak each with its voice, or label by majority script |
| GAP-OCR-02 | Speech stops at 800 characters, mid-word, with no notice | `controller.py:330-337`, `OCR_MAX_SPOKEN_CHARS` | Cut at a word/line boundary and say "text continues, ask to repeat"; offer "read more" |
| GAP-OCR-04 | Android Expo Go very likely cannot trust the local CA → cloud OCR local test works only on iPhone | `cloud/ocr_backend/scripts/share_ca_once.py`; Android user-CA policy (unverified on a device) | Backend with a publicly trusted certificate, or a development build with a network security config; never disable verification |
| GAP-OCR-07 | No obstacle detection during the OCR burst (AF ≤ 1.5 s + switch + ~1 s + switch) | `sources.py:459-547` | Measure on the Pi; announce "reading, stand still"; consider AF in video mode only (already) and `OCR_CAPTURE_INTERVAL_MS` 300 |
| GAP-CLO-02 | No colour constancy / white balance; fixed HSV thresholds | `clothing_color.py:57-116` | Gray-world or white-patch normalisation per person box; thresholds tuned on recorded frames |
| GAP-CLO-03 | Region geometry, not segmentation: background, bags and torso skin can be sampled | `clothing_color.py:44-55, 229-232` | Optional lightweight person-parsing model, or at least edge/variance rejection and a torso skin check |
| GAP-CLO-04 | "Mixed/patterned" and "uncertain" are silent rather than said | `clothing_color.py:162-164` | Optional "patterned top" phrase after N agreeing "mixed" samples |
| GAP-FACE-04 | No second-best margin and no face-quality gate (size, blur, yaw) | `face_recognizer.py:137-141, 88` | Require best − second ≥ 0.05-0.08, face ≥ 40 px, landmark-based yaw limit; tune on consenting data |
| GAP-FACE-05 | BUG-012: a recognised name suppresses the routine person phrase for 30 s | `detector.py:750-756` | Suppress only the name, not the phrase |
| GAP-FACE-06 | Biometric templates stored unencrypted; consent not recorded | `face_recognizer.py:144-160` | File mode 600, consent record (who, when), documented retention, optional encryption at rest |
| GAP-DEPTH-03 | CPU oversubscription: 3 NCNN + 2 LiteRT threads (+ the single-threaded face worker, Piper synthesis, preview encode) on 4 cores. The ONNX fallback would also raise OpenCV from sequential to 2 threads process-wide (`cv2.setNumThreads(2)`); Ultralytics sets it to 0 on import (`ultralytics/utils/__init__.py:144`) | `config.py:343`; `depth_estimator.py:75-77` | `DEPTH_THREADS=1`, measure on the Pi; drop the process-wide setting |
| GAP-DEPTH-04 | Wall test assumes a downward-tilted camera (bottom row = floor near the feet) | `depth_estimator.py:25-33` | Measure mount pitch on recorded frames; adapt the grid or fit a floor plane |
| GAP-DEPTH-05 | No stairs/drop-off/low-obstacle logic | `depth_estimator.py` | Out of scope for monocular relative depth; consider the hazard specialist's "stairs" class (experimental) or a ToF sensor |
| GAP-DIST-02 | `calibrate` saves no frames or boxes, so a failure cannot be diagnosed | `tools/calibrate.py:96-107` | Save every measured frame with its box, model, preprocessing and optics to `~/basira/data/calibration/<stamp>/` |
| GAP-DIST-03 | Calibration uses a different preprocessing (letterbox, full frame) and possibly a different model from the runtime (squash 416) | `calibrate.py:45` vs `detector.py:1048, 1086` | Use the detector's exact preprocessing and `MODEL_PATH`; refuse if they differ |
| GAP-DIST-04 | "Whole body" accepted when the box ends > 1 % from the edge | `calibrate.py:50`; `detector.py:455` | ≥ 3-5 % margin plus a person aspect-ratio check |
| GAP-SOS-04 | No phone-side send path when the Pi is offline | `App.js:429-442` | App falls back to its own network (Telegram from the phone, or open SMS composer prefilled) |
| GAP-SOS-05 | Default ≈ 500 ms long press, no countdown (BUG-029, long-press part) | `App.js:517` | `delayLongPress` ≈ 1.5-2 s plus a 3-5 s cancellable countdown with speech |
| GAP-SOS-07 | GPIO SOS button not wired/enabled | `config.py:511-516` | Wire a button, enable `GPIO_ENABLED`, test the 2 s hold |

## P3

| ID | Gap | Where | Fix |
|---|---|---|---|
| GAP-OCR-05 | Pi allows 1-5 photographs, backend accepts ≤ 3; prompt always says "three" | `config.py:609`; `settings.py`; `vision.py:27` | Limit the Pi to 3; put the real count in the instruction |
| GAP-OCR-08 | Identical lines waiting in the speech queue are dropped | `voice.py:208-215` | Allow duplicates for reading items (persist) |
| GAP-OCR-09 | Duplicate text across photographs relies on the prompt only | `vision.py:29` | Measure in the corpus; add consecutive-duplicate-line removal if needed |
| GAP-FACE-08 | BUG-023: DB reload races with recognition | `face_recognizer.py:62-75` | Build a new list, then assign it |
| GAP-FACE-09 | Face deletion has no confirmation (BUG-029, face part) | `App.js:617-623` | Confirmation dialog naming the person |
| GAP-FACE-10 | `register_face` docstring does not say the service must be stopped | `tools/register_face.py:1-5` | Document, or replace by GAP-FACE-02 |
| GAP-DEPTH-06 | No user notice when depth stops working | `detector.py:533-535` | Diagnostic flag + one spoken notice, like camera stall |
| GAP-DEPTH-07 | "Pi 5: ~0.2-0.3 s/run" comment has no measurement behind it | `config.py:335` | Replace with a measured figure |
| GAP-CUR-02 | Heuristic scan ignores stale frames, rejects upright notes, runs continuously | `detector.py:1141-1154, 1206-1223`; `currency_detector.py:204-205` | Superseded by GAP-CUR-01 (on-demand model) |
| GAP-X-02 | Pi verification checks presence only for face, depth and SOS | `scripts/deploy/verify_pi.sh:132-155` | Add functional smoke checks (one MiDaS inference, one YuNet run on a bundled image, SOS dry-run round trip) |
