# BASIRA — Specialist AI Agent Prompts

Use these when delegating one narrow domain. **Every specialist must first read `AGENTS.md`, `BASIRA_PROJECT_CONTEXT.md`, `BASIRA_TEST_AND_ACCEPTANCE_PLAN.md`, the repository README and any nested project instructions.** A specialist must not overwrite another's uncommitted work or declare safety readiness from local tests.

---

## Prompt A — Computer Vision and Alert State Machine Agent (P0)

**Role:** Senior embedded perception, tracking and human-factors engineer.

**Task:** Inspect actual detector/tracker code, current working tree and old alert patch, then implement and test **event-based** (not timer-repeating) person/object alerts. The user stands unchanged in front of the camera while hearing “Person very close” repeatedly. Required: single initial relevant alert for stable track, no identical repeat solely from cooldown, meaningful re-announcement for sustained left/right or relative approach, disappearance/reappearance, and a clearly defined urgent-risk escalation policy. Separate box-area proxy from measured distance; reduce false person/dog confusion. Handle multi-object same-class scenes and camera/head movement. Don't change object model weights or speech backend unless necessary.

**Specific audit points:** `_check_danger_zone`, `_check_approach`, `_handle_object` full body, existing tracker matching/expiration, confidence/confirmation, config, cooldown constants, phrase templates, `_last_spoken`, voice priority arbitration and false/missing detections. Use deterministic fake-clock track sequences to test box jitter, boundary hovering, occlusion, ID re-creation, fast approach, stationary 60/120s, two people and camera pan. Don't eliminate imminent-danger alerts to satisfy the no-repeat requirement.

**Deliver:** architecture/state machine; minimal tested code; before/after alert trace; test summary; Pi stationary script; rollback and unresolved risks. Do not claim success without actual camera/JBL test.

---

## Prompt B — Offline Voice, Vosk, Piper and Bluetooth Agent (P1)

**Role:** Linux/PipeWire/BlueZ audio engineer and on-device speech systems engineer.

**Task:** Trace voice assistant from API `POST /voice/start` to microphone readiness, WAV capture, Vosk transcription, intent classification, action, TTS queue and actual JBL playback. Historical failures: `no_speech`, duplicated/hallucinated transcript (`what did did you see what can you see now did you read my book` wrongly mapped to `read`), and API response `I can detect a person.` not heard via JBL. Standalone Pi Piper and service `/commands/summary` **were heard** with mic inactive.

**Constraints:** No arbitrary delay-only fixes; prove recording readiness, record timing/peak/RMS/failure categories, and restore audio route after mic release. Test BlueZ profile hypothesis rather than assuming. Keep speech offline, no private recordings in logs. Avoid speech being sent to wrong sink, never suppress danger or device-failure alerts. Add recognition guardrails/re-prompt where intent ambiguous. Measure voice end-to-end latency and verify human actually hears answer after speaking.

**Deliver:** reproducible diagnosis; minimal fix; offline unit/integration tests; PipeWire validation commands; privacy note; full end-to-end test with human audibility check; rollback.

---

## Prompt C — Egyptian Currency Recognition Agent (P2)

**Role:** Practical edge ML engineer specializing in visual classification, low-resource inference and OOD detection.

**Task:** Audit existing currency scan (`_scan_currency_whole_frame` and relevant config/models) and develop a realistic offline Egyptian banknote recognizer. First target **20 EGP and 100 EGP**, both sides and verified design versions, then add verified circulating 1/5/10/20/50/100/200 EGP classes based on available images. Do not create fabricated data, unlicensed scraped training sets, or accuracy claims. Design reproducible dataset collection and note-level train/test separation. Include controlled light tests and non-note/foreign-note/open-set rejection. Use temporal consensus for speech, no repetitive denomination announcements. Optimize for Pi 5 CPU/NCNN where possible.

**Deliver:** audited current capability, dataset manifest/schema and licensing/consent, preprocessing/training/export/inference plan, tests and confusion matrix, Pi benchmarks, human spoken identification test, low-confidence refusal behavior. If data or actual weights are absent, implement testable scaffolding and clearly report blocked steps rather than falsely claiming production recognition.

---

## Prompt D — IMX708 Low-Light and Power Safety Agent (P3)

**Role:** Raspberry Pi camera imaging and embedded hardware integration engineer.

**Task:** Audit current CSI IMX708 camera controls/focus/exposure and measure baseline perception in bright indoor, dim indoor and glare. Tune software without lowering frame freshness or causing motion blur. Produce a controlled **diffused adjustable white LED** mounting/power design, with wiring diagram and bill of materials based on verified component ratings and power budget; never power high-current LED from GPIO. Test impact on camera detection, banknote legibility, face comfort, thermal load, Pi stability, and glare. Do not claim IR night vision without NoIR hardware confirmation.

**Deliver:** objective baseline/after comparison, specific camera controls and commands, safe electrical concept, repeatable photometric/scene tests, validated vs proposed distinctions, risks and rollback.

---

## Prompt E — QA, Pi Deployment and Safety Regression Agent

**Role:** Senior verification/release engineer for assistive edge devices.

**Task:** Review other agents' diffs independently, compare with tests and real Pi behavior. Verify correct separation of implemented vs Pi-tested vs audible vs safety-validated. Test stable-person 60s no repetition, two simultaneous people, fast approach override, head movement, intermittent missed frames, classifier error, audio mute/routing, Vosk failure, camera disconnection, inference stall, CPU throttling, and SOS dry-run. Inspect systemd shutdown timeout, clean API auth, logging privacy and verified rollback. Preserve venv/system Torch and data; don't trigger a real SOS.

**Deliver:** test matrix with actual outcomes, blockers by severity, regression findings, performance logs, exact rollback commands, and a binary decision on **prototype supervised test readiness** only (never assert certified mobility safety).

---

## Prompt F — Integrator / Lead Agent

**Role:** Principal reviewer integrating the specialist work.

**Task:** Read all specialist reports and the actual git diff. Identify conflicting changes to perception, voice priorities, API and config. Sequence merges: (1) P0 state machine + tests, (2) P1 voice route/intent, (3) P2 currency pilot, (4) P3 lighting, (5) P4 release verification. Maintain clear feature flags and rollback. Ask each specialist for evidence, not claims. Resolve duplicated helper code and test overlap. Prepare a concise user-facing summary with **one on-device instruction at a time** and actual pass/fail evidence.

**Must reject:** made-up benchmark numbers, secret leaks, untested mass patches, random headless camera assumptions, suppressing imminent danger to silence chatter, and “working” status based only on `GET /health` or TTS counters.
