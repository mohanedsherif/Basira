# BASIRA — Bug Report

Audit date: 2026-11-21 · Branch `pi-migration-baseline` · Commit `c2db1a4` (working tree clean)

## Classification

| Label | Meaning |
|---|---|
| **CONFIRMED BUG** | Reproduced by running code (fake transports and stubs; nothing was sent), or the code can only behave one way |
| **SUSPECTED** | Strong evidence in the code, but proving it needs hardware or a package that is not here |
| **ENVIRONMENT ISSUE** | A problem with this PC or the Pi, not with BASIRA's code |
| **DEPLOYMENT RISK** | A script defect that could damage, or wrongly pass, an installation |

Severity: **P0** can cause a missed hazard warning or an unsafe demo · **P1** safety, data-integrity or deployment-integrity defect · **P2** functional or integration defect · **P3** quality or robustness problem.

Line numbers refer to commit `c2db1a4`.

## Summary

| ID | Sev | Label | Title |
|---|---|---|---|
| BUG-001 | **P0** | CONFIRMED BUG | Mute drops danger warnings and the "camera lost" and "detection down" warnings |
| BUG-002 | **P1** | CONFIRMED BUG | Cancelling an SOS during a send records `cancelled` although Telegram accepted it |
| BUG-003 | **P1** | CONFIRMED BUG | An SOS retry with a used `request_id` returns the old failed alert and sends nothing |
| BUG-004 | **P1** | CONFIRMED BUG | One global danger cooldown hides the "Danger, stop" warning for every other object for 8 s |
| BUG-005 | **P1** | CONFIRMED BUG | The `verify_pi.sh` speaker test cannot fail |
| BUG-006 | **P1** | DEPLOYMENT RISK | `setup_pi.sh` runs `apt-get install -y` with no simulation and no `--no-remove` guard |
| BUG-007 | P2 | DEPLOYMENT RISK | `run_pi_validation.sh` hides test failures (`\|\| true`) and exits 0 |
| BUG-008 | P2 | SUSPECTED | The `verify_pi.sh` camera-detected check passes on any colon in the output |
| BUG-009 | P2 | CONFIRMED BUG | The API listens only on the Pi itself by default, so the phone cannot connect |
| BUG-010 | P2 | CONFIRMED BUG | After a language change at runtime, every Arabic alert is synthesised again |
| BUG-011 | P2 | CONFIRMED BUG | Cache-miss speech synthesis blocks the voice thread, so a danger alert waits |
| BUG-012 | P2 | CONFIRMED BUG | A recognised face suppresses the whole "person" obstacle alert for 30 s |
| BUG-013 | P2 | CONFIRMED BUG | Close medium-priority obstacles (chair, table, bed, bench) never get a danger alert |
| BUG-014 | P2 | CONFIRMED BUG | The API can raise confidence to 0.95, silencing most detections with no warning |
| BUG-015 | P2 | DEPLOYMENT RISK | `deploy_pi.sh` restarts the service on the new release with no health check or automatic rollback |
| BUG-016 | P2 | CONFIRMED BUG | A scene-summary request is silently lost while frames are stale or the camera is down |
| BUG-017 | P3 | CONFIRMED BUG | Cooldowns and speech expiry use the wall clock (`time.time()`) |
| BUG-018 | P3 | CONFIRMED BUG | Colour feature says "It's unknown" |
| BUG-019 | P3 | CONFIRMED BUG | A `vcgencmd` subprocess runs inside the detection loop about every 2 s |
| BUG-020 | P3 | SUSPECTED | The OCR deskew uses the old OpenCV `minAreaRect` angle convention |
| BUG-021 | P3 | SUSPECTED | EasyOCR may try to download models on an offline Pi |
| BUG-022 | P3 | CONFIRMED BUG | A negative `Content-Length` makes the API handler block on `read(-1)` |
| BUG-023 | P3 | CONFIRMED BUG | The face-database reload races with recognition in the worker thread |
| BUG-024 | P3 | CONFIRMED BUG | `Controller._run_exclusive` is not atomic |
| BUG-025 | P3 | CONFIRMED BUG | Two `verify_pi.sh` checks cannot fail (Arabic speech, SOS mode) |
| BUG-026 | P3 | CONFIRMED BUG | `install_release.sh` ignores a failed SQLite backup integrity check |
| BUG-027 | P3 | CONFIRMED BUG | The `frames_dropped` metric counts frames skipped on purpose |
| BUG-028 | P3 | CONFIRMED BUG | Dead code and labels the model can never produce |
| BUG-029 | P3 | CONFIRMED BUG | Mobile: face deletion has no confirmation; SOS uses the default 500 ms long press |

Environment issues (ENV-01 to ENV-07) are listed separately at the end. They are not application defects.

---

## BUG-001 — Mute drops danger warnings and system-failure warnings (P0, CONFIRMED BUG)

- **Files:** `src/basira/speech/voice.py:124-126` (`say`), `voice.py:156-158` (`_say_one`). Mute is reachable from `control/controller.py:39-41`, `control/buttons.py:28` (GPIO), `api/server.py:126-127` (`POST /commands/mute`), and the mobile app's Mute button (`mobile/App.js:262`).
- **Root cause:** `say()` returns before it looks at the priority:
  ```python
  def say(self, en_text, ar_text=None, priority="medium"):
      if self._muted:
          return
  ```
  This drops `danger` alerts ("Danger! Car is very close, stop immediately"), `phrases.CAMERA_DOWN`, `phrases.DETECTION_DOWN` and `phrases.SOS_FAILED`.
- **Reproduction (run in this audit):** set `VoiceEngine._muted = True`, call `say("Danger! Car is very close…", None, "danger")`. Result: `queued items: 0`.
- **Effect:** If a user mutes chatter (by mistake, by a brushed GPIO button, or from the app), the glasses stop giving any obstacle warning, with no sign that anything is wrong. Muting does not even stop the obstacle-detection status in the app from showing "ACTIVE". The test `tests/test_voice_pipeline.py::test_mute_silences_new_speech` treats this behaviour as correct.
- **Suggested fix:** Mute should apply only to `low`/`medium`/`reading`. `danger` alerts and system-failure phrases should always pass. Alternatively, auto-unmute after N minutes and say "muted" when an alert is suppressed. Update the test.

## BUG-002 — Cancelling an SOS during a send records `cancelled` although Telegram accepted it (P1, CONFIRMED BUG)

- **Files:** `src/basira/services/sos.py:281-283` (`cancel`), `sos.py:166-185` (`transition`, terminal check at line 172), `sos.py:306-328` (`_attempt`).
- **Root cause:** `SENDING` is not a terminal state, so `cancel()` can move a row from `sending` to `cancelled` while the HTTP request is in flight. When the send returns `accepted`, `transition(ACCEPTED)` finds a terminal row and returns `False` silently (line 172-174). The acceptance and `provider_ref` are lost.
- **Reproduction (run in this audit, fake transport that blocks, then accepts):**
  ```
  cancel during send -> cancel returned cancelled | final status: cancelled | provider actually accepted: True
  history: [(None,'pending'), ('pending','sending'), ('sending','cancelled')]
  ```
- **Effect:** The app shows "Cancelled" (`mobile/src/api.js:16`) while the emergency contact received the SOS. The guarantee in the module docstring ("honest delivery reporting") is broken. The same race occurs if the user cancels while a retry is in flight.
- **Suggested fix:** Refuse to cancel while `status == SENDING`, or record `cancel_requested` and let `_attempt` settle the final state. Always record a provider acceptance in `sos_history`, even when the row is already terminal. Add a test that cancels during a send.

## BUG-003 — An SOS retry with a used `request_id` returns the old failed alert and sends nothing (P1, CONFIRMED BUG)

- **Files:** `src/basira/services/sos.py:265-268` (`trigger`: an existing `request_id` always wins), `sos.py:200-202`. Client side: `mobile/App.js:160-174`. `pendingRequest.current` is kept after any error (line 163) and cleared only after a successful reply (line 167).
- **Root cause:** Idempotency never expires. If the phone's first request reached the Pi but the reply was lost, and the alert later became `failed` or `unknown` (for example, no internet on the Pi), the next press reuses the same id. The server returns the dead event with `created: False`.
- **Reproduction (run in this audit, always-failing fake transport, `SOS_COOLDOWN = 0`):**
  ```
  first press: True failed
  retry with same request_id after failure -> created: False status: failed same event: True
  ```
- **Effect:** A user presses SOS again after a failure and nothing new is attempted. `sos.py:205-207` explicitly promises that "pressing again after a failure always starts a fresh attempt", and that is not true for app presses. `tests/test_sos.py::test_request_id_is_idempotent_after_the_cooldown` encodes the current behaviour.
- **Suggested fix:** On the server, treat a `request_id` whose event is `failed`, `unknown` or `cancelled` as new. On the client, clear `pendingRequest` once the server has answered, or after about 60 s.

## BUG-004 — One global danger cooldown hides the "Danger, stop" warning for every other object (P1, CONFIRMED BUG)

- **Files:** `src/basira/perception/detector.py:374-386` (`_check_danger_zone`, a single `self._last_danger`), `config.py:157` (`DANGER_COOLDOWN = 8`).
- **Root cause:** The cooldown is shared by every label and direction.
- **Reproduction (run in this audit):** `_check_danger_zone("car", …)` returns `True`; `_check_danger_zone("bus", …)` immediately afterwards returns `False`. Only `Danger! Car is very close, stop immediately` was spoken.
- **Effect:** For 8 s after any danger alert, a second very close vehicle or person, in a different direction, gets only the ordinary phrase ("Warning, bus, on your right"), which is subject to its own 4 s per-key cooldown. It does not get "stop immediately".
- **Suggested fix:** Key the cooldown by `(label, direction)`, with a short global minimum gap (about 1 s) so warnings don't overlap.

## BUG-005 — The `verify_pi.sh` speaker test cannot fail (P1, CONFIRMED BUG by code reading; NOT TESTED on Pi)

- **Files:** `scripts/deploy/verify_pi.sh:78` runs `python -m basira.speech.voice --say "Basira audio test"`. `src/basira/speech/voice.py:417-436` (`main`) always returns exit status 0. It prints `engine.status()` but never checks `failed_count` or `audio_output_ok`.
- **Also:** On the real Pi, PipeWire's default sink is **"Dummy Output"** (`pi_preinstall.txt`, `wpctl status`). Pygame opens it successfully, so even a stricter check of the playback result would pass while nothing is audible.
- **Effect:** P-07 ("speaker plays a sentence") would show PASS on a Pi with no speaker. That is exactly the Pi's current state.
- **Suggested fix:** Make `voice --say` exit non-zero when `failed_count > 0` or `audio_output_ok` is false. In `verify_pi.sh`, also fail when `wpctl status` / `pactl get-default-sink` names a dummy or null sink, and ask the operator to confirm that they heard the sentence.

## BUG-006 — `setup_pi.sh` runs `apt-get install -y` with no simulation or removal guard (P1, DEPLOYMENT RISK)

- **File:** `scripts/deploy/setup_pi.sh:105-114`.
  ```bash
  sudo apt-get update -qq
  sudo apt-get install -y --no-install-recommends --no-upgrade $MISSING
  ```
- **Root cause:** `--no-upgrade` stops only the *named* packages from being upgraded. It does not stop apt from upgrading **dependencies** to satisfy a versioned dependency, and it does not stop **removals**. With `-y`, apt goes ahead with any removal that isn't an essential package. `apt-get update` runs first, so the read-only simulation in `pi_preinstall_checks.sh` (run on 2026-11-07: `0 upgraded, 6 newly installed, 0 to remove`) may no longer describe what will happen.
- **Current evidence:** On 2026-11-07 the Pi was missing only `espeak-ng` and `sqlite3`, and the simulation showed no upgrades or removals. Today's risk is low, but the script does not enforce it.
- **Suggested fix:** Run `apt-get -s install …` first and parse it. Abort when any `Remv` line appears, or any `Inst` of a package that is already installed (an upgrade). Add `--no-remove`. Print the simulation and require `--yes-apt` before the real install.

## BUG-007 — `run_pi_validation.sh` hides test failures (P2, DEPLOYMENT RISK)

- **File:** `scripts/deploy/run_pi_validation.sh:31` `… pytest … | tee "$OUT/pytest.txt" || true`, and line 56 `vcgencmd get_throttled | tee … || true`.
- **Effect:** The script ends with "Done" and exit status 0 even when tests fail on the Pi. Results are trustworthy only if someone reads `pytest.txt`.
- **Suggested fix:** Capture `${PIPESTATUS[0]}`, continue, then print a final PASS/FAIL table and exit non-zero on any failure.

## BUG-008 — The `verify_pi.sh` camera-detected check passes on any colon (P2, SUSPECTED, NOT TESTED)

- **File:** `scripts/deploy/verify_pi.sh:55-56` runs `rpicam-hello --list-cameras >… 2>&1` and then `grep -q ":"`.
- **Root cause:** stderr is merged into the file. libcamera's log lines (`[0:00:00.123] [pid] INFO …`) contain colons, so the check can pass when no camera is listed. The later `camera_check.py` step does capture real frames, which limits the damage.
- **Suggested fix:** Match the camera line instead: `grep -Eq '^[[:space:]]*[0-9]+ : [a-z0-9]+'`.

## BUG-009 — The API listens only on the Pi itself, so the phone cannot connect (P2, CONFIRMED BUG)

- **Files:** `src/basira/config.py:309` defaults `API_HOST` to `"127.0.0.1"`. `config/profiles/pi.env:11` enables the API but does not set a host. In `.env.example:45`, `#BASIRA_API_HOST=0.0.0.0` is commented out. `setup_pi.sh:177-182` writes a token but no host.
- **Effect:** After a standard install, the mobile app gets "Cannot reach the glasses". `verify_pi.sh:109` checks only `http://127.0.0.1`, so it passes anyway.
- **Suggested fix:** Have `setup_pi.sh` ask for, or set, the bind address (the Wi-Fi interface IP rather than `0.0.0.0`). Have `verify_pi.sh` test the LAN address.

## BUG-010 — After a language change at runtime, every Arabic alert is synthesised again (P2, CONFIRMED BUG by code reading)

- **Files:** `src/basira/speech/voice.py:65-66` computes `_cacheable` once at `start()` from `Config.LANGUAGE`. Lines 219-222 add Arabic phrases only when `LANGUAGE != "en"`. Line 316 (`cacheable = …`) and lines 369-373 delete the file after playing when it is not cacheable. `controller.py:43-46` / `POST /settings` / the mobile Voice button switch `Config.LANGUAGE` at runtime. Core and full default to `en` (`config.py:152` with `LOW_LATENCY=True`).
- **Effect:** After the user switches to Arabic or Both, every Arabic alert, danger alerts included, is synthesised by Piper on demand and then deleted. On the Pi that adds synthesis time (unmeasured) before each warning. The setting is also lost on restart.
- **Suggested fix:** Rebuild `_cacheable` and prewarm in the background when the language changes. Persist settings under `~/basira/data`.

## BUG-011 — Cache-miss speech synthesis blocks the voice thread (P2, CONFIRMED BUG)

- **Files:** `voice.py:379-394` (`_run`), `voice.py:310-326` (`_audio_file` synthesises synchronously), `tts.py:85-87` (espeak timeout 15 s), `tts.py:61-68` (Piper).
- **Root cause:** The interrupt event (`voice.py:330-336`) stops *playback* only. While the single voice thread synthesises a long OCR line or an uncached phrase, a new `danger` item waits. Its TTL is 5 s (`config.py:148`), after which it is dropped.
- **Effect:** On the Pi, a danger warning can be delayed by the length of an OCR synthesis. Not measured.
- **Suggested fix:** Synthesise in a separate worker, keep the playback thread free, and guarantee that every danger phrase is prewarmed.

## BUG-012 — A recognised face suppresses the whole "person" alert for 30 s (P2, CONFIRMED BUG)

- **File:** `src/basira/perception/detector.py:551-556`.
  ```python
  face_recent = bool(name_en) and (now - self._last_face_spoken.get(name_en, 0) < Config.FACE_ANNOUNCEMENT_COOLDOWN)
  if not face_recent:
      self._say(...)
  ```
- **Effect:** For 30 s (`config.py:185`) after "Ahmed is ahead of you", that person is never announced as an obstacle, whatever their direction. The danger-zone path at lines 524-525 still works. Identities are also keyed by `label_direction` (line 533), so two people in the same third of the frame can share a name for up to `FACE_IDENTITY_TTL` = 3 s.
- **Suggested fix:** Suppress only the *name*, not the obstacle announcement.

## BUG-013 — Close medium-priority obstacles never get a danger alert (P2, CONFIRMED BUG, design defect)

- **File:** `detector.py:380`: `if ratio >= Config.DANGER_ZONE_RATIO and priority in ("danger", "high")`.
- **Effect:** A chair, table, bed, bench, fire hydrant or sports ball filling 30%+ of the frame (a trip hazard) gets only "Chair, ahead", with a 12-20 s per-key cooldown (`config.py:243-266`). FR-04 says "a detected object", not "a vehicle or person".
- **Suggested fix:** Use a danger-zone rule for every class, with a per-class area threshold.

## BUG-014 — The API can silence most detections by raising confidence to 0.95 (P2, CONFIRMED BUG)

- **Files:** `controller.py:51-53` clamps to `[0.20, 0.95]`. `api/server.py:136-137`. Display keys `+`/`-` at `display.py:68-71`.
- **Effect:** One API call (or repeated `+` presses) raises the threshold to 0.95. The detector then misses almost every object (the threshold was chosen at 0.40 in `config.py:101-103`), and nothing tells the user. The setting is not persisted, so a restart silently restores 0.40.
- **Suggested fix:** Clamp to about `[0.30, 0.60]`, announce the change by voice, and persist it.

## BUG-015 — `deploy_pi.sh` starts the new release with no health gate or automatic rollback (P2, DEPLOYMENT RISK)

- **File:** `scripts/deploy/deploy_pi.sh:142-150`. It stops the service, swaps `app.previous`, and starts the service again if it was running. `rm -rf ~/basira/app.previous` at line 146 deletes the earlier previous copy (a tar backup was made at lines 75-91).
- **Effect:** A release whose dependencies changed starts on the old venv. A failing release stays active until someone notices.
- **Suggested fix:** Run `verify_pi.sh --no-audio` before restarting. If the service is not `active` with a `/health` answer within N seconds, restore `app.previous`.

## BUG-016 — A scene-summary request is silently lost while frames are stale (P2, CONFIRMED BUG)

- **Files:** `detector.py:146-147` and `detector.py:606-608`. The summary is spoken only when `alerts_allowed`. While the camera is down, `_process_frame` is never reached (`detector.py:431-437`).
- **Effect:** The user presses Summary and hears nothing until frames return. The request then fires late, possibly much later. `controller.py:97-102` also falls back to it.
- **Suggested fix:** Answer at once with the camera state, and expire requests older than about 3 s.

## BUG-017 — Cooldowns and TTLs use the wall clock (P3, CONFIRMED BUG)

- **Files:** `detector.py:378, 439, 487` (`time.time()`), `voice.py:146, 160, 386` (TTL), `sos.py:269` (cooldown).
- **Effect:** An NTP or RTC correction backwards makes `now - last` negative, which suppresses alerts until the clock catches up. A forward jump expires every queued alert at once.
- **Fix:** Use `time.monotonic()` for every interval. Keep `time.time()` only for stored timestamps.

## BUG-018 — Colour feature says "It's unknown" (P3, CONFIRMED BUG)

- **Files:** `perception/color_detector.py:39-41, 53` returns `("unknown", "غير محدد")`. `detector.py:529-530` treats that as a colour, and lines 560-561 speak it.
- **Fix:** Return `(None, None)` when no range matches. (Colour is off in both editions.)

## BUG-019 — `vcgencmd` subprocess runs inside the detection loop (P3, CONFIRMED BUG)

- **Files:** `detector.py:441` calls `thermal_state()` on every new frame. `utils/performance_monitor.py:206-216, 218-227` refreshes at most every 2 s, which runs `vcgencmd get_throttled` (`performance_monitor.py:68-74`, timeout 1 s) on the detector thread.
- **Effect:** About every 2 s, a fork/exec (and up to a 1 s block) on the real-time thread. Cost on the Pi: not measured.
- **Fix:** Sample in a separate low-priority thread and let the detector read a cached value.

## BUG-020 — OCR deskew uses the old `minAreaRect` angle convention (P3, SUSPECTED)

- **File:** `perception/ocr_reader.py:49-60`. `angle = 90 + angle if angle < -45 else angle` assumes OpenCV < 4.5.1, where the angle was in [-90, 0). From OpenCV 4.5.1 (4.13 is pinned) the angle is in (0, 90]. A slight clockwise skew then reports about 87° and is never corrected; only counter-clockwise skew is.
- **Fix:** Normalise the angle into (-45, 45]. Add a rotated-text test.

## BUG-021 — EasyOCR may try to download models on an offline Pi (P3, SUSPECTED)

- **File:** `ocr_reader.py:38-40`. `easyocr.Reader(...)` is called without `download_enabled=False`. If a file is missing or corrupt, EasyOCR tries the network, and the request hangs until it times out. `verify_pi.sh:84-87` checks only `arabic.pth`, not `craft_mlt_25k.pth` or `english_g2.pth`.
- **Fix:** Pass `download_enabled=False`. Check that every required model file exists.

## BUG-022 — A negative `Content-Length` blocks an API handler (P3, CONFIRMED BUG)

- **File:** `api/server.py:67-77`. `int("-5")` gives `-5`, which passes both `> MAX_BODY_BYTES` and `== 0`. Then `self.rfile.read(-5)` reads until the client closes the connection.
- **Effect:** An authenticated client can tie up handler threads.
- **Fix:** Reject `length < 0` with 400. Set a socket timeout on the server.

## BUG-023 — Face-database reload races with recognition (P3, CONFIRMED BUG)

- **Files:** `face_recognizer.py:62-75` rebuilds `self._people` in place (`= []`, then appends). It is called from the API thread (`api/server.py:184` via `detector.reload_faces`) while `recognise()` (`face_recognizer.py:138`) iterates the list on the face-pool thread.
- **Effect:** A recognition during a reload can see an empty or partial list and miss a match. No crash.
- **Fix:** Build a new list and assign it in one step.

## BUG-024 — `_run_exclusive` is not atomic (P3, CONFIRMED BUG)

- **File:** `controller.py:56-69`. The check-then-set of `self._busy` is unguarded across API threads, so two simultaneous requests can both pass. The single-worker pool still serialises the tasks, so the effect is a queued second OCR rather than parallel work.
- **Fix:** Use a `threading.Lock` with `acquire(blocking=False)`.

## BUG-025 — Two `verify_pi.sh` checks cannot fail (P3, CONFIRMED BUG)

- **Files:**
  - `verify_pi.sh:74-76` "Offline speech (Arabic)". `EspeakEngine.available()` returns `True` for any language (`tts.py:78-79`), so the check passes without the Piper Arabic voice.
  - `verify_pi.sh:102-104` "SOS is in the intended mode" only prints a value.
- **Fix:** Check the Piper Arabic `.onnx` file. Compare the SOS mode with the expected mode for the profile.

## BUG-026 — `install_release.sh` ignores a failed SQLite backup integrity check (P3, CONFIRMED BUG)

- **File:** `scripts/deploy/install_release.sh:190-193`. If `PRAGMA integrity_check` is not `ok`, nothing is printed and the install continues.
- **Fix:** Warn loudly or stop.

## BUG-027 — `frames_dropped` counts frames skipped on purpose (P3, CONFIRMED BUG)

- **File:** `performance_monitor.py:184-185`. Frames skipped by `INFERENCE_INTERVAL` count as drops. The desktop run below reports 1,275 "dropped" of 1,704, all of them intentional.
- **Fix:** Report `frames_skipped_by_design` and `frames_lost` separately.

## BUG-028 — Dead code and labels the model can never produce (P3, CONFIRMED BUG)

- `perception/emotion_detector.py:25-27` loads a Haar cascade at import time that is never used.
- `speech/voice.py:148-149` `say_en_only` has no callers.
- `config.py:240` `motorbike` duplicates `motorcycle`. Lines 245 and 260 (`door`, `stairs`) are not COCO classes, so YOLO11n can never produce them. This is reported at startup (`detector.py:192-196`) and acknowledged in `README.md:102-104`, but the phrases are still prewarmed.
- `inference/detection.py:21` `track_id` is always `None`: there is no tracking.

## BUG-029 — Mobile: no confirmation for face deletion; SOS uses the default long press (P3, CONFIRMED BUG)

- `mobile/App.js:278-284`: "Remove" permanently deletes a person's biometric enrolment with one tap and no confirmation.
- `mobile/App.js:224`: `onLongPress` uses React Native's default delay (about 500 ms). There is no countdown and no cancel affordance in the UI. `sosCancel` exists in `src/api.js:80` but is never used.

---

## Environment issues (not application defects)

| ID | Where | Finding | Effect on this audit |
|---|---|---|---|
| ENV-01 | Windows dev PC | **Windows Application Control (WDAC / Smart App Control) blocks `ai_edge_litert\_pywrap_litert_interpreter_wrapper` DLL**: `ImportError: DLL load failed … An Application Control policy has blocked this file.` | Causes the single failing test `tests/test_distance_and_depth.py::test_onnx_and_tflite_give_the_same_map`. The code falls back to ONNX correctly (`depth_estimator.py:97-105`), so the test's assertion that the TFLite backend is used fails. **Not a BASIRA bug.** The test uses `pytest.importorskip("ai_edge_litert")`, which imports only the package, not the blocked DLL, so it does not skip. |
| ENV-02 | Windows dev PC | The same policy once blocked `torch\lib\caffe2_nvrtc.dll` on `import torch`. It succeeded on later attempts (intermittent, probably while a reputation scan was running). | It did not affect the final test run |
| ENV-03 | Windows dev PC | MAX_PATH (260 chars): the first run used a long temp directory, which made 3 `install_release` tests fail with `FileNotFoundError`. The failing path was exactly 260 characters. | Re-run with a short `--basetemp`: **3 passed**. Not a code defect |
| ENV-04 | Raspberry Pi | **No audio output device.** Only `vc4hdmi0/1` exist, both HDMI connectors are disconnected, and the PipeWire default sink is "Dummy Output" (`pi_preinstall.txt` §5) | No spoken alert can currently be heard on the Pi |
| ENV-05 | Raspberry Pi | No capture device (`arecord -l` is empty) | No microphone, so voice input could not run even if it were implemented |
| ENV-06 | Raspberry Pi | Time zone `Asia/Dushanbe` (UTC+5), not Egypt | SOS messages would carry a local time 3 h off (`sos.py:285-286`) |
| ENV-07 | Raspberry Pi | `~/yolo/venv` has pip torch 2.15.0+cpu with torchvision 0.29.2, and `torchvision::nms` fails. `~/yolo/venv-fixed` and the Debian torch 2.6.0 / torchvision 0.21.0 work | Not BASIRA's environment. It must be preserved, and it shows why `check_torch.py` is needed |
