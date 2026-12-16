# BASIRA Phase 3: hardware validation and feature completion

Branch `basira-mobile-ocr`, on top of the Phase 1 release dac0ed0. Nothing has been pushed, merged
or deployed. No paid API call and no real emergency notification has been sent. Claude has no
access to the Pi, the phone or real participants, so every hardware row below is a procedure
ready to run, not a result.

**Status words used throughout**

| Word | Meaning |
|---|---|
| implemented | code exists and its unit tests pass on the dev PC |
| simulated | exercised end to end with fakes (fake Telegram, fake glasses API, synthetic images) |
| hardware-tested | run on the Pi 5 / real phone (none of the Phase 3 work yet) |
| validated | met its acceptance criteria on real data (nothing new in Phase 3) |

## 1. Commits (dac0ed0..4d2ad0c)

| Commit | What |
|---|---|
| 21f0e22 | test: wait for the OCR timeout announcement instead of racing it |
| 59e6da1 | SOS on the glasses: contacts, per-recipient delivery, location, acknowledgements |
| 9b52342 | SOS in the mobile app: location, offline queue, contacts; expo-location installed |
| 9403c9d | Cloud OCR usage log and cost calculation for the real test |
| 2537e4d | Real-frame clothing colour evaluation |
| 495e96b | Egyptian banknote dataset preparation and training scripts |
| 41bf8ba | Ground-plane depth obstacle rules evaluation (depth stays off) |
| b2a727c | Phase 2 progress report, distance validation procedure |
| aa589d0 | Per-reading speech start measurement; cloud OCR session script |
| a8d66c5 | Opt-in face identity evaluation log and scoring |
| a10fbca | Clothing labels pre-filled with the glasses' own person boxes |
| 4d2ad0c | OCR session tests skip where the printed corpus is not shipped |

Your ngrok changes in `mobile/package.json` and `mobile/package-lock.json` were left uncommitted
and untouched. The committed package files hold HEAD + expo-location only. The stray file
`tbasira-full-5942642` was neither touched nor committed.

## 2. Task 1: review of the Phase 2 work

Problems found and fixed before committing:

| # | Problem | Severity | Fix |
|---|---|---|---|
| 1 | The SOS migration set SQLite `user_version` = 2. Releases 74fb463 and dac0ed0 refuse a newer database **at start-up** (`SosService()` is built before app.py's try block), so rolling back would have left the glasses unable to start. | critical (rollback) | `user_version` stays 1; the v2 level is detected by the `sos_contacts` table. A database already written as 2 is reset to 1. Verified with the real 74fb463 and dac0ed0 code (`git archive`): both open the migrated database and send an alert, and the new code reopens it afterwards. |
| 2 | Retry window measured in wall-clock time. The Pi has no RTC: an NTP jump forward ended all retries at once, and a jump backward could strand a retry for hours. | high | Window counted in attempts (`ceil(window / tail interval)`); any `next_attempt_at` more than 15 min ahead is treated as due. Tests for both jumps. |
| 3 | Follow-ups (better location, false alarm) used no retry policy, so an outage lost them. | high | Same retry policy as alerts; outage test. |
| 4 | A second false-alarm tap sent a second message to every contact. | medium | Idempotent per recipient. |
| 5 | SOS speech could be said twice when two threads reported the same change. | medium | Guarded by a lock; 8-thread test. |
| 6 | Mobile: the location permission was asked at the moment of the SOS press, adding a dialog to an emergency. | high (usability) | Asked when the glasses connect; at press time only checked. |
| 7 | Mobile: a 401/403 dropped the queued SOS press as permanently refused. A re-pairing would have lost it. | high | Only 400/404/409/413/422 are permanent; 401/403 keep the press. |
| 8 | Mobile: concurrent flushes of the offline queue could lose a press added during a flush. | medium | Queue operations serialised; test. |
| 9 | OCR: `_finish` spoke while holding the job lock. | low | Speech after the lock is released. |
| 10 | Phase 2 report's manual start lacked the environment, so it would have used `app/.runtime` instead of `~/basira/data`. | medium (docs) | Corrected command in §4.4. |

**Intermittent OCR timeout test.** The test checked the timeout announcement right after the job
left the active list, but the announcement is made after that. Delaying the callback by 50 ms made
the old test fail 3/3. The fixed test waits for the announcement, then 1 s more, and still asserts
**exactly one** announcement, so a late duplicate still fails. The assertion was not weakened.

**npm audit.** 10 findings, all in Expo CLI tooling and in ngrok's dependencies (cross-spawn,
shell-quote, ws, uuid, minimatch, semver, terser and others). None come from expo-location, and
none of these packages ship in the app bundle. Fixing them needs `npm audit fix --force`, which
changes Expo major versions, so they were left as they are.

## 3. Test results (dev PC, Windows)

| Suite | Result |
|---|---|
| Python, repository (`pytest tests`) | **1260 passed**, 4 skipped, **4 failed**: 3× `test_inference_integration` (NCNN) and `test_model_manager::test_thread_settings_survive_ultralytics_reset`. All 4 are blocked by Windows App Control on the ncnn DLLs, as in every phase. Run them on the Pi. |
| Python, packaged release (extracted 4d2ad0c, `BASIRA_MODELS_DIR=../models`) | **1213 passed**, 41 skipped, 1 failed: `test_this_repository_has_every_mandatory_model[full]` looks for `app/models`, which the installer links to `~/basira/models` on the Pi and which my extraction lacks. The same check run directly on the shipped `models/` folder reports no problems. |
| Mobile (`npm test`) | **140 passed** (26 SOS tests) |
| Cloud OCR backend | **84 passed** |

## 4. Task 2: deployment

### 4.1 Releases

| Release | SHA-256 | Size | Status |
|---|---|---|---|
| basira-full-74fb463 | `2a26558005f65123b7ffe9bb53e1ba1eb65150ec8c7f6e30c7fb8ed388840d76` | | on the Pi now |
| basira-full-dac0ed0 | `e3fb50050b5406df212f546650d061d87cf3f5ea45ff1dd7481ab407dd9ee21b` | 520,031,596 B | built and re-verified; never deployed |
| **basira-full-4d2ad0c** | `1a4900c78976f21ce12186c45daeb322b95e0bc71bbe56c6e8020fd487c40240` | 520,069,445 B | **new**: Phase 1 + Phase 3. Checksum, app manifest and packaged tests verified (§3). |

**Recommendation:** deploy 4d2ad0c rather than dac0ed0. It contains everything in dac0ed0 plus the
SOS rollback fix (§2 #1).

Defaults in the 4d2ad0c profile, as checked in the extracted archive:

- `BASIRA_FACE_RECOGNITION=false`
- `BASIRA_CLOTHING_COLOR_ENABLED=false`
- `BASIRA_DISTANCE_MODE=off`
- `BASIRA_DEPTH_ESTIMATION` off
- `BASIRA_SOS_DRY_RUN=true`
- `BASIRA_FACE_EVAL_LOG` off

### 4.2 Windows (PowerShell, in the repository)

```powershell
cd "$env:USERPROFILE\dev\basira-mobile-ocr\dist"
certutil -hashfile basira-full-4d2ad0c.tar.gz SHA256     # must print 1a4900c7...0240
scp basira-full-4d2ad0c.tar.gz basira-full-4d2ad0c.tar.gz.sha256 basira-full-4d2ad0c.manifest.json <pi-user>@<pi-ip>:~/
```

### 4.3 On the Pi

```bash
cd ~ && sha256sum -c basira-full-4d2ad0c.tar.gz.sha256          # must print OK
mkdir -p ~/releases && tar -xzf basira-full-4d2ad0c.tar.gz -C ~/releases
bash ~/releases/basira-full-4d2ad0c/app/scripts/deploy/install_release.sh --check   # preflight; changes nothing
sudo systemctl stop basira
bash ~/releases/basira-full-4d2ad0c/app/scripts/deploy/install_release.sh --install
cat ~/basira/app/RELEASE                                       # source_revision=4d2ad0c
# Your .env must not switch on anything unvalidated. This should print only SOS_DRY_RUN=true or nothing:
grep -E '^BASIRA_(FACE_RECOGNITION|DISTANCE_MODE|DEPTH_ESTIMATION|CLOTHING_COLOR_ENABLED|SOS_DRY_RUN|FACE_EVAL_LOG)=' ~/basira/.env
bash ~/basira/release-tool.sh --start          # starts; rolls back by itself if the health gate fails
bash ~/basira/app/scripts/deploy/verify_pi.sh  # PASS/FAIL per part; fails if SOS would really send
bash ~/basira/app/scripts/deploy/pair_phone.sh # only if the phone must be paired again
```

What the installer preserves:

- **Moved, never deleted:** the old app, every model file that changes, and the edition marker go to `~/basira/backups/<stamp>/`.
- **Copied there too:** `.env` (mode 600) and the SOS database.
- **Not touched:** `~/basira/data`, which holds calibration, SOS database, settings, faces and tokens, and `~/basira/venv`.

### 4.4 Manual start (debugging only, service stopped)

```bash
cd ~/basira/app && BASIRA_PROFILE=basira-full BASIRA_RUNTIME_DIR=$HOME/basira/data \
  BASIRA_MODELS_DIR=$HOME/basira/models BASIRA_ENV_FILE=$HOME/basira/.env \
  PYTHONPATH=$HOME/basira/app/src ~/basira/venv/bin/python -m basira
```

### 4.5 Rollback

```bash
bash ~/basira/release-tool.sh --list-backups
bash ~/basira/release-tool.sh --rollback              # newest backup (74fb463)
bash ~/basira/release-tool.sh --rollback <stamp>      # a specific one
bash ~/basira/release-tool.sh --start
```

Rolling back to 74fb463 or dac0ed0 after 4d2ad0c has run is safe. The SOS database keeps
`user_version` 1, and both old releases were verified to open it (§2 #1). Contacts saved in the
new version are ignored by the old code, not lost.

## 5. Task 3: real cloud OCR (awaiting your approval: paid)

**Prepared:**

- `scripts/evaluation/cloud_ocr_session.py`: 10 readings through the deployed three-image path. It sends nothing before you press Enter for each reading.
  - The plan:
    - EN printed, AR printed, mixed, EN handwriting and AR handwriting, all in good light;
    - EN and AR printed in poor light;
    - numbers;
    - an unreadable sheet;
    - a blank sheet.
  - Records CER/WER against the corpus references.
  - Records the glasses' timings: capture, queue, download, cloud, model and total.
  - Records speech start from `/status voice.last_reading_start`.
  - Records preview pause and recovery.
  - Asks you to rate pronunciation.
  - The token is never written.
- `cloud/ocr_backend/scripts/usage_cost.py` turns the backend log into tokens and cost.
- Setup and the cost derivation: `audit_reports/BASIRA_CLOUD_OCR_REAL_TEST.md`.
- **Estimated cost:** about $0.0011–0.0018 per reading, so **$0.011–0.018 for all 10**, under your $0.10.
- **Stop rule:** after reading 1, the script stops and asks. Continue only if `usage_cost.py` shows ≤ $0.005 for it.

```bat
set BASIRA_API_TOKEN=<token from ~/basira/.env>
python scripts\evaluation\cloud_ocr_session.py --base http://<pi-ip>:8765 --out benchmarks\results\cloud_ocr_session.jsonl
```

Status: **implemented and simulated** (fake glasses API, 6 tests). No real measurements exist.

## 6. Task 4: SOS

**Status:**

- Glasses and app: **implemented and simulated**. Fake Telegram covers outage, retry, clock jumps, acknowledgement, false alarm and rollback.
- Phone GPS and permission: **implemented**; not run on the real phone.
- Real Telegram: **never sent**.

Hardware checklist. Steps 1–6 run with `BASIRA_SOS_DRY_RUN=true` and send nothing. Step 7 needs your approval.

1. **Permission.** On first connection the app asks for location once, with the message "Basira sends your location with an emergency alert, only when you press SOS". Refuse it, then press SOS: the alert must still be created, with no location, and must not be delayed.
2. **GPS.** Allow location outdoors and press SOS. `GET /sos/<id>` must show a latitude/longitude within the reported accuracy of a map check. Indoors with no fix: the alert is sent first and a better location follows as a follow-up.
3. **Contacts.** Add 2 contacts in the app. Check that the chat ids show only their last 4 digits, that disable/enable works, that delete works, and that a test message is recorded (dry run).
4. **Phone offline.** In airplane mode, press SOS. The press is queued on the phone. Reconnect: it is sent once, never twice.
5. **Pi offline** (unplug the router WAN). Press SOS: the status becomes `retrying`, and "still trying" is spoken every 5 min. Restore the internet: retries continue for 30 attempts' worth of window, and each recipient is accepted once.
6. **Reboot during an outage.** The pending alert survives the reboot (SQLite) and is retried after start.
7. **Real send (APPROVAL NEEDED).** Set `BASIRA_SOS_DRY_RUN=false` with your own bot and **one consenting test contact** who knows it is a test, then run `verify_pi.sh --expect-live-sos`. Press SOS, and check:
   - Telegram accepting the message shows as **accepted**;
   - only the contact replying with the code shows as **acknowledged**;
   - the two are never merged.

   Then send a false alarm and confirm that exactly one message arrives.

## 7. Task 5: face recognition

**Prepared:**

- An opt-in event log, `BASIRA_FACE_EVAL_LOG=true` (set only in the shell of the evaluation session, never in .env).
- `scripts/evaluation/face_eval.py record|score`.
- Protocol: `audit_reports/BASIRA_FACE_EVALUATION_PROTOCOL.md`. It covers:
  - consent and data deletion;
  - at least 4 enrolled and at least 4 unknown people;
  - scenarios for lighting, angle, distance, crossing and group;
  - 3 sessions.

Proposed gates, which you must agree before the test:

- 0 false acceptances in ≥300 confirmations, ≥100 of them in unknown, crossing and group trials;
- false rejection ≤10 % (frontal, 1–2 m);
- time to name: median ≤2 s, p95 ≤4 s;
- FPS ≥90 % of baseline;
- danger-warning latency within 10 % of baseline.

Status: **implemented**. Face recognition stays **off by default** and has not been hardware-tested.

## 8. Task 6: clothing colour

**Prepared workflow:**

1. Record consenting people with the glasses. Extract frames with `field_dataset.py extract`.
2. Pre-fill person boxes from the deployed detector, so a human types only the colours. Existing rows are never overwritten:
   ```bash
   python scripts/evaluation/prepare_clothing_labels.py --images datasets/clothing/images --out datasets/clothing/labels.csv
   ```
3. Label `upper`/`lower` (colour, `patterned`, `unknown` or `not_visible`) and delete rows that are not people.
4. Score:
   ```bash
   python scripts/evaluation/evaluate_clothing_real.py --images datasets/clothing/images \
     --labels datasets/clothing/labels.csv --methods hsv lab --report-sessions <held-out sessions> \
     --out benchmarks/results/clothing_real
   ```

   This reports:
   - macro precision;
   - recall per colour;
   - **claim rate on clear regions**, so a method cannot reach 90 % precision just by staying silent;
   - milliseconds per person (run it on the Pi for the Pi timing).

Lighting normalisation and region segmentation were **not changed**. Tuning them without labelled
real frames would only be fitting synthetic images. They are the next step once at least 2 sessions
are labelled; thresholds are tuned on some sessions and reported on others. The ≥90 % target
is **not reached or measured**. The feature stays off.

## 9. Task 7: currency

**Prepared:**

- `scripts/models/prepare_currency_dataset.py`, which enforces:
  - an explicit licence row per public source;
  - public images go to train only;
  - own notes are grouped by physical note and session;
  - near-duplicates are removed across splits.
- `scripts/models/train_currency.py`, which exports to NCNN for the Pi.
- Plan and acceptance criteria: `BASIRA_CURRENCY_TRAINING_PLAN.md`.

**Blocked:** no public dataset licence could be verified. Roboflow answers automated requests
with 403. Please open the candidate pages in a browser and record source, URL, licence, your name
and the date in `datasets/egp_raw/SOURCES.csv`; only then will the script accept them.

The independent test set must be notes photographed by you on different days and in different
places from training, kept in its own sessions. That includes both sides, worn and partial notes,
and poor light. **No model has been trained; there are no results.**

## 10. Task 8: depth and distance

- Ground-plane obstacle rules were evaluated on the available frames (41bf8ba). They are not reliable enough, so **depth stays off**.
- Temporal consistency, motion compensation and detection fusion need **walking video recorded with the glasses**. The capture and scoring procedure is in `BASIRA_DISTANCE_VALIDATION_PROCEDURE.md`.
- ToF, LiDAR and stereo are compared in `BASIRA_DISTANCE_FEASIBILITY.md`. No hardware was bought.
- No distance is announced (`DISTANCE_MODE=off`).

## 11. Task 9: integration, readiness and demo

### 11.1 Feature readiness

| Feature | Implemented | Simulated | Hardware-tested | Validated | Default |
|---|---|---|---|---|---|
| Obstacle detection (YOLO11n NCNN, 416) | yes | yes | yes (earlier phases, Pi 5) | accuracy baseline only | on |
| Speech (Piper, priorities) | yes | yes | yes (earlier) | | on |
| Cloud OCR (phone → backend → OpenAI) | yes | yes | path tested with the local model only | no | needs config |
| Live preview + OCR pause | yes | yes | no (74fb463 untested on the Pi) | no | off |
| Voice assistant | yes | yes | not in Phase 3 | no | per profile |
| SOS (glasses + app, Telegram) | yes | yes | no | no | dry run |
| Face recognition | yes | yes | no | no | **off** |
| Clothing colour | yes | synthetic only | no | no | **off** |
| Currency (new model) | scripts only | no | no | no | old detector |
| Depth / metric distance | evaluated | yes | no | rejected so far | **off** |

### 11.2 Hardware test and benchmark plan (run on the Pi, in this order)

1. Deploy 4d2ad0c (§4). Run `verify_pi.sh`, then the NCNN tests:
   ```bash
   cd ~/basira/app && ~/basira/venv/bin/python -m pytest -q tests/test_inference_integration.py tests/test_model_manager.py
   ```
2. Baseline benchmark, with the service stopped:
   ```bash
   bash ~/basira/app/scripts/deploy/run_graduation_benchmark.sh
   ```
   Copy the output to `benchmarks/results/pi5_graduation/`.
3. Integration load: service running, preview open on the phone, one cloud OCR reading, a voice question, an SOS press (dry run). Record `/diagnostics`:
   - inference FPS;
   - latency p50 and p95;
   - CPU and temperature;
   - danger-warning latency.

   Compare with step 2. **Pass:** FPS ≥90 % of baseline and no dropped or delayed danger warning.
4. OCR session (§5, after approval). SOS checklist (§6). Face sessions (§7). Clothing frames (§8).

### 11.3 Graduation demo checklist

- [ ] Pi on 4d2ad0c; `verify_pi.sh` all PASS; `.env` check (§4.3) clean
- [ ] Phone paired; backend running with `--log-file`; OpenAI project budget set
- [ ] Charged power bank; speaker volume checked in the demo room
- [ ] Obstacle walk: chair and person in the path, warnings heard
- [ ] Cloud OCR: one English and one Arabic printed sheet; preview pauses and recovers
- [ ] Voice question answered while detection keeps running
- [ ] SOS in **dry run**: show the alert, its deliveries, and the accepted vs acknowledged distinction in the app
- [ ] State plainly what is off and why: face, clothing, currency model, distance
- [ ] Fallback: rollback command (§4.5) and a recorded video of each part

## 12. Approvals needed from you

1. Deploy 4d2ad0c to the Pi (you run §4.2–4.3).
2. Paid cloud OCR readings (§5): reading 1 first, at about $0.0015, then up to 9 more, total ≤ $0.10.
3. One real Telegram SOS to a consenting test contact (§6 step 7).
4. Agreement on the face recognition gates (§7).
5. Push/merge of `basira-mobile-ocr`: not requested; nothing pushed.
