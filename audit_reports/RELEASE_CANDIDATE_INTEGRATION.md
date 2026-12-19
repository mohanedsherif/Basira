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
- One name announcement per run ended unheard, in both versions (`names_not_heard` = 1); the
  enrolled person was still named 3–4 times per run. Why that one was not played was not
  investigated.
- "Completed" means the audio finished playing, not that the wearer heard it.
- A vehicle description that is already playing isn't cut off by a danger warning; the warning
  follows it (about 0.5 s at most here).
- `send_max` is near 0 on fast links because of socket buffering.
- The OCR deadline validation is still pending, and release artifacts must not be built before it.
