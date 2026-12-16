# BASIRA: Face Recognition — Hardware Evaluation Protocol (Phase 3, Task 5)

Status: **prepared, not run.** Face recognition stays **off** in `basira-full`
(`BASIRA_FACE_RECOGNITION=false`) until the criteria in §5 are met and you approve.

Tools (implemented and tested on the dev PC, not on the Pi):
* `BASIRA_FACE_EVAL_LOG=true`: the glasses append every identity event (track appeared,
  single recognition, name confirmed, name cleared and why) to
  `~/basira/data/face_eval/faces-<time>.jsonl`. Off by default; it contains enrolled names, so
  it stays on the Pi.
* `scripts/evaluation/face_eval.py record`: run on the Pi; the operator marks the start and end
  of each trial and who is in front; detector FPS and latency are sampled every 2 s.
* `scripts/evaluation/face_eval.py score`: false acceptance, false rejection, time to name,
  single-recognition errors, and detector performance with and without face recognition.

## 1. Consent and data

* Written consent from every participant, enrolled or not, stating: what is recorded (face
  embeddings for enrolled people; no images are stored by the evaluation log), where (the Pi
  only), and when it is deleted (at the end of the project, or on request).
* "Unknown" participants are never enrolled; only their presence is noted in the trial sheet.
* After the evaluation: `DELETE /faces/<id>` (or the app) for each enrolled participant, and
  delete `~/basira/data/face_eval/`.

## 2. Participants and enrolment

* At least **4 enrolled** people (ideally different ages, skin tones, one with glasses, one with
  a head covering) and at least **4 unknown** people.
* Enrol with the service stopped, in the same light as the first session, 15 frames each:

```bash
sudo systemctl stop basira
cd ~/basira/app
export BASIRA_PROFILE=basira-full BASIRA_RUNTIME_DIR=$HOME/basira/data BASIRA_MODELS_DIR=$HOME/basira/models \
       BASIRA_ENV_FILE=$HOME/basira/.env PYTHONPATH=$HOME/basira/app/src
~/basira/venv/bin/python -m basira.tools.register_face "Mona" "منى" --frames 15
```

## 3. Running a session (face recognition on for this session only)

```bash
# terminal 1: the glasses, with face recognition and the evaluation log for THIS run only
cd ~/basira/app
export BASIRA_PROFILE=basira-full BASIRA_RUNTIME_DIR=$HOME/basira/data BASIRA_MODELS_DIR=$HOME/basira/models \
       BASIRA_ENV_FILE=$HOME/basira/.env PYTHONPATH=$HOME/basira/app/src
BASIRA_FACE_RECOGNITION=true BASIRA_FACE_EVAL_LOG=true ~/basira/venv/bin/python -m basira

# terminal 2: the trial recorder
export BASIRA_API_TOKEN=$(sed -n 's/^BASIRA_API_TOKEN=//p' ~/basira/.env)
cd ~/basira/app
~/basira/venv/bin/python scripts/evaluation/face_eval.py record --out ~/basira/data/face_eval/S1_trials.csv
```

Nothing is written to `~/basira/.env`, so a restart of the service returns to face recognition off.

## 4. Trials

Each trial lasts **10 s**; the person enters the view after the trial starts. Distances are
tape-measured from the lens.

| Scenario | What | Trials per session (minimum) |
|---|---|---|
| `baseline` | face recognition on, nobody in view (detector cost reference) | 3 × 60 s |
| `single` | one enrolled person, frontal, 1 m, 1.5 m, 2 m, 3 m | each enrolled person × 4 distances |
| `unknown` | one unknown person, frontal, same distances | each unknown person × 4 distances |
| `lighting` | enrolled and unknown, 1.5 m: bright window light, warm lamp, dim room, backlit (window behind) | each person × 4 conditions |
| `angle` | 1.5 m: face turned 30° and 60°, looking down 20° | each person × 3 |
| `crossing` | two people (enrolled + enrolled, enrolled + unknown) walk past each other in front of the glasses | 10 |
| `group` | 2-3 people in view at once, mixed enrolled and unknown | 10 |

Three sessions on different days (S1 indoor, S2 another room, S3 outdoors in shade). Report each
session separately and pooled; any threshold change is made on S1 only, then frozen.

## 5. Proposed acceptance criteria (for you to agree before the run)

| Measure | Gate | Why this number |
|---|---|---|
| False acceptance per confirmation (wrong name spoken) | **0 errors in ≥ 300 confirmations**, including ≥ 100 during `unknown`, `crossing` and `group` trials | Naming the wrong person misleads a blind user. Zero errors in 300 shows the rate is below 1 % with 95 % confidence (rule of three: 3/300) |
| False acceptance per trial in `unknown` trials | 0 | A stranger must never be given a name |
| False rejection (enrolled, frontal, 1-2 m, good light) | ≤ 10 % | Missing a name is an inconvenience, not a hazard |
| False rejection (dim, 60°, 3 m) | reported, no gate | Expected to be high; the system should then say nothing |
| Time to name (frontal, 1-2 m) | median ≤ 2 s, p95 ≤ 4 s | 2-of-3 voting at 0.5 s rechecks |
| Detector inference FPS with face recognition on | ≥ 90 % of the baseline | Obstacle warnings must not slow down |
| Danger-warning latency during face trials | unchanged within 10 % (`/status` end-to-end p95) | Speech priority |

## 6. Scoring

```bash
~/basira/venv/bin/python scripts/evaluation/face_eval.py score \
    --events "$HOME/basira/data/face_eval/faces-*.jsonl" \
    --trials ~/basira/data/face_eval/S1_trials.csv --perf ~/basira/data/face_eval/S1_trials.csv.perf.csv \
    --out ~/basira/data/face_eval/S1_score.json
```

Copy only the score JSON off the Pi (it holds names; share it only with consenting participants'
agreement, or replace names with P1..Pn first).

## 7. What is not covered

Twins and look-alikes, masks and sunglasses, children, more than 3 people at once, and moving the
glasses fast (walking). These are listed as known limits in the readiness report.
