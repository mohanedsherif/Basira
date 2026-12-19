# Release candidate: integration of 1408d1b, 6cba53d and ecaa568

Branch `basira-rc-integration`, local only (not pushed, merged elsewhere or deployed). No release
artifacts were built: the final build waits for the OCR deadline validation. Existing release files
in `dist/` are unchanged.

All results come from the development PC (Windows, CPU), with a stand-in camera and a mock reading
service. Nothing here ran on the Raspberry Pi or a real phone, and no paid reading was used.

## Contents and ancestry

| Commit | What | Parent |
|---|---|---|
| 1408d1b | Face names count only when heard; camera returns to live video after OCR | 36c77d2 |
| 6ae4e76 | Docs: install, check and roll back 1408d1b | 1408d1b |
| 6cba53d | Obstacle announcement delivery (queued/started/completed/interrupted/expired/discarded) | 6ae4e76 |
| ecaa568 | OCR connectivity: named failures, result delivery through Wi-Fi gaps | 6ae4e76 |

`basira-rc-integration` = 6ae4e76 + merge 6cba53d (d77a772) + merge ecaa568 (489a166).

- Both features branch from 6ae4e76, which contains 1408d1b.
- The two changes touch no common file, so there were no conflicts.
- Runtime overlap checked:
  - OCR and controller phrases use the same `VoiceEngine.say()`; 6cba53d added only optional
    arguments to it;
  - urgent warnings still bypass the queue cap and use their own synthesis lane.

**Kept separate.** Currency recognition (`BASIRA_CURRENCY_DETECTION`, off by default) and the
experimental depth rules (depth off) are as they were in the base. Neither merged commit touches
them. The uncommitted mobile `package.json` changes in the main checkout are not included.

## Regression suites

| Suite | Result |
|---|---|
| Python (`pytest`, full) | **1398 passed, 5 skipped, 0 failed** |
| Mobile (`npm test`, full) | **200 of 200 passed** |
| `git diff --check 6ae4e76 HEAD` | clean |

## Combined scenario: everything at once

**Setup**
- The real glasses app, with the real detector (YOLO11n, 416), face recognition, Piper voice and
  live preview.
- A 4:3 scene with an enrolled face and a close car.
- The real phone app modules: worker, status poller, reconnector, preview and "Read text".
- Links:
  - phone ↔ glasses: 400 KB/s, 25 ms;
  - internet: 700 KB/s, 40 ms;
  - mock service answering in 3 s, refusing a repeated job id like the real service.

**Seven readings in a row:**
1. normal;
2. glasses link silent for 12 s while collecting photographs;
3. cancelled 1.5 s after the request;
4. upload broken, status page fine;
5. answer lost after a complete upload;
6. phone loses both links for 6 s;
7. normal.

Two rounds per version; both rounds gave the same outcomes.

| Reading | 1408d1b | Integration |
|---|---|---|
| 1 normal | completed | completed |
| 2 silent link | `images_unusable`: spoken "photographs are unclear" | `glasses_unreachable`: "phone lost its connection" |
| 3 cancel | cancelled, capture stopped | cancelled, capture stopped |
| 4 broken upload | `no_internet` (wrong) | `cloud_upload_failed` |
| 5 lost answer | `cloud_unavailable`, the retry refused as a duplicate | same |
| 6 both links lost | result lost, job left open | `wifi_lost` delivered after the gap |
| 7 normal | **refused** ("already in progress") because job 6 never ended | **completed** |

**Speech, faces and preview (each round)**

| | 1408d1b | Integration |
|---|---|---|
| "Danger! … stop immediately": wait before playback | 163–164 ms | 157–166 ms |
| Urgent warning waiting behind ordinary speech or OCR | never | never |
| Enrolled face named / names heard | yes / 3 | yes / 4 |
| Preview frames received (failures were during the planned outages) | 255–257 | 286–288 |
| Detection failures | 0 | 0 |

- **Paid readings:** each reading sent one complete upload at most. A retried or lost-answer request
  was refused by the duplicate guard.
- **Mock artifact:** the mock counted one cut-off 32 KB upload in both versions. The real service
  reads the whole upload and checks every photograph before it records the job id, so a cut-off
  upload never reaches OpenAI.

**Earlier run with a 2:1 scene**
- That scene was squeezed by the camera stand-in, so the face was not recognised.
- Every urgent delay seen there (up to 1.8 s) came from waiting behind **another urgent warning**, in
  both versions.
- The car warning repeated every 4–18 s in both versions, because tracking restarted in a static
  scene. The delivery retries caused only 1 repeat.

## Performance: same pictures, same machine (2 runs each)

Real detector and Piper voice; 100 s of street pictures (busy) and 40 s of one picture (calm).

| | 1408d1b | Integration |
|---|---|---|
| Detection FPS (capped by `INFERENCE_INTERVAL` 0.132 s) | 7.58 | 7.58 |
| Inference time per frame, median / 95% | 26.7–27.1 / 27.7–28.2 ms | 26.9–27.1 / 27.9–28.3 ms |
| Process CPU | 20.0% | 20.0% |
| Memory, warm run (median) | 902 MB | 904 MB |
| Memory growth over the run | 1.5–3.0 MB | 2.1–2.4 MB |
| Speech delay median / 95% (busy) | 467 ms / 3.29 s | 0.3 ms / 2.68 s |
| Longest wait for "stop immediately" | 2.32 s | **0.47 s** |
| Time spent speaking (busy) | 57% | 52% |
| Longest speech queue | 3 | 3 |

In the combined scenario, the integration build processed about 4% fewer frames (6.43–6.47 vs
6.76–6.79 FPS). It also did more work in those runs: one more completed reading (a 2.5 s camera
pause), about 6 s more speech, and 10% more preview frames. Per-frame inference time was the same
(27 ms). The controlled benchmark above shows no difference.

## Security and privacy review

- **Authentication:** new API work runs only after authentication (`phone_seen` after `_authorised`),
  and no endpoint was added.
- **Logs and reports:**
  - the phone's log lines and failure reports hold job ids, codes, fixed messages, sizes, times and
    counts only;
  - the glasses' `[OCR] Job` line holds stage times only;
  - tests check for no tokens, claim tokens, photograph bytes or recognised text.
- **Probe:** the new probe sends the phone's service token only to the HTTPS status page, exactly as
  the existing health check does.
- **Photographs:** still in memory only. Every way a job ends deletes them, and only times and sizes
  of each send are recorded.
- **Unchanged:** pairing, tokens, discovery, the SOS dry run and the SQLite schema.

## Remaining limitations

- Nothing has run on the Pi or a real phone. The Pi's speed, Wi-Fi behaviour and real audio
  timing are untested.
- The cause of the real phone ↔ Pi link silence is still unknown. The integration build names it
  and logs it (`phone_gap_max`), but doesn't prevent it.
- A static obstacle is re-announced every few seconds when tracking restarts, for example after
  each reading's camera pause. This happens in 1408d1b too.
- A name queued just before a "stop immediately" warning expires and is said about 1 s after the
  warning, about 4–5 s after the person was recognised (see "Final validation").
- "Completed" means the audio finished playing, not that the wearer heard it.
- Two close-range warnings about different objects still play one after the other (about 2.8 s
  each). Any danger sentence older than 5 s is dropped, never played late.
- `send_max` is near 0 on fast links because of socket buffering.

## Final validation (after 4af6bf8)

### The missed face-name announcement

**Investigation.** In each combined run, one name announcement ended unheard (`names_not_heard` = 1).
A hook in the test harness logged every name attempt and its outcome (test-only, not in the
release). The sequence, identical in every run:

1. The face is confirmed and "Test Person is on your left" is queued, at medium priority.
2. In the same moment the close car triggers "Danger! Car is very close, stop immediately" (2.8 s on
   Piper). It plays first, as it must.
3. The name sentence waits longer than `BASIRA_SPEECH_TTL` (2 s). It is dropped as stale (`expired`),
   by design: a sentence about where someone is must not play late.
4. The face associator retries 1.1 s later. The name is heard, 4.7 s after recognition.

**Cause.** A name and a danger warning arrived at the same moment, and the stale-sentence rule
dropped the name. It was not lost and was not said twice.

**Change.** None to this behaviour. It is the intended priority order.

**Tests**
- New: `test_a_name_queued_behind_a_long_danger_warning_expires_rather_than_playing_late`, with the
  real voice engine.
- Existing: `test_a_name_that_was_not_heard_is_said_again[expired]`.

### Urgent warnings behind an already-playing vehicle description

**Before.** Vehicle descriptions ("Warning, car, ahead") have the same danger priority as
"stop immediately", and the voice engine never cut off an equal. Queued descriptions were already
dropped while a stop warning waited (6cba53d), so the wait was bounded by the description already
playing.

| Measure | Value |
|---|---|
| Longest such sentence on Piper | 3.85 s ("Warning, motorcycle, on your left, 4.5 meters") |
| Hard bound | 5 s (`DANGER_TTL`): an older danger sentence is dropped and, if still true, said again on a fresh sighting |

The delay was bounded, but up to about 3.9 s, which is too long for a demo safety warning.

**Change.** A close-range warning at danger priority now **cuts off** a playing sentence of the same
priority: a vehicle description or approach warning. It never cuts off:
- another close-range warning;
- an SOS or system message;
- a reading. Anything below danger priority was already interrupted by any danger alert.

The cut-off description follows the normal retry rules: retried at most twice, only when still true,
and never before the stop warning has started.

**Code**
- `VoiceEngine.say(…, preempt=True)`, with `Speech.preempt`, `_playing_item` and `_cuts_in()`.
- The detector sets the flag only for `CLOSE` announcements at danger priority.

**Tests (real voice engine and detector)**
- The stop warning starts less than 0.4 s after the close car appears, during a 3 s description,
  and nothing queued plays before it.
- It does not cut off another stop warning, an SOS message or a reading beyond what already
  happened before.
- Without the flag, equal danger sentences are still not interrupted.
- The flag has no effect below danger priority.
- No danger sentence plays later than its expiry.

### Remaining limitations after the final validation
- Two close-range warnings about different objects play in turn, about 2.8 s each, so the second
  waits.
- A name that coincides with a danger warning is said about 1 s after it, not at once.
- A description that was cut off is said again later if the vehicle is still there. This is extra
  speech, bounded by the retry rules.

### After the change (eca5612), on the same machine

| | 1408d1b | 4af6bf8 | eca5612 |
|---|---|---|---|
| Full suites | n/a | Python 1398 / mobile 200 | **Python 1406 passed, 5 skipped / mobile 200, 0 failed** |
| Longest wait for "stop immediately" (benchmark) | 2.32 s | 0.47 s | **1.2 ms** |
| Detection FPS (cap 7.58), inference per frame median | 7.58, 26.7 ms | 7.58, 27.1 ms | 7.58, 27.3 ms |
| CPU / memory (warm) | 20% / 902 MB | 20% / 904 MB | 20% / 904 MB |

- **Combined scenario on eca5612:** the same seven OCR outcomes as 4af6bf8. The name expired
  once behind the stop warning and was then heard. "Stop immediately" waited 154 ms. No detection
  failures.

## Release candidate artifacts (built from eca5612)

| File | SHA-256 |
|---|---|
| `dist/basira-full-eca5612.tar.gz` (496 MB, full edition) | `ed05045a9ed3908dd1fb617b4035330457affd1ccf3d4fdb790b003ae800886e` |
| `dist/basira-android-eca5612.apk` | `0fe9d9b484f69ac45c2bac6cd5d3416606574d5881370bd9deece902c9448f24` |

**Archive verification**
- `sha256sum -c` gives OK.
- All 188 app files are byte-identical to commit eca5612, apart from line endings.
- Only `MANIFEST.sha256` and `RELEASE` are added. `RELEASE` reads source_revision=eca5612.
- Contains no `.env`, faces, databases or keys.
- Shell scripts have Linux line endings.
- The shipped tests, run from the extracted copy with the installer's `app/models` link, gave
  1357 passed, 43 skipped.
- Without that link, or from a path longer than Windows allows, 8 tests fail for those reasons
  only.

**APK verification**
- Not marked dirty, so the mobile code is the committed code.
- Signing certificate SHA-256 `fac61745…3b9c`, identical to the installed 1408d1b and bde2700 APKs.
- Package `org.basira.glasses`, versionCode 1, so it updates in place.
- The bundle contains the new OCR failure codes and the built-in reading-service address.

Existing release files (1408d1b, 5c3664a, bde2700, d36d8e0) are unchanged. Install, rollback and
the hardware checklist are in `GRADUATION_DEMO_RUNBOOK.md`, Part F.
