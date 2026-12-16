# BASIRA Phase 2: Progress Report

Date: 2026-12-16. Branch `basira-mobile-ocr`. Deployed release on the Pi: `74fb463` (unchanged).
Nothing was deployed, pushed or merged; the Pi was not touched; no paid API call was made; no real
Telegram message was sent.

> **Phase 3 review corrections (2026-12-16).** Found and fixed in the Phase 2 code before it was
> committed. The SOS database migration set `user_version=2`, which both deployed releases refuse
> at startup, so a rollback would have stopped the glasses from starting; the schema-2 tables
> are now detected by presence, and `user_version` stays 1 (verified with the real 74fb463 and
> dac0ed0 code). The retry window used wall-clock time, which jumps at NTP sync on the Pi; it is
> now counted in attempts. Follow-up messages gave up after the fast attempts. A second
> false-alarm tap sent a second message. SOS speech state was not thread-safe. On the phone, the
> location permission dialog could first appear during an emergency, a rejected token dropped a
> queued press, and queue writes could race. The intermittent OCR test was a race in the test
> (reproduced 3/3 with a widened gap), fixed without weakening its assertions. `expo-location`
> is now installed. Details: `BASIRA_PHASE3_REPORT.md`.

Every statement is in one of four kinds, marked in the section titles:
**[implemented]** code written and tested on the dev PC; **[measured]** numbers produced by a
script in this repository on stated data; **[proposed]** reasoning or plans, not measured;
**[needs hardware]** can only be settled on the Pi, the glasses or a phone.

---

## 1. Task 1: final review of the Phase 1 changes [implemented]

Issues found in review and fixed before committing:

| Area | Finding | Fix |
|---|---|---|
| Face identity | The ambiguity margin compared the best match with the second-best *template*, which could be the same person enrolled twice, so a well-enrolled person was reported ambiguous | Margin taken against the best *different* person (`face_recognizer.py`); tests for same-person duplicates, two close people (AMBIGUOUS), below threshold (UNKNOWN), small face (NO_FACE) |
| Face identity | Track reassignment gap was hard-coded | `BASIRA_FACE_REASSIGN_GAP` (0.5 s), validated `INFERENCE_INTERVAL < gap ≤ 1.0` |
| Depth | Failure counters updated outside `_depth_lock` | Moved under the lock |
| Depth | A stale map did not break the run of confirming maps, so two fresh maps around a stale one still confirmed an obstacle | Stale map resets `_obstacle_hits`; test added |
| OCR speech | English-only mode dropped non-English lines silently | Spoken notice after the text: "Some text that is not in English was not read. It is shown in the Basira app" (EN/AR); both EasyOCR and cloud paths |
| Distance | `basira-full` left `DISTANCE_MODE` at the code default `auto` | `BASIRA_DISTANCE_MODE=off` in the profile |
| Calibration | One-time warning when a calibration has no recorded model (accepted for backward compatibility); docs corrected: the old calibration is rejected because it failed validation, not because it lacks a model | Doc + warning |
| Tests | A mobile OCR test had an escape hatch that let it pass either way | Replaced by deterministic cloud-path and EasyOCR-path tests |

Checked and confirmed without change: long OCR text is cut at word boundaries with a spoken
"incomplete" notice, and the full text is kept in the job and shown in the app on both paths;
the clothing skin guard uses consistently filtered arrays; old calibration files still load;
the face default test now asserts face recognition **off** in `basira-full`, matching the actual
profile (`FACE_RECOGNITION=False`).

Effective `basira-full` configuration (verified by loading it): face off, clothing off (method
`lab`), depth off, depth metric fusion off, distance mode off, SOS dry run on, OCR `pi_easyocr`.

`git diff --check`: clean for the committed paths. Untracked/unrelated files left alone:
`tbasira-full-5942642` (stray file, neither deleted nor committed), `mobile/package.json` and
`mobile/package-lock.json` (your Expo changes), `basira-core.env` line endings.

## 2. Task 2: commits [implemented]

| Commit | Message |
|---|---|
| `449a838` | fix: associate face recognition identities with tracked persons |
| `4c89e97` | fix: reject stale and misaligned depth results |
| `bebd361` | fix: improve multilingual OCR speech handling |
| `e10faff` | feat: improve experimental clothing colour recognition |
| `9876f41` | fix: strengthen distance calibration and metadata validation |
| `dac0ed0` | docs: document Phase 1 implementation and validation results |

Tests are in the same commit as their code. Staged by explicit path and blob (no `git add .`).
Not pushed, not merged.

**Per-commit test runs [measured]** (each commit checked out in a temporary worktree; the tests
touched by Phase 1): every commit passes except the same 3 tests, which need the `models/`
folder inside the checkout (it is not in git): `test_this_repository_has_every_mandatory_model[core]`,
`[full]`, `test_this_checkout_checks_every_edition`. At `449a838` a first run showed a 4th failure
that did not reproduce on a rerun (3 failed, 470 passed): treat it as one intermittent failure
whose name was not captured.

## 3. Task 3: release `basira-full-dac0ed0` [implemented, measured; deployment needs hardware]

| Item | Value |
|---|---|
| Archive | `dist/basira-full-dac0ed0.tar.gz` (520,031,596 bytes) |
| SHA-256 | `e3fb50050b5406df212f546650d061d87cf3f5ea45ff1dd7481ab407dd9ee21b` |
| Also | `dist/basira-full-dac0ed0.tar.gz.sha256`, `dist/basira-full-dac0ed0.manifest.json` |
| Source | commit `dac0ed08f1e61523d1f305cdc3c73034700ed671`, built 2026-12-16T18:09:22Z, `RELEASE`: `source_revision=dac0ed0` |
| Contents | 168 app files + 20 model files; every hash matches the manifest; embedded manifest identical to the outer one; no unlisted files |
| Flags in the packaged profile | face, depth, depth fusion, clothing, currency, emotion, colour, VLM, cloud TTS: false; `DISTANCE_MODE=off`; `SOS_DRY_RUN=true` |
| Dependencies | no change to requirements, `pyproject.toml`, deployment scripts since `74fb463`; new imports are standard library or existing modules: **no new Pi package** |
| Packaged tests (extracted archive, dev PC) | 1153 passed, 1 failed, 40 skipped. The failure is `test_this_repository_has_every_mandatory_model[full]`, which expects the installed layout (`app/models` → `~/basira/models`); skips are absent optional assets (yolo11n.pt not shipped, Node/mobile, cloud venv, MiDaS ONNX, NCNN on Windows) |
| Previous release | `dist/basira-full-74fb463.*` untouched (SHA-256 still `2a26558005f65123b7ffe9bb53e1ba1eb65150ec8c7f6e30c7fb8ed388840d76`), `dist/release*` untouched |

This release contains **only** the reviewed Phase 1 commits. The Phase 2 work in sections 4-9 is
uncommitted and is **not** in it. Camera orientation, preview, audio, pairing, recording and
detection code paths are unchanged from `74fb463` except as listed in §1.

`~/basira/.env` on the Pi overrides the profile: check it does not set
`BASIRA_FACE_RECOGNITION=true`, `BASIRA_DISTANCE_MODE`, `BASIRA_DEPTH_ENABLED=true`,
`BASIRA_CLOTHING_COLOR_ENABLED=true` or `BASIRA_SOS_DRY_RUN=false` before starting.

### 3.1 Commands (you run them; nothing runs automatically)

Windows CMD, development PC:

```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\dist"
certutil -hashfile basira-full-dac0ed0.tar.gz SHA256
type basira-full-dac0ed0.tar.gz.sha256
scp basira-full-dac0ed0.tar.gz basira-full-dac0ed0.tar.gz.sha256 basira-full-dac0ed0.manifest.json <pi-user>@<pi-ip>:~/
```

The `certutil` hash must equal `e3fb50050b5406df212f546650d061d87cf3f5ea45ff1dd7481ab407dd9ee21b`.

Raspberry Pi: integrity, extract, preflight (changes nothing installed):

```bash
cd ~
sha256sum -c basira-full-dac0ed0.tar.gz.sha256            # must print: OK
mkdir -p ~/releases
tar -xzf basira-full-dac0ed0.tar.gz -C ~/releases
bash ~/releases/basira-full-dac0ed0/app/scripts/deploy/install_release.sh --check
grep -E '^BASIRA_(FACE_RECOGNITION|DISTANCE_MODE|DEPTH_ENABLED|CLOTHING_COLOR_ENABLED|SOS_DRY_RUN)=' ~/basira/.env
cat ~/basira/app/RELEASE                                  # expect source_revision=74fb463
```

Install (the installer backs up the current app first and never deletes):

```bash
sudo systemctl stop basira
bash ~/releases/basira-full-dac0ed0/app/scripts/deploy/install_release.sh --install
cat ~/basira/app/RELEASE                                  # source_revision=dac0ed0
cd ~/basira/app
bash scripts/deploy/verify_pi.sh
bash ~/basira/release-tool.sh --list-backups             # the 74fb463 backup must be listed
```

Hardware verification (service stopped):

```bash
cd ~/basira/app
~/basira/venv/bin/python -m pytest -q
~/basira/venv/bin/python -m pytest -q -m hardware tests/test_camera_adapters.py      # CSI camera
```

On the Pi the NCNN tests that fail on Windows (App Control) must pass.

Manual start (foreground, for watching the log), then stop with Ctrl+C:

```bash
cd ~/basira/app
~/basira/venv/bin/python -m basira 2>&1 | tee ~/basira-dac0ed0-$(date +%Y%m%d-%H%M).log
```

Service start with the health gate (rolls back automatically if unhealthy):

```bash
bash ~/basira/release-tool.sh --start
journalctl -u basira -n 50 --no-pager
```

Pairing the phone:

```bash
bash ~/basira/app/scripts/deploy/pair_phone.sh
```

Checks after start: camera image upright in the app preview, speech audible, phone pairs,
recording works, detections appear, `/status` shows SOS dry run.

Rollback:

```bash
bash ~/basira/release-tool.sh --list-backups
bash ~/basira/release-tool.sh --rollback                 # newest backup = 74fb463
cat ~/basira/app/RELEASE                                 # source_revision=74fb463
```

No database schema changes in `dac0ed0`, so rollback needs no data step.

## 4. Task 4: real Cloud OCR test, prepared [implemented; paid run is yours]

Guide: `audit_reports/BASIRA_CLOUD_OCR_REAL_TEST.md` (CMD steps for environment check, key entry
at a hidden prompt, HTTPS start, health check, mobile configuration, first request, token log,
cost calculation).

Model check against OpenAI's documentation (read 2026-12-16): `gpt-6-luna` is listed, accepts
image input, supports the Responses API and structured outputs. Price (Standard, prompt under
272K tokens): **$0.10 / 1M input, $0.01 cached, $0.50 / 1M output**. The image token multiplier is
not listed for this model, so image cost is an estimate from patch counts (32 px patches). The
backend sends `reasoning.effort: "none"` explicitly, because the default (medium) would bill
reasoning tokens as output.

**Expected cost, stated before any call [proposed]:** about $0.0011-0.0018 per reading of three
photos; 10 readings ≈ **$0.011-0.018**, well inside the $0.10 limit. Safeguards: OpenAI project
budget $0.10; backend `OCR_RATE_PER_DAY=10`, `OCR_RATE_PER_MINUTE=3`, `OPENAI_MAX_RETRIES=0`;
stop if reading 1 costs more than $0.005.

New tooling: `run_local.py --log-file` (token counts and timings only, never text or key);
`cloud/ocr_backend/scripts/usage_cost.py` (sums tokens from the log and prices them; notes that
failed calls may still be billed); 2 tests. Corpus sheets extended to the 8 kinds you listed
(mixed EN/AR, numbers and prices, unreadable added; blank exists). Backend suite: 84 passed.

**Not done: any paid request.** The architecture is unchanged (three photos → Pi → phone →
authenticated HTTPS backend → OpenAI → Pi → Piper).

## 5. Task 5: SOS [implemented; real delivery needs your approval and hardware]

### 5.1 Glasses side (Python)

| Requirement | Implementation |
|---|---|
| Contacts | `sos_contacts` table; API `GET/POST/DELETE /sos/contacts`, enable/disable, test message, "mark tested" (verification is a human confirmation, never assumed); max 10; chat ids returned masked (last 4 digits) |
| Fallback | No contacts saved → the chat id from `.env`, as before |
| Location | Fields `latitude, longitude, accuracy_m, location_at, location_source (last_known/fresh), location_status (available/permission_denied/no_fix/unavailable/not_requested)`; validated; a malformed location is **ignored and the alert still recorded** (deliberate behaviour change; test renamed) |
| Location never blocks | The alert is stored and sent with whatever is known; `POST /sos/<id>/location` adds a fresh fix later (sent as a follow-up to recipients who already accepted) |
| Offline persistence | SQLite (schema v2, additive migration from v1; v1 events keep working) |
| Retries | Fast attempts then a slow tail until `SOS_RETRY_WINDOW` (30 min) at `SOS_RETRY_TAIL_INTERVAL` (60 s); all configurable |
| Restart recovery | Interrupted sends marked "may have been sent"; a resend is labelled **POSSIBLE REPEAT** |
| Duplicate prevention | Request-id idempotency (phone retries join the same alert); a recipient that accepted is never sent the alert again; cooldown for the button |
| Cancellation | Only before any recipient accepted. After that the API refuses (409, with the reason) and offers a **false alarm** message (needs `{"confirm": true}`), sent to every recipient that accepted **or may have received it** (unknown delivery) |
| Delivery status | Per-recipient deliveries; event status derived from them ("accepted for 1 of 2") |
| Provider vs recipient | **Accepted** = Telegram took the message. **Acknowledged** = the contact replied `ACK <code>` (polled via `getUpdates`). Separate counts; never merged |
| Speech (EN/AR) | Sent ("Emergency alert sent to Telegram. Delivery to your contact's phone is not confirmed"), acknowledged, unknown, failed (adds "Call for help another way"), cancelled, still trying every 5 min; each once; danger/mute rules respected |
| Dry run | Default; transport is `None`, everything is recorded as `dry_run`; a test tripwire fails any test that reaches the real Telegram API |

Tests [measured]: `tests/test_sos_contacts.py` 31 passed; with `test_sos.py` and `test_api.py`,
142 passed.

### 5.2 Phone side (React Native)

| Requirement | Implementation |
|---|---|
| Location permission and fix | `mobile/src/sos.js`: permission, last-known fix (≤ 2 min old) within 1.5 s, then the alert goes out; a fresh fix (≤ 10 s) follows via `/sos/<id>/location`. Denied / no fix / module missing are sent as statuses, never block |
| Offline queue | Press is written to SecureStore **before** sending, with its request id; resent when the glasses answer; a press older than 30 min is reported as not sent (never sent hours late silently); a late resend says how late; max 5 entries |
| Honest wording | "Accepted by Telegram for 1 of 2 contacts. No one has replied yet" vs "1 of 2 contact(s) replied"; location line ("Location sent within about 15 m" / "Location was not sent: permission is off") |
| Follow-up | The app keeps polling an accepted alert up to 30 min for a contact's reply |
| History | Full wording per row; Cancel while possible; False alarm with a confirmation dialog |
| Contacts screen | `mobile/src/SosContactsPanel.js`: add (chat id checked), enable/disable, test, mark tested, remove (confirmation); says when alerts would reach nobody |

Tests [measured]: `mobile/tests/sos.test.mjs` 23 passed; whole mobile suite 137 passed
(`node --test` on all test files).

**Your action needed:** `expo-location` is not installed, and installing it changes
`package.json`/`package-lock.json`, which hold your uncommitted Expo changes, so I did not do it.
Without it the app sends `location_status: "unavailable"` (the SOS still works). To enable:
`cd mobile && npx expo install expo-location`, and add `tests/sos.test.mjs` to the `test` script.

[needs hardware] Not verified: a real Telegram send and `ACK` reply (needs `SOS_DRY_RUN=false`,
your approval, a test contact); phone GPS fix times; SecureStore persistence across a real app
kill; the glasses' GPIO button path on the Pi.

## 6. Task 6: clothing colour [measured on synthetic only; real data needed]

Status: **off**; the 90 % macro-precision gate is **not met and not measurable yet**: no
real, colour-labelled frames exist.

Existing evidence [measured, synthetic, Phase 1]: precision of spoken colours 0.578 (hsv) vs 0.623
(lab) at share 0.55; 0.599 / 0.682 at share 0.85 with claim rates 0.345 / 0.505; 2.64 ms vs
0.62 ms per person on the dev PC.

New [implemented]: `scripts/evaluation/evaluate_clothing_real.py` scores both methods on
**human-labelled real frames**: macro precision (classes with too few claims are listed, not
averaged in), per-class precision and recall, **claim rate next to precision** (so silence on
hard cases cannot pass the gate unnoticed), unknown/patterned rejection, confusion matrix,
time per person; held-out sessions via `--report-sessions`. 6 tests on its arithmetic
(`tests/test_clothing_real_eval.py`). No accuracy claim comes from those tests.

Dataset plan [proposed]: frames from the glasses (`field_dataset.py extract`), consenting people,
≥ 3 sessions (indoor LED, warm, outdoor), ≥ 30 labelled regions per colour in the held-out
sessions, plus patterned and unknown regions. Labelled by a person into the CSV format in the
script's docstring.

Research directions, not implemented [proposed]:

| Technique | What it fixes | Pi cost (**estimate**, unmeasured) |
|---|---|---|
| Pose keypoints (YOLO11n-pose) for garment regions | regions follow the torso and hips instead of fixed box fractions; detects cut-off and turned bodies | a second YOLO-n pass per frame, so on demand only, not every frame |
| Person segmentation mask (YOLO11n-seg) | excludes background pixels inside the box | similar to pose; same model family as the detector, NCNN export path proven |
| Skin exclusion in YCrCb (already for the lower region) | bare arms and legs | negligible |
| Illuminant correction + LAB (already the `lab` method) | colour casts | 2.6 ms/person (dev PC) |
| Temporal consistency (already `ClothingColorTracker`, 3 of 4 samples) | single odd frames | negligible |
| Confidence-based unknown | share and margin thresholds; chosen on tuning sessions only | negligible |

Comparison with the original method on real frames and Pi CPU/latency: **[needs hardware]**.

## 7. Task 7: Egyptian currency [dataset preparation only]

Plan (unchanged gates): `audit_reports/BASIRA_CURRENCY_TRAINING_PLAN.md`.

Public dataset inventory [proposed, licences unverified]: all candidates found are Roboflow
Universe projects. Roboflow refused automated reading (HTTP 403), so the licence, image count and
image source of each must be checked by you in a browser before approval. Search listings
reported:

| Project | Listed licence (search listing) | Notes from listing |
|---|---|---|
| currencydetection-sonun / egyptian-currency | CC BY 4.0 | 6 classes 5-200 EGP; no polymer classes |
| belal-safy-graduation-project / new-egyptian-currency-4yuzo | CC BY 4.0 | 17 classes, labels distinguish new/old designs |
| grdproject / eg-currency-yce16 | CC BY 4.0 | 14 classes incl. "10 pound new", "20-pounds-new" |
| future-27go9 / egyptian-money-detection-project | Public Domain | contents not seen |
| graduation-project-0cnim / egycurrency-detectron | not seen | 15 classes incl. "10 pound new" |
| customyolo / egypt-banknote-b3jlr | not seen | about 2,400 images (listing) |
| projects-vwp0e / egyptian-currency-qsa5o | not seen | classes 1-5-10-10New-20-20New-50-100-200 |

No Kaggle or Hugging Face Egyptian banknote dataset was found by search. Risks of all of these:
unknown photo origin (possibly web-scraped), near-duplicate augmented copies (`.rf.<hash>`, the
same leak ROD had), detection boxes rather than crops. Per the plan they may be used for
**training only**, never validation or test. The glasses test set must be own photographs.

Class distribution: **no data on disk**, so there is no distribution to report. The inventory
command prints it as soon as images exist.

New [implemented]:
* `scripts/models/prepare_currency_dataset.py`: `--inventory` prints per-class counts, physical
  notes, sessions, and every gap against the plan's minima; the build refuses public sources
  without a licence row in `SOURCES.csv`, keeps public images in train only, groups own photos
  by physical note and session plus near-duplicate pixels, fails if any near-duplicate straddles
  splits, never overwrites an output, writes a manifest with SHA-256 per file. 5 tests on tiny
  generated images (`tests/test_currency_dataset.py`).
* `scripts/models/train_currency.py` (prepared, **not run**): YOLO11n-cls 224 px for the RTX 5060
  (dev PC has torch 2.12.1+cu130, CUDA available, Ultralytics 8.4.84), augmentations per plan
  (no hue shift, no mirror), never overwrites a model; `--calibrate` fits temperature scaling and
  tabulates confidence/margin rules on **validation only**, counting paper/polymer of the same
  value as the same spoken value. Test split untouched; NCNN export on the Pi.

Nothing downloaded, nothing trained.

## 8. Task 8: depth [measured on still photos; disabled]

Depth stays **off**. No safe-navigation claim.

New [measured]: `scripts/evaluation/evaluate_depth_ground_plane.py`, same 600 + 600 ROD images,
proxy labels and limits as Phase 1 (labels cover only ROD hazard classes, so precision is a
lower bound and false activation an upper bound; still phone photos, not head-mounted video).
Parameters tuned on val, reported once on test (174 positives, 426 negatives). Results file:
`benchmarks/results/depth_obstacles_rod/depth_ground_plane_rules.json`.

| Rule (test split) | Recall | Precision ≥ | False activation ≤ | False negatives | ms/map (dev PC) |
|---|---|---|---|---|---|
| Current runtime rule | 0.695 | 0.301 | 0.660 | 53 | — |
| Phase 1 floor-profile candidate | 0.155 | 0.360 | 0.113 | — | — |
| Ground-plane fit, target 0.10 | 0.172 | 0.390 | 0.110 | 144 | 1.6 |
| Ground-plane fit, target 0.20 | 0.293 | 0.370 | 0.204 | 123 | 1.7 |
| Ground-plane fit, target 0.30 | 0.414 | 0.391 | 0.263 | 102 | 1.6 |
| Vertical surface, target 0.20 | 0.161 | 0.248 | 0.200 | 146 | 1.7 |
| Vertical surface, target 0.30 | 0.299 | 0.304 | 0.279 | 122 | 1.8 |
| (vertical surface had no setting under 0.10 false activation on val) | | | | | |

Reading: modelling the ground is the best single-image rule so far, but it trades false alarms
for missed obstacles almost one for one, and precision stays under 0.40 with prevalence 0.29.
None is safe to ship. MiDaS cost itself on the Pi is unmeasured here (68 ms on the dev PC).

Not evaluated, because they need labelled head-mounted **walking video**, which does not exist
yet [proposed]: temporal consistency over several maps, tracking and motion compensation, corridor
segmentation of the floor, YOLO fusion (the COCO model has no ROD hazard classes; on video, a YOLO
box can gate depth to known objects). `field_dataset.py` and `evaluate_sequences.py` already define
the recording and event-labelling format for that.

Failure cases seen in the rules' design and numbers: walls and doors at the end of corridors
(wall rule), objects covering most of a row (row median rule), no visible floor (ground fit
returns nothing and the rule stays silent: a miss, not a false alarm).

## 9. Task 9: distance [procedure; nothing measured]

`audit_reports/BASIRA_DISTANCE_VALIDATION_PROCEDURE.md` [proposed]: session plan (tune on S1,
report on S2-S3), floor marks, exact `python -m basira.tools.calibrate` commands (spec and fit mode,
`--camera-height`), what evidence to copy off the Pi, the per-reading record, the gate. Monocular
methods without full bodies compared (face size, shoulder width, ground contact, class heights,
metric depth networks) and external sensors with wiring, software, CPU and integration
(multizone ToF recommended, as in the feasibility study). The feasibility study header now states
`DISTANCE_MODE=off`.

Key limit [measured geometry]: with a level camera at 1.6 m a whole person is only in view beyond
about 4.2 m, so person-height ranging cannot cover the walking range (0.5-3 m). No purchase, no
spoken metres.

## 10. Test totals

| Suite | Result |
|---|---|
| Python, full (dev PC, working tree incl. uncommitted Phase 2, before the clothing/currency/depth test files were added) | 1223 passed, 5 failed, 5 skipped |
| New Phase 2 Python tests added afterwards | SOS contacts 31, clothing evaluator 6, currency preparation 5: all passed |
| Mobile (`node --test`, 9 files) | 137 passed |
| Cloud OCR backend | 84 passed |
| Packaged release `dac0ed0` | 1153 passed, 1 failed (installed-layout test), 40 skipped |

Of the 5 Python failures, 4 are App Control blocking the NCNN DLL on the dev PC (policy, not
code; must pass on the Pi): `test_inference_integration.py::test_exported_model_matches_pytorch`
×3 and `test_model_manager.py::test_thread_settings_survive_ultralytics_reset`. The 5th,
`test_cloud_ocr.py::test_phone_that_disappears_times_out_with_one_announcement`, failed once
under full-suite load and passed 3 of 3 times alone and with its file (106 passed). It uses a
0.6 s timeout and touches no Phase 2 code: an intermittent timing test, reported, not fixed.

## 11. Uncommitted work (for your review; not in any commit or release)

Task 4: `cloud/ocr_backend/run_local.py`, `cloud/ocr_backend/scripts/usage_cost.py`,
`cloud/ocr_backend/tests/test_usage_cost.py`, `benchmarks/ocr_corpus/local_test/{manifest.json,test_sheets.html}`,
`audit_reports/BASIRA_CLOUD_OCR_REAL_TEST.md`.
Task 5: `src/basira/services/sos.py`, `src/basira/api/server.py`, `src/basira/config.py`,
`src/basira/control/controller.py`, `src/basira/speech/phrases.py`, `tests/test_sos.py`,
`tests/test_api.py`, `tests/test_sos_contacts.py`, `mobile/App.js`, `mobile/src/{api.js,status.js,sos.js,location.js,SosContactsPanel.js}`,
`mobile/tests/sos.test.mjs`.
Tasks 6-9: `scripts/evaluation/evaluate_clothing_real.py`, `tests/test_clothing_real_eval.py`,
`scripts/models/prepare_currency_dataset.py`, `scripts/models/train_currency.py`,
`tests/test_currency_dataset.py`, `scripts/evaluation/evaluate_depth_ground_plane.py`,
`benchmarks/results/depth_obstacles_rod/depth_ground_plane_rules.json`,
`audit_reports/BASIRA_DISTANCE_VALIDATION_PROCEDURE.md`, `audit_reports/BASIRA_DISTANCE_FEASIBILITY.md`,
this report.

## 12. Blockers

| Blocker | Who |
|---|---|
| Deploying `dac0ed0` and running the hardware checks | you, on the Pi |
| Paid Cloud OCR run (10 readings, ≈ $0.02) | you |
| `npx expo install expo-location` (changes your Expo files) | you |
| Real Telegram test with a contact, `SOS_DRY_RUN=false` | your approval |
| Colour-labelled real frames for clothing | recording + labelling |
| Approval of currency sources (licences checked in a browser) and own note photographs | you |
| Labelled head-mounted walking video for depth | recording + labelling |
| Distance: whole-body ranging impossible under 4.2 m; sensor purchase decision | geometry; you |
