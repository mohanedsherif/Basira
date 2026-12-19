# Spoken names, preview stalls and camera recovery after a text reading

Date: 2026-12-19. Baseline: release 5c3664a. Branch `basira-demo-ready`.

**Status:** implemented and tested on the development PC. Nothing here has run on the Raspberry Pi yet. The causes below come from reading the code. Where one was also reproduced, the table says so.

## 1. Why a recognised name was never heard

| Cause in 5c3664a | Evidence | Fix |
|---|---|---|
| A name counted as announced the moment it was queued. The voice engine can still drop it (queue full, expired, replaced by a danger warning, interrupted, no audio output), and nothing reported that back. | code; regression tests | `VoiceEngine.say(..., on_done=)` reports exactly once what became of a sentence. Only `spoken` (played to the end) counts as announced. |
| Sentences with a name were not among the prepared phrases. Each was synthesised when the person appeared. On a cold Piper this can outlast `SPEECH_TTL` (2 s on the Pi), so the sentence was dropped, never cached and never retried. This fits "eSpeak works and is much faster". | code; tested with a slow engine | The three sentences of each enrolled person are synthesised when the service starts and kept in the audio cache. They are deleted when that person is removed in the app while the glasses run. |
| A person whose box was lost for a moment got a new track that inherited "already announced" from the alert policy. The name check required an announcement made by that new track, so the name was skipped. | code; regression test | That condition is gone. The name's own state decides. |

How it works now:
- The sentence is "Mohanad is in front of you" (or "on your left" / "on your right"). Strangers stay "Someone is ahead of you".
- A name that was not heard is tried again after 1 s, then 2 s, then every 4 s (`BASIRA_FACE_ANNOUNCEMENT_RETRY`). This happens only while the same track still carries the same confirmed name. The check is repeated just before synthesis and before playback.
- Names have "medium" priority. They never interrupt or remove a danger or high warning.
- Heard once, a name is not repeated for that track. If the person is re-tracked, it can be said again after `BASIRA_FACE_ANNOUNCEMENT_COOLDOWN` (30 s, unchanged). A text reading pauses the camera for about 2 s and so also re-tracks everyone.
- Face thresholds, the 2-of-3 confirmation and the anonymity rules are unchanged.

## 2. Why the live preview stalled

| Cause in 5c3664a | Evidence | Fix |
|---|---|---|
| `vcgencmd` (a separate process, up to 1 s on a busy Pi) ran on the detector thread every 2 s. | code; regression test | Probed on a background thread. The detector uses the last answer. |
| The face evaluation log was written to the SD card on the detector thread (only with `BASIRA_FACE_EVAL_LOG` on). | code; regression test | A bounded queue and a writer thread. |
| Detection timing and picture age used the wall clock. A clock correction backwards stopped detection; a correction forwards made fresh pictures look stale. | code; regression tests | Both use the monotonic clock. |
| The face models loaded inside the first recognition. | code | Loaded at start on the face worker, which also runs at lower priority. |

Which of these caused the stalls seen on the Pi is **not known yet**. To find out, the glasses now record every gap over 1 s between processed frames with its cause (`text_capture`, `camera`, `inference`, `inference_failed` or `detector_thread`). The cause is in the log (`[YOLO] 1.8 s between processed frames, cause: ...`) and in `GET /diagnostics` under `frame_gaps`.

## 3. Why the preview froze with cloud reading

| Cause in 5c3664a | Evidence | Fix |
|---|---|---|
| Switching the camera mode had no time limit. When one photograph never arrived, the switch back waited for ever behind it, holding the camera lock. Live video and obstacle detection stopped until a restart. The watchdog did not notice. | **reproduced** in the PC simulation (section 4) | Every camera call has a time limit, stuck calls are flushed, the live mode is restored after success, cancellation, time-out or error, and the camera is reopened if that fails. |
| The preview stayed paused for the whole reading, up to 45 s, also while only the cloud was working. | code; regression test | Paused only until the phone has fetched the photographs. |
| Cancelling did not stop the photographs. | code; regression test | The burst ends at once and live video returns. |
| `/status` said "connected" for a camera that had stopped delivering. | code; regression test | `camera.state`: `live`, `capturing`, `stalled`, `lost` or `starting`. `connected` is true only for the first two. |
| In the app, a connection lost after the first part of an answer could hang the status, the preview or the reading loop for ever. One lost answer closed the preview. | code; regression tests | Deadlines cover the whole answer. The preview closes after three lost answers in a row. **Needs a new APK.** |

Also added: if the camera thread hangs inside the camera driver for over 30 s, the service stops its watchdog ping and systemd restarts it. This adds to the existing protections and removes none.

With cloud reading switched on and nobody reading, the phone's polling never touches the camera (regression test). The detector never waits for Railway or OpenAI: it only shares the camera with the photographs.

## 4. Measurements (PC simulation, not the Pi)

Setup: the real app, YOLO11n at 416 px on 4 CPU threads, real YuNet/SFace with one enrolled person in view, and a stand-in camera. The camera timings are **assumed** (30 FPS, 0.35 s per mode switch, 0.1 s per photograph). The phone and the cloud were simulated, with a 6 s answer. Nothing was sent to Railway or OpenAI.

Four readings in a row (completed, upload refused, phone offline, cancelled):

| | Detection FPS old / new | Camera FPS old / new | Frame age, median / max, new | CPU (whole PC) new | RAM new |
|---|---|---|---|---|---|
| Before | 7.2 / 7.1 | 30.1 / 29.9 | 0.07 / 0.14 s | 26 % | 763 MB |
| Taking and fetching photographs | 1.9 / 1.9 | 3.8 / 3.8 | 0.67 / 1.97 s | 26 % | 765 MB |
| Waiting for the cloud | 7.1 / 7.2 | 29.7 / 29.9 | 0.07 / 0.14 s | 26 % | 765 MB |
| After | 7.2 / 7.2 | 30.1 / 30.0 | 0.07 / 0.14 s | 27 % | 765 MB |

Live video was back 2.03 s after each reading's first mode switch. **This pause remains:** one camera cannot take full-resolution photographs and deliver live video at once. Obstacle warnings are silent during it, as before.

One photograph never arrives:

| | 5c3664a | New |
|---|---|---|
| Live video and detection | never came back (last frame 49.8 s old when the run ended) | back after 3.3 s |
| What the user hears | "timed out" after 45 s, and the camera warning | "the camera could not take a picture" after 4 s, the camera warning, then that the camera is back |

## 5. Measure it on the Pi

`scripts/benchmarks/benchmark_ocr_recovery.py` does the same on the running glasses. It stands in for the phone, so it costs nothing. Close the Basira app first; the script refuses to start while a phone is connected. The commands are in `GRADUATION_DEMO_RUNBOOK.md`, Part E.

## 6. Not changed

- Ordinary obstacle alerts still count as said when they are queued, not when they are heard. That is the same weakness the names had. Changing it affects safety behaviour, so it needs its own decision.
- No camera frame is written to disk, neither live nor for a reading (regression test).
- SOS, pairing, enrolled faces, the settings file and the OCR settings are not touched.
