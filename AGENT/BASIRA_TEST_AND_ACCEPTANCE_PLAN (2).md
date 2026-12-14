# BASIRA — Test and Acceptance Plan for AI Agents

**Purpose:** Make BASIRA's behavior observable and testable. This is a **test plan, not test results**. The values below are **proposed acceptance targets** to refine against safety and usability, not current measured performance.

## Evidence levels

| Level | Meaning |
|---|---|
| Code implemented | Source changed, untested |
| Static check | Syntax/lint/type checks passed |
| Automated verified | Named tests ran and passed on named platform |
| Pi live verified | Hardware Pi build/camera/mic tests completed |
| Human audible verified | Human confirmed hearing exact output through JBL |
| Assistive safety validated | Requires substantially more controlled study; **not achieved by basic tests** |

## P0: Repetition / motion policy tests

Use synthetic fake-clock tracks and recorded/consented frame sequences where possible. Define explicit thresholds from empirical data before committing. **Do not hard-code arbitrary percentage changes as validated motion.**

| Test ID | Scenario | Proposed expected result |
|---|---|---|
| A01 | One confirmed person appears in field | One relevant announcement, no duplicates from multiple policy branches |
| A02 | Same person/position/area for 60 seconds (past every cooldown) | No repeated *identical descriptive* announcement solely due to timer |
| A03 | Same person with 2–5% bounding-box jitter | No left/right/approach chatter |
| A04 | Area hovers around danger threshold | Hysteresis prevents burst of enter/exit alerts |
| A05 | Person moves consistently into left region | One updated left cue after stable confirmation |
| A06 | Person moves consistently into right region | One updated right cue after stable confirmation |
| A07 | Person's box enlarges significantly and persistently | New relevant approach/escalation cue, bounded latency |
| A08 | Second person appears while first stationary | Second independently relevant announcement, not blocked by same-class global cooldown |
| A09 | Brief 1–3 inference-frame absence | No unnecessary new warning from track blip |
| A10 | Person gone long enough then reappears | New event after defined absence/TTL |
| A11 | Same person track ID changes unexpectedly | Re-identification/grace avoids obvious spam or documents limitation |
| A12 | Camera/head pans while people are stationary | No flood of false “person moved left/right” alerts; if not solvable state limitation |
| A13 | Person mistaken as dog transiently | Stable class confirmation; no ping-pong spoken labels |
| A14 | New imminent hazard approaches while previous person stationary | Urgent alert gets through, interrupts summary, not suppressed by same class |
| A15 | Persistent imminent collision condition with wearer moving | Escalation/reminder policy remains safe and explicitly tested; zero-repeat is not an unconditional safety invariant |
| A16 | Camera stale/disconnected or model thread stalls | Clear failure status and appropriate audible fault cue where possible |
| A17 | Voice muted / speaker unavailable | No fake “spoken safely” result; safety behavior documented and visible |

### Measuring the stationary test

Place Pi/camera on a stable mount, not worn. Record logs of `timestamp`, `track_id`, `class`, `direction`, `bbox_area_ratio`, `risk_state`, `event_type`, `emitted`, `suppression_reason`, with **no identity or raw images by default**. Count announcements by *event type* (not global total; fault alerts are allowed). Run at least 60 seconds with a single stationary volunteer and verify that the same descriptive alert does not repeat. Repeat with controlled lateral movement, approach, and leave/reenter. A human must monitor audio, not solely counters.

## P1: Voice / audio tests

| Test ID | Scenario | Proposed expected result |
|---|---|---|
| V01 | PipeWire source probe says JBL present | Recorder chooses correct source; no silent default fallback |
| V02 | API reports `recording` | Actual PCM capture has begun, not merely thread started |
| V03 | Start listening, speak “What can you see?” | Stable transcript/summary intent, correct action |
| V04 | Background noise or silence | `no_speech`/retry explanation without false action |
| V05 | Duplicate/transcription hallucination | Guardrail prevents unrelated `read` action |
| V06 | Vosk no speech / low confidence | User-friendly error, no stale previous answer |
| V07 | Voice command with JBL mic then JBL speaker | Human hears matching answer through headset |
| V08 | Danger during recording | Danger warning audible or clearly documented hardware limitation and safe fallback; no silent safety claim |
| V09 | Danger while TTS summary is playing | Danger takes priority without losing critical message |
| V10 | Bluetooth disconnect/reconnect | Explicit observable state; recovers safely |
| V11 | Audio engine increments spoken counter but headset silent | Classified as NOT audio-verified, bug remains open |
| V12 | Voice session cancellation/timeouts | No hung recorder or leaked temp WAV/mic lease |

**Latency evidence:** Capture timestamps for API start, microphone first sample, recording ended, STT complete, intent selected, text queued, audio playback start/end; human playback hearing is separately confirmed. Measure multiple trials, median and p95; do not manufacture a threshold before understanding hardware.

## P2: Egyptian banknote tests

- Dataset must distinguish **physical note identity/session** across train/validation/test splits; record front/back, design/version when known, class, image licensing and consent.
- Pilot 20 EGP / 100 EGP. Expand after measurable holdout performance.
- Include false-positive negatives: paper, receipts, printed pictures on phone, notebooks, plastic, blurred images, counterfeit-lookalike props, foreign denominations, unknown EGP class. Make no claim about counterfeit authentication.
- Include variable light, multiple backgrounds, blur, orientation, perspective, folded/partial notes, distance, occlusion.
- Measure per-class precision, recall, F1, confusion, unknown rejection rate, calibration, Pi CPU/latency and RAM. Determine thresholds from heldout data and clearly state sample size.
- Require repeated-frame agreement to speak a value; when uncertain, say “I cannot identify this banknote.” Do not repeat same note every few seconds in an unchanged view.
- Keep dedicated on-demand currency scan distinct from ambient mobility alerts where possible.

## P3: Low-light tests

- Standardized bright indoor, dim indoor and backlit scenes; measure frame rate, exposure time, blur, noise, YOLO confidence/recall and false alarms.
- Compare camera auto controls and temporary external diffused LED source in controlled supervised experiment.
- Record illumination rating/method, power source, thermal result and glare notes. Ensure no bright light aimed at eyes.
- Validate presence and capabilities of camera model; no assumption ordinary IMX708 can see IR effectively.

## P4: Deployment, reliability and rollback tests

1. `git status --short`, commit hash and patch diff before edit.
2. Identify actual test command from repo. `python -m compileall` is only a smoke/static check, not comprehensive validation.
3. Run relevant unit/integration tests on development machine; use mocks for camera/audio, avoid accidentally activating real SOS.
4. Build/install on Pi only after backup and explicit deployment plan; preserve secrets and existing data.
5. Verify systemd service: active, HTTP health, logs, camera frame freshness, audio sink, and graceful stop/restart behavior. Historical shutdown timeout deserves independent test.
6. Run 15–30 minute soak when possible: processed frames, stale frames, memory, CPU temperature, throttling, audio failures, and alert repetitions.
7. Validate actual on-Pi P0 and P1 cases with human present; report what could not be physically tested.
8. Document exact recovery: revert commit or restore backed-up files, restart, verify health and correct audio/detection.

## Baseline performance reference (historical, not current)

A prior Pi diagnostics snapshot reported ~29.6 capture fps, 7.3 inference fps, ~44.4 ms median NCNN inference, ~61.5 ms median frame-to-result, ~618 MB RSS, 49.05°C, no throttling. Compare using same workload/scene and **label the test environment**. Performance must not deteriorate silently; declare and justify tradeoffs.

## Suggested per-change results template

```markdown
### Change: <title>
- Commit / dirty tree / platform:
- Problem reproduced: yes/no; evidence:
- Root cause proven vs hypothesis:
- Files modified:
- Automated tests: passed __, failed __, skipped __; commands:
- Pi camera verified: yes/no; method:
- JBL microphone verified: yes/no; method:
- Human heard spoken output: yes/no; exact phrase:
- Stationary 60s identical-alert count: __
- Genuine escalation case: pass/fail/not tested
- System health and performance: values + setup:
- Safety regressions and blockers:
- Rollback steps:
- Next one action:
```

**Release criterion:** Do not declare the issue finished until tests match user experience. Even passing this plan does **not** qualify BASIRA as a sole mobility aid or certify its hazard detection.
