# BASIRA: graduation demonstration checklist

Use this list on the day of the demo. Each claim is marked with the evidence behind it:

- **LIVE**: you can show it working on the glasses in front of the committee.
- **PC**: measured on the development PC. This is not a Raspberry Pi result.
- **SCRIPTED**: a repeatable software test using hand-written model outputs. It tests the decision logic only.
- **PI-PENDING**: no measurement on the Raspberry Pi yet. Do not state a number for it.

## 1. Before the committee arrives (30 minutes before)

- [ ] Pi 5 is powered from the official 27 W supply. Run `vcgencmd get_throttled`: the result must be `0x0`.
- [ ] `systemctl status basira` reports active, and `journalctl -u basira -n 30` shows no errors.
- [ ] The JBL speaker is paired and the startup phrase is audible.
- [ ] The phone (Android, Expo Go) has the BASIRA app open and paired. Tap **Connect** once.
- [ ] In the app, open **Demonstration view → Show diagnostics**. The badge must read **LIVE** (green).
  If it reads RECORDED, SIMULATED or UNVERIFIED, the service is not using the CSI camera.
  Fix that before you start, because the panel will tell the committee the truth.
- [ ] Confirm the panel shows the model name, `416 px`, and a real FPS and latency (not "not measured").
- [ ] SOS is still in dry-run mode (`BASIRA_SOS_DRY_RUN=true` in `~/basira/.env`, or unset, which also means dry run).
- [ ] If you will show the experimental hazard model: `BASIRA_HAZARD_MODEL` is set in `~/basira/.env`, and the
      panel's Models section lists it as **experimental**. If you will not show it, leave the variable unset
      (that is the default and the rollback).

## 2. What you can show live

| # | Demonstration | What the committee sees | Evidence |
|---|---|---|---|
| 1 | A person walks into view, then close | "Someone is ahead of you", then "Danger! Person is very close, stop immediately". The panel shows the box, track ID and *reason* | LIVE |
| 2 | Two people close at once | Both danger warnings, with no cooldown delay between them | LIVE · SCRIPTED (0.0 s) |
| 3 | Someone walks towards the wearer | "Caution! Person approaching ahead", with the reason "box growing in the walking path: time to contact … s" (a time from box growth, not a distance) | LIVE · SCRIPTED (0.53 s for a car) |
| 4 | Hold a chair still in view | One announcement, not repeated every frame. The track ID stays the same | LIVE · SCRIPTED |
| 5 | Ask "What can you see in front of me?" (one tap) | An English answer built only from confirmed detections, e.g. "I can detect two people and a chair." The panel shows question, answer and timings | LIVE |
| 6 | Bring a person close *while* a question is being recorded | The danger warning is still spoken. Safety comes first | LIVE · tested in `test_voice_assistant.py` |
| 7 | Point at an empty wall | "I don't detect any objects I know. That does not mean the path is clear" | LIVE |
| 8 | Stairs, a traffic cone or a bin (only if the hazard model is on) | A dashed box marked "?" in the panel, spoken as "Possible stairs" and never as a danger. Do not demonstrate poles, guard rails or manholes: they failed the gate and are never spoken | LIVE (experimental) |
| 9 | Unplug the camera, or stop the service | The badge goes stale and red ("Values below are NOT current"). The app never shows old boxes as current | LIVE |

## 3. Claims you may make, and the ones you must not

**Supported:**

- "On 1,000 held-out COCO images, YOLO11s finds more near hazards than YOLO11n: 79.3 % against 72.7 % on clean images,
  and it is ahead in every degraded condition we tested." **PC** (PyTorch, 416 px). Its speed on the Pi is **PI-PENDING**.
- "The new tracking and alert logic removed the repeated warnings caused by class flicker, boundary jitter and duplicate
  boxes. It also announces a second critical hazard without waiting for a cooldown." **SCRIPTED**, comparing the old and new code on identical sequences.
- "We found that the public ROD obstacle dataset leaks between its splits. About 17 % of its test images are copies of
  training photos, and 35 % have a related image in training. We re-split it by photo, video, session and pixel similarity." **PC**
- "The hazard specialist is a separate model. The YOLO11n that detects people and vehicles was never retrained, so it cannot
  have forgotten anything." **PC**
- "On a leak-free held-out test split, the hazard specialist detects stairs with precision 0.84 and recall 0.78. Eight of its
  eleven classes pass our gate. Poles, guard rails and manholes do not, so the glasses never speak them." **PC** (photographs, not the glasses' camera)
- "The diagnostics view shows only what the glasses actually computed, and it labels where the frames came from."

**Not supported. Do not say these:**

- That BASIRA is safe for independent navigation. It has not been validated in the real world.
- That a clear path, or "no obstacles", means it is safe to walk.
- Any distance in metres. The system uses relative size and box growth, not calibrated depth.
- Any Raspberry Pi latency, FPS, CPU or temperature for **YOLO11s** or the **hazard specialist**. These are PI-PENDING until
  `scripts/deploy/run_graduation_benchmark.sh` has been run and copied back.
- Any accuracy figure on the glasses' own footage (the field dataset is not recorded or annotated yet).
- Spoken-warning latency through the Bluetooth speaker (not measured end to end).

## 4. Hardware tests still incomplete (state these openly)

| Test | Status | How to complete it |
|---|---|---|
| Pi 5 latency, FPS, CPU, RAM and temperature: YOLO11n vs 11s vs 11n + hazard | **PI-PENDING** | `bash scripts/deploy/run_graduation_benchmark.sh` (steps 3–4) |
| Accuracy on the Pi's NCNN models (same images as on the PC) | **PI-PENDING** | Same script, step 5 |
| Alert → audio start on the Pi | **PI-PENDING** | Same script, step 6 |
| 30-minute CSI camera soak (thermal throttling) | **PI-PENDING** | Same script, step 7 |
| Field footage: per-class P/R, critical FNR, false warnings per minute | **NOT STARTED** | `scripts/evaluation/field_dataset.py` (record → extract → annotate → score) |
| Bluetooth speaker delay and HFP profile switching | **NOT MEASURED** | Requires a microphone recording of the speaker. No script exists |

## 5. If something goes wrong during the demo

- **No speech:** check the speaker connection, then `systemctl restart basira`. The phone panel still shows detections.
- **The badge is not LIVE:** say so. The panel is designed to show it, and you should not hide it.
- **The experimental model misbehaves:** remove `BASIRA_HAZARD_MODEL` from `~/basira/.env` and run
  `sudo systemctl restart basira`. The system is back to the original YOLO11n-only behaviour.
