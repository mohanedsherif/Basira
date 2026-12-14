# BASIRA — Technical History and Handoff Context

**Status of this document:** It captures user-provided outputs and prior conversation context through **2026-12-04**. It is NOT a live audit of the current checkout. A coding agent must verify every path, configuration, and active behavior before relying on it.

## Product and constraints

**BASIRA (بصيرة)** is a graduation-project prototype of AI smart glasses for visually impaired users. Features envisioned include offline camera-based obstacle/person recognition, directional voice cues, Egyptian currency identification, color/scene/text reading, optional face recognition, user-triggered voice questions, phone pairing, and an SOS feature. Correctness and restrained, understandable announcements matter more than simply increasing the number of spoken detections.

- Edge hardware: **Raspberry Pi 5, 8 GB**; CSI **IMX708** camera (reported narrow/non-wide); Pi used headless over SSH; JBL **TUNE510BT** headset with mic/speaker via PipeWire/Bluetooth.
- Previously observed Pi: Debian Trixie, Python 3.13.x, Pi username `mohaned`, checkout `~/basira/app`, venv `~/basira/venv`, models `~/basira/models`, protected settings `~/basira/.env`, persistent data `~/basira/data`.
- Historically deployed release hash reported as `644541e` (not proof of current HEAD). Service: `basira.service`, loopback API `http://127.0.0.1:8765`.
- Model: **YOLO11n NCNN**, 416px, approximately **7.3 inference fps** on observed Pi run; IMX708 640×480 roughly 29.6 fps capture; median inference ~44.4ms, p95 ~47.4ms; end-to-end median ~61.5ms, p95 ~77ms in one prior diagnostics snapshot. Numbers must be remeasured on the active build.
- Models in design plan: optional MiDaS/depth, Qwen2.5-VL through Ollama, CLIP, face/currency modules, but do **not** presume installed or working on Pi. Previous status: optional hazard model disabled; real metric depth not verified.
- Mobile client: Expo/React Native, pairing, faces, SOS statuses; original SOS bot integration still dry-run / not live-validated.

## Previous observed working components

- Pi camera was connected and scene detection running live, zero capture/inference failures in one diagnostic window.
- `basira.service` active with `GET /health -> {"ok": true}`.
- Manual PipeWire recording from the JBL mic (`bluez_input.F8:AB:E5:1C:02:B9`) succeeded; user heard their recorded speech on playback.
- Standalone Piper voice test was heard clearly through JBL.
- Service command `POST /commands/summary` was accepted. Spoken count changed from **59 to 60**; user confirmed they **heard the scene summary clearly** on JBL when the microphone was not active.
- Vosk small English STT was installed under a separate prior prefix, `~/basira-stt/venv` and `~/basira-stt/vosk-model-small-en-us-0.15`; it produced usable but sometimes duplicated/inaccurate transcripts.

## Voice assistant defects not yet resolved

1. One `POST /voice/start` -> recording -> Vosk -> action session returned text **“I can detect a person.”** and classified `summary`, but **the user did not hear it** through JBL. Speech counter alone is insufficient to establish the headset output.
2. Another voice session returned `state=failed`, `error_code=no_speech`, empty transcript after 7s recording; Vosk processing completed.
3. A manual script waited 2 seconds after `GET /voice` first returned `state=recording`; then Vosk produced a long erroneous transcript **“what did did you see what can you see now did you read my book”** with confidence ~0.91, classifying it as `read`; response **“Text reading is disabled.”** Whether this was audible was not confirmed. This is **not** proof that an arbitrary 2-second sleep fixes startup, nor that Vosk `confidence=0.91` means the intent is correct.
4. `src/basira/voice_assistant/assistant.py`: `_run()` sets `state=recording` immediately before `recorder.record(...)`, which invokes PipeWire probe/spawn. The state can be reported before capture is ready.
5. `src/basira/voice_assistant/recorder.py`: `PipeWireRecorder.record` uses `pw-dump` presence probe and `pw-record --rate 16000 --channels 1 --format s16 --target <source>`. It accepts nonzero-peak audio but doesn't guarantee intelligible speech; writes WAV into temp dir then deletes session temp files.
6. Bluetooth profile/sink routing around simultaneous microphone capture and speaker playback remains a hypothesis, **not demonstrated root cause**.

## The user's priority complaint: repeated person warnings

User stood in front of camera **without moving or changing distance**, yet BASIRA repeatedly said **“Person very close”**. User wants **one announcement for one unchanged scene**, updated alerts only on substantial changes such as moving left/right, closer, leaving/re-entering, or true risk escalation. This is the present **P0 product quality problem**, and a safety-sensitive interaction issue.

### Confirmed code excerpts from Pi outputs

`src/basira/perception/detector.py`:

- Initialization: `self._last_danger_by_key = {}` (key `(label, direction)` + a `label` entry), tracks `self.summary_count`/`last_summary`.
- `_check_danger_zone` around historical line 474:

```python
ratio = (x2 - x1) * (y2 - y1) / (frame_w * frame_h)
if ratio < threshold:
    return False
now = time.time()
key = (label, direction)
if (now - self._last_danger_by_key.get(key, 0)) < Config.DANGER_COOLDOWN:
    return False
if track is not None and track.danger_warned_at and now - track.danger_warned_at < Config.DANGER_COOLDOWN:
    return False
if (now - self._last_danger_by_key.get(label, 0)) < Config.DANGER_MIN_GAP:
    return False
...
self._say(en_msg, ar_msg, 'danger', label, 'very close',
          reason=f'box covers {ratio:.0%} of the view ...', track_id=track.id if track else None)
```

This is a **timer-based suppression**; when cooldown expires, the same scene may trigger another warning. Area ratio is not metric distance.

- `_check_approach`: tests growing boxes, walking corridor and estimated time-to-contact. Uses `track.approach_warned_at` and `Config.DANGER_COOLDOWN`, so unchanged/borderline approach predictions might chatter.
- `_handle_object` around lines 537 onward: uses confirmed `tracker` identities. `in_danger = self._check_danger_zone(...)`, then `_check_approach` if not in danger. Ordinary announcements use:

```python
moved_ahead = (track.announced_direction is not None
               and track.direction != track.announced_direction
               and dir_en == 'ahead')
already_said = (track.announced_at is not None
                and now - track.announced_at < cooldown
                and track.announced_label == label and not moved_ahead)
if spoken and not in_danger and not already_said and ((now - last) >= cooldown or moved_ahead):
    ... self._say(...)
```

Consequences: normal person announcements may resume after cooldown; directional changes to left/right are not equally treated. Exact downstream updates to `track.announced_at`, label and direction **were not fully inspected** before previous advice.

- `self._tracker.update` processes YOLO detections, identity across frames, direction hysteresis, growing box estimates; model frame updates at around 7Hz. Existing tracker should be inspected before adding duplicate tracking.
- `request_summary(english=True)` -> detector `request_scene_summary(english_only=True)` -> `_speak_scene_summary` -> `voice.say(...)`; `summary_count`/`last_summary` update after queuing (not proof of audible playback).
- `Config.CURRENCY_DETECTION` triggers `_scan_currency_whole_frame` every ~3s when enabled. Actual weights/accuracy/denominations need audit; do not assume ready.

### Important caveat on previously supplied patch

A **large ad-hoc text replacement script** was offered to inject `_danger_alert_state`, `_approach_alert_state`, and modified ordinary announcement gating. The user never provided proof it ran. **Treat it as unverified and potentially flawed.** It may suppress genuine repeated emergencies, reset state on a noisy below-threshold frame, misassociate tracks or lose state on track re-creation, introduce alert starvation, and misunderstand voice priorities. Syntax compilation alone is insufficient. Check actual diff and live tests before deciding to keep, replace, or revert it.

## Currency recognition request

User explicitly wants **Egyptian pound banknotes including 20 EGP and 100 EGP, then broader denominations**. Acknowledge different note designs, sides, versions, and worn conditions only when verified. Validate against genuine notes and unknown/non-note inputs; never hallucinate currency amount. Use existing currency module if viable, benchmark on Pi; prefer on-demand scans to unsolicited repeats. User also requested **more light** for camera: first inspect exposure/autofocus and test a separate diffused white LED illumination fixture; verify electronics and thermal/electrical safety.

## Other historical blockers

- Systemd service sometimes took too long to stop, with SIGKILL of old process; new process became healthy. Investigate shutdown/thread lifecycle with care and avoid repeated forced restarts.
- Earlier `verify_pi.sh` run showed **19 PASS, 1 FAIL, 4 SKIP**, with a confusing human-audio check. This is not the most recent verified test set.
- A Pi-only production/safety review previously identified mute potentially silencing danger/failure, risk of unsafe audio suppression, unverified SOS retries/cancel, and no Pi validation at that time. Some components later came online; re-audit actual version rather than reproducing stale blockers as facts.
- USB/network/timezones not necessarily standardized; network authentication and local API bearer token may be sensitive.

## Existing source paths worth inspecting (verify presence)

```text
src/basira/perception/detector.py
src/basira/control/controller.py
src/basira/voice_assistant/assistant.py
src/basira/voice_assistant/recorder.py
src/basira/voice_assistant/intents.py
src/basira/speech/voice.py
src/basira/api/server.py
scripts/deploy/setup_pi.sh
scripts/deploy/verify_pi.sh
```

Search actual tracker implementation, config, phrase library, tests, currency pipeline, service unit, and models. The user can provide the actual repository and logs to the agent; this handoff is not a substitute for reading them.

## Prior observed API behaviors

- `GET /health`: unauthenticated localhost health check.
- `GET /diagnostics`: Bearer-authenticated structured diagnostics with `voice_output`, `voice_assistant`, camera and detector information.
- `GET /voice`: Bearer-authenticated voice assistant snapshot, `session` fields include `state`, `transcript`, `action`, `response`, `error_code`, `recording_until`.
- `POST /voice/start`: Bearer-authenticated, starts recording.
- `POST /commands/summary`: Bearer-authenticated, queues summary; previously audible when mic inactive.

Do not expose secret token when scripting these calls. Confirm endpoint routing/permissions in current source before relying on these endpoints.
