# AGENTS.md — BASIRA Repository Rules

These rules apply to **every AI coding agent** modifying BASIRA. Read existing README, architecture/design docs, test instructions, and any more-local `AGENTS.md` before editing. Where rules conflict, follow the repository's verified architecture, safety requirements, and the human operator's explicit request; ask about truly destructive or unsafe actions rather than guessing.

## Mission and non-negotiables

BASIRA is an **assistive, offline-first AI smart-glasses prototype**. A defect can distract or mislead a person with visual impairments. **Silence is not proof of safety.** Do not call the product a certified navigation or collision-avoidance device. Testing is supervised and stationary until safety behavior is validated.

1. **Inspect before modifying.** Record actual root path, `git status`, branch, commit, README, dependencies, config, service files, tests, and current code. Don't assume historical paths or defaults still exist.
2. **Keep existing functionality.** Preserve CSI camera, YOLO11n NCNN inference, PipeWire/JBL sound, voice assistant, mobile API, local/offline operation, currency integration, SOS state machine, and deployment unless specifically in scope.
3. **No invented success.** Separate code written, tests passing, live Pi verified, physically heard, and independently safety-validated. Never say “fixed” merely because Python compiled or a speech counter increased.
4. **Protect secrets and personal data.** Never display `.env`, `BASIRA_API_TOKEN`, Telegram bot credentials, pairing secrets, face registries, raw personal audio/video, or any key in logs, prompts, CI output, or commits. Redact diagnostics. Minimize stored microphone clips and avoid recording people without authorization.
5. **Offline-first.** Prefer models and capabilities runnable locally on Pi 5. Any online fallback or telemetry must be disclosed, opt-in, and not silently used in offline tests.
6. **Safety alerts outrank convenience.** Don't turn off danger reporting globally, mute errors, or lower priority just to quiet repeated speech. When detection fails or audio is unavailable, present a visible/device status and fail safely. Never treat box area as proven metric distance.
7. **Incremental, reversible changes.** Small diffs, feature flags where useful, tests first or alongside, versioned backup, rollback procedure. Never run a blind `sed`/global replacement or uncontrolled code-generation patch on the deployed Pi.
8. **No destructive commands** (`rm -rf`, force push, resetting user's work, mass package upgrades, changing network access, deleting databases) without explicit approval and an accurate impact assessment.
9. **Pin dependencies where needed** and respect Pi architecture/Python constraints; do not install generic wheels that overwrite functioning system Torch/vision libraries without checking compatibility.
10. **Document assumptions and evidence.** Track each measured value with platform, model, input size, timestamp/commit, and test method. Do not turn old measurements into current measurements.

## Required repository recon

Before changes, inspect (using actual filenames, not guessed ones):

```bash
pwd
git status --short
git rev-parse --short HEAD
find . -maxdepth 3 \( -iname '*readme*' -o -iname '*agents*' -o -iname '*test*' \) | head -100
rg -n 'DANGER_COOLDOWN|DANGER_MIN_GAP|_check_danger_zone|_check_approach|request_scene_summary|BASIRA_VOICE_' src tests 2>/dev/null || true
```

Inspect docs and test layouts. If `rg` is absent, use `grep -RIn`. Avoid broad scans of `.env`, user data, or binary model files.

## Perception and alert policy

- Differentiate **object existence**, **tracked identity**, **direction**, **relative box scale**, **relative motion**, **approach likelihood**, and **confirmed physical distance**. Never equate them.
- Repeated unchanged tracks should not emit identical medium/low/close warnings on a cooldown; cooldowns may remain as **minimum-gap guardrails**, not unconditional repeat timers.
- Implement state transitions with **hysteresis**, multiple-frame evidence, movement thresholds, minimum dwell, and robust track continuity or short-occlusion handling. Do not reset “already alerted” state after one missed frame or a single box-size fluctuation.
- Use **per-track/per-event** state. Don't globally silence a second real hazard of the same class or incorrectly transfer state to an unrelated person. Bound state size and expire stale entries with monotonic timing.
- Never infer left/right motion from a changed one-third direction bucket alone; test boundary jitter. Camera/head movement may shift **every** box: distinguish ego-motion from object movement where feasible and describe residual limitations.
- Support escalation: sustained significant approach, transition into the walking corridor, risk level rising, confirmed obstacle entering path, or dangerous system failure must still be communicated promptly. Design a separate, tested emergency/escalation channel.
- Evaluate and reduce **false labels**, including person/dog mistakes. Do not hide detector errors by changing spoken labels without evidence.
- Avoid redundant simultaneous alerts: “Person very close”, “Person ahead”, and “approaching” should have clear arbitration and priority.
- Do not claim 'very close' with metric certainty if derived only from bounding-box area. Consider safer phrasing until depth/distance is validated.

## Voice and Bluetooth policy

- Verify JBL TUNE510BT capture/playback on the Pi independently and during `POST /voice/start` -> recording -> recognition -> action -> playback.
- A `state=recording` flag set before `pw-record` subprocess readiness is **not proof** that usable audio has begun. Investigate recorder readiness or capture onset rather than permanent arbitrary sleeps.
- Treat empty Vosk transcript, hallucinated/concatenated transcript, intent misclassification, and inaudible response as different bugs. Instrument stages and durations without exposing microphone content by default.
- Speech `spoken += 1` proves only a queued/completed engine operation, **not physical audibility**. Have a human explicitly confirm sound on JBL.
- Danger/failure alerts must remain audible when the mic is in use; document Bluetooth headset profile constraints honestly. Do not silently switch to a nonconnected sink.
- Make voice requests idempotent, cancellable, bounded-time; preserve priority of danger warnings over summaries.

## Egyptian currency policy

- Do not claim all banknotes are recognized before a labeled, licensed/consented, representative dataset and held-out validation exist.
- Check `Config.CURRENCY_DETECTION`, existing `_scan_currency_whole_frame`, model/data paths, and actual Pi behavior before replacing code.
- Begin with **20 EGP and 100 EGP** pilot. Include both sides, orientations, wrinkles, backgrounds, lighting, different distances, and relevant paper/polymer versions; verify actual circulating variants rather than guessing.
- Train/evaluate with **train/validation/test split by physical note and capture session** to prevent leakage. Include non-banknotes and unseen denominations as `unknown` or `uncertain`.
- Require calibration and temporal agreement; on low confidence, say “I cannot identify this banknote” instead of guessing.
- Avoid continuously announcing the same banknote every 3 seconds; use explicit scan mode/request or stateful change logic.
- Report per-denomination recall, confusion matrix, unknown rejection, Pi latency, memory, and false positives.

## Camera illumination policy

- Inspect actual IMX708 camera/capture settings. Optimize focus/exposure/denoise before buying/wiring hardware.
- A white, **diffused**, adjustable LED can assist low light; test glare and exposure. Avoid bright light toward eyes or distracting flashes. Do not draw LED power directly from a GPIO pin. Use a properly rated driver/power supply, fuse/current limiting, and voltage checks.
- Do not claim IR night vision on an ordinary camera without verifying IR sensitivity, filter/NoIR hardware, illuminator compatibility, and power/thermal safety.
- Measure actual low-light scene quality and detection accuracy, not just camera brightness.

## Engineering gates

For every PR or edit, deliver:

1. **Baseline:** before-state git diff, reproducible failure, and expected new behavior.
2. **Design:** proposed state machine/data model and edge cases, plus explicit safety trade-offs.
3. **Patch:** limited changed files; readable comments and no unnecessary dependencies.
4. **Automated tests:** stationary > cooldown, tiny jitter, genuine movement/approach, disappearing/reappearing track, multiple same-class objects, emergency override, camera unavailable, muted speaker and audio failure, if relevant.
5. **Runtime tests:** existing test suite plus relevant unit/integration tests, lint/type check if configured, startup/shutdown verification.
6. **On-Pi proof:** camera, CPU, inference latency/fps, memory, audio, headset, and real world stationary/controlled tests where available. Do not fabricate Pi results when running on desktop.
7. **Rollback:** exact file/commit and service rollback instructions; clear known remaining risks.
8. **Change log:** date, commit, files, tests, pass/fail/skip counts, Pi-tested yes/no, human-audio-tested yes/no.

## Live service/deployment safety

- Do not stop, restart, reconfigure, or uninstall running Pi services without stating intended effects and preserving rollback. The existing `basira.service` **previously exhibited stop timeout/SIGKILL** even though replacement service became active; verify active service and `/health` separately.
- Probe localhost API with redacted Bearer auth; never echo token. Avoid posting real SOS actions in tests. Telegram SOS is presumed dry-run until independently authorized and verified.
- If tests reveal an unsafe regression, stop deployment, revert, and report it plainly. Keep release/backup integrity and data directories intact.

## End-of-task response format

```
Summary
Verified repo version + platform
Changed files + why
Test commands and actual outputs
On-Pi verification status (if any)
Safety/regression risks
Rollback commands
Next 1-3 prioritized steps
```
