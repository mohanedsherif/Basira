# BASIRA: Raspberry Pi Feature Validation Plan

Date: 2026-12-16. For release `74fb463` (`basira-full`) on the Raspberry Pi 5. **Nothing in this
file was executed by the audit.** Run one feature at a time, record results in
`~/basira/data/validation/`, and roll back after each unless the feature passed.

Rules: SOS stays in dry run except in §9 (explicit approval + consenting recipient). No paid OCR
call without approval of cost and images (§2). Spoken metres stay off (§8 measures only). Face tests
only with consenting adults (§5). Never print the API token or bot token.

---

## 0. Common preparation (Pi, Bash)

```bash
# 0.1 Backup the configuration (once per feature test) and create the results folder
STAMP=$(date +%Y%m%d_%H%M%S)
cp -p ~/basira/.env ~/basira/.env.bak_$STAMP
mkdir -p ~/basira/data/validation && chmod 700 ~/basira/data/validation
echo "backup: ~/basira/.env.bak_$STAMP"

# 0.2 Helpers (paste into the shell; nothing is printed that contains a secret)
set_flag() {   # set_flag NAME VALUE  -> edits ~/basira/.env in place
  if grep -q "^$1=" ~/basira/.env; then sed -i "s|^$1=.*|$1=$2|" ~/basira/.env; else echo "$1=$2" >> ~/basira/.env; fi
  grep "^$1=" ~/basira/.env
}
restart_basira() { sudo systemctl restart basira && bash ~/basira/app/scripts/deploy/health_gate.sh; }
api() {        # api GET|POST|DELETE /path [json]
  local tok; tok=$(grep -m1 '^BASIRA_API_TOKEN=' ~/basira/.env | cut -d= -f2-)
  curl -s -X "$1" -H "Authorization: Bearer $tok" -H 'Content-Type: application/json' \
       ${3:+-d "$3"} "http://127.0.0.1:8765$2"; echo
}
bas() {        # run a Basira tool with the service's settings (service must be STOPPED for camera tools)
  ( cd ~/basira/app && BASIRA_ENV_FILE=~/basira/.env BASIRA_PROFILE=basira-full \
    BASIRA_RUNTIME_DIR=~/basira/data BASIRA_MODELS_DIR=~/basira/models PYTHONPATH=~/basira/app/src \
    ~/basira/venv/bin/python "$@" )
}

# 0.3 State before any change
api GET /status | python3 -m json.tool | head -40
api GET /diagnostics | python3 -c "import json,sys; d=json.load(sys.stdin); print(json.dumps({k:d.get(k) for k in ('detector','distance','performance')}, indent=1))"
grep -E '^BASIRA_(OCR_PROVIDER|FACE_RECOGNITION|DEPTH_ESTIMATION|CLOTHING_COLOR_ENABLED|CURRENCY_DETECTION|DISTANCE_MODE|SOS_DRY_RUN)=' ~/basira/.env
ls -l ~/basira/data/faces 2>/dev/null; ls -l ~/basira/data/camera_calibration.json 2>/dev/null
vcgencmd measure_temp; vcgencmd get_throttled
```

**Rollback (any feature):**

```bash
cp -p ~/basira/.env.bak_<STAMP> ~/basira/.env && restart_basira
```

### 0.4 Performance sampler (used by every section)

```bash
cat > ~/basira/data/validation/perf_sample.py <<'PY'
"""perf_sample.py NAME SECONDS: sample /diagnostics every 2 s -> NAME.jsonl, then print a summary."""
import json, os, statistics, subprocess, sys, time, urllib.request
name, seconds = sys.argv[1], float(sys.argv[2])
tok = next(l.split('=', 1)[1].strip() for l in open(os.path.expanduser('~/basira/.env')) if l.startswith('BASIRA_API_TOKEN='))
out = os.path.expanduser(f'~/basira/data/validation/{name}.jsonl')
rows, end = [], time.time() + seconds
with open(out, 'w') as fh:
    while time.time() < end:
        req = urllib.request.Request('http://127.0.0.1:8765/diagnostics', headers={'Authorization': 'Bearer ' + tok})
        p = json.load(urllib.request.urlopen(req, timeout=5)).get('performance', {})
        p['throttled_raw'] = subprocess.run(['vcgencmd', 'get_throttled'], capture_output=True, text=True).stdout.strip()
        p['t'] = time.time(); rows.append(p); fh.write(json.dumps(p) + '\n'); time.sleep(2)
def med(k):
    v = [r[k] for r in rows if isinstance(r.get(k), (int, float))]
    return round(statistics.median(v), 2) if v else None
print(name, {k: med(k) for k in ('inference_fps', 'latency_median_ms', 'latency_p95_ms', 'e2e_median_ms',
                                  'e2e_p95_ms', 'cpu_system_percent', 'rss_mb', 'temperature_c', 'stale_results')})
print('throttled flags seen:', sorted({r['throttled_raw'] for r in rows}))
PY
# Baseline with no extra feature (camera pointed at a normal scene with people), 5 minutes:
python3 ~/basira/data/validation/perf_sample.py baseline 300
```

General acceptance for **every** feature: with the feature on, `inference_fps` ≥ 95 % of baseline,
`e2e_p95_ms` ≤ baseline + 10 %, `stale_results` not increasing faster than baseline, temperature
< 80 °C with no throttling flag (`get_throttled` = `0x0`) over 15 minutes, no traceback in
`journalctl -u basira -n 300 --no-pager`. Danger warnings: the danger-zone test of the hardware
checklist (person walking to 1 m in front of the camera) still produces "Danger" within 1 s.

---

## 1. Clothing colour

```bash
set_flag BASIRA_CLOTHING_COLOR_ENABLED true
restart_basira
journalctl -u basira -n 60 --no-pager | grep -i "Clothing color"     # banner: Clothing color (prototype)=on
python3 ~/basira/data/validation/perf_sample.py clothing_on 300
# During the scenes: record what was spoken and the stable colours per track
api GET /detections | python3 -c "import json,sys; [print(b['track_id'], b['label'], b.get('clothing')) for b in json.load(sys.stdin)['boxes'] if b['label']=='person']"
api GET /diagnostics | python3 -c "import json,sys; [print(a) for a in json.load(sys.stdin)['alerts'] if 'clothing' in str(a).lower()]"
```

**Channel sanity check first:** a person in a plain **red** top, then a plain **blue** top, 4-5 m away
(whole body), daylight. Red must never be reported as blue or vice versa; otherwise stop (pixel order).

**Matrix** (`BASIRA_COMPLETE_FEATURE_AUDIT.md` §1): 11 colours × 4 lighting conditions × 3
distances (1.5, 2.5, ≥ 4.2 m), single person; 20 two-person and 10 three-person scenes; 30
patterned/mixed negatives. Log each sample in `~/basira/data/validation/clothing.csv`:
`scene_id,light,distance_m,people,true_upper,true_lower,spoken_upper,spoken_lower,track_id,correct_person`.

**Acceptance:** per kept colour precision ≥ 90 %; wrong-person attribution 0 in multi-person scenes;
claim on patterned negatives ≤ 10 %; never spoken within 3 s after a danger warning; general
performance acceptance. Colours that fail are excluded or the feature stays off.

**Rollback:** `set_flag BASIRA_CLOTHING_COLOR_ENABLED false && restart_basira`.

---

## 2. Cloud OCR (features 2-4: English/Arabic printed, handwriting, mixed)

Sections are numbered by feature; this section covers features 2, 3 and 4.

### 2.1 Corpus capture on the Pi (no network, no cost)

```bash
sudo systemctl stop basira                       # Picamera2 has one owner
mkdir -p ~/ocr_corpus && chmod 700 ~/ocr_corpus
bas scripts/deploy/capture_ocr_burst.py --name printed_en_sign_01 --out ~/ocr_corpus --bursts 1
# ...repeat per item, naming by category (see the table below)...
sudo systemctl start basira && bash ~/basira/app/scripts/deploy/health_gate.sh
python3 -c "import json; [print(json.dumps({k:r.get(k) for k in ('name','capture_ms','autofocus','autofocus_ms','switch_ms','interruption_ms','fresh')})) for r in map(json.loads, open('$HOME/ocr_corpus/bursts.jsonl'))]"
```

| Category (`category` in manifest) | Minimum items | Notes |
|---|---|---|
| `printed_en` | 20 | signs, labels, documents, 15-60 cm |
| `printed_ar` | 20 | include diacritics on ≥ 5 |
| `handwritten_en` | 15 | ≥ 3 writers |
| `handwritten_ar` | 15 | ≥ 3 writers |
| `mixed` | 15 | Arabic and English on the same line on ≥ 8 |
| `numbers` | 15 | dates, prices (EGP, decimals), phone numbers |
| `low_light` | 10 | < 50 lux |
| `blurred` | 10 | hand movement during capture |
| `no_text` | 10 | walls, floors, blank pages |

Ground truth: `~/ocr_corpus/manifest.json` in the format of `benchmarks/ocr_corpus/manifest.example.json`
(three `files` per burst). Images are personal data: keep them off git, delete after the study.

### 2.2 Recognition benchmark (Windows, **costs money: only after approval**)

```bat
:: copy the corpus from the Pi (Windows cmd)
scp -r <user>@<pi-address>:ocr_corpus D:\ocr_corpus
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
:: free: checks the corpus and the script with a stand-in model (numbers are NOT results)
.venv\Scripts\python benchmark.py --corpus D:\ocr_corpus --variants 3:high:2304 --out results\dry.json --dry-run
:: paid: real OpenAI calls (prints the number of calls first). Set OPENAI_API_KEY in this window only.
set /p OPENAI_API_KEY=OpenAI key (input visible; clear the window after):
.venv\Scripts\python benchmark.py --corpus D:\ocr_corpus --variants 3:high:2304 1:high:2304 --out results\cloud_benchmark.json --yes
set OPENAI_API_KEY=
```

### 2.3 End-to-end on the glasses (iPhone; Android needs a publicly trusted backend, roadmap B6)

```bat
:: Windows: local HTTPS backend (prompts for the key with hidden input)
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
.venv\Scripts\python run_local.py --host <PC Wi-Fi IP> --cert %USERPROFILE%\basira-local-tls\basira-ocr.pem --key %USERPROFILE%\basira-local-tls\basira-ocr-key.pem
```

```bash
# Pi
set_flag BASIRA_OCR_PROVIDER mobile_cloud
restart_basira
api GET /ocr/capabilities | python3 -m json.tool        # mode mobile_cloud; phone presence "ready" once the app is open
python3 ~/basira/data/validation/perf_sample.py ocr_idle 120
api POST /ocr/request '{"english": false}'              # or the app's Read button
api GET /diagnostics | python3 -c "import json,sys; o=json.load(sys.stdin)['ocr']; print(json.dumps({k:o.get(k) for k in ('mode','worker_presence','still_capture_pauses_ms','last_job')}, indent=1, ensure_ascii=False))"
```

**Metrics (definitions):**

* **CER** = Levenshtein distance over characters / reference length, after NFC normalisation and
  whitespace collapsing; Arabic reported twice (with and without diacritics). **WER** = word-level
  Levenshtein / reference words.
* **Capture latency** = request → images attached (`timings_ms.capture`). **Recognition latency**
  = backend `model_ms`. **Total reading latency** = button press → first word heard (stopwatch +
  log timestamps). **OCR camera interruption** = `still_capture_pauses_ms`. **Speech accuracy** = a
  listener (native Arabic speaker for Arabic) transcribes what Piper said; word accuracy against the
  recognised text, and whether each line used the right voice.
* **Invention rate** = words in the output not present in the reference (excluding `[?]`).

**Acceptance (per category, reported separately):**

| Category | CER | Other |
|---|---|---|
| printed_en | ≤ 2 % | numbers/prices exact ≥ 98 % |
| printed_ar | ≤ 5 % | reading order correct on 100 % of lines |
| mixed | ≤ 5 % | correct voice per script (after roadmap B5) |
| handwritten_en | ≤ 10 % | else documented as unsupported |
| handwritten_ar | ≤ 15 % | else documented as unsupported |
| no_text | — | `no_text` on 10/10; invention rate 0 |
| all | — | total latency p95 ≤ 10 s; camera interruption p95 ≤ 2.5 s; detection resumes (`inference_fps` back to baseline within 3 s); danger warning during a reading interrupts the reading |

**Rollback:** `set_flag BASIRA_OCR_PROVIDER pi_easyocr && restart_basira`; stop `run_local.py`
(Ctrl+C); delete `~/ocr_corpus` and `D:\ocr_corpus` after the study.

---

## 5. Face recognition (consenting adults only)

Participants: ≥ 5 enrolled (each signs a consent note: purpose, storage on the glasses, deletion on
request) and ≥ 10 non-enrolled. No minors. No photographs kept outside the embeddings.

```bash
set_flag BASIRA_FACE_RECOGNITION true
sudo systemctl stop basira
bas -m basira.tools.register_face "Participant A" "المشارك أ" --frames 15    # repeat per participant
ls -l ~/basira/data/faces && chmod 600 ~/basira/data/faces/*.npz
sudo systemctl start basira && bash ~/basira/app/scripts/deploy/health_gate.sh
api GET /faces
python3 ~/basira/data/validation/perf_sample.py face_on 300     # with 1-3 people in view
```

Trials (log in `face.csv`: `trial,person,enrolled,light,angle_deg,distance_m,glasses,occlusion,people_in_view,spoken_name,correct`):
each enrolled person × {daylight, indoor, dim} × {0°, 30°, 60° yaw} × {1, 2, 3 m} × {glasses/no glasses};
each non-enrolled person × the same lighting and distances; 10 two-person scenes in the **same third**
of the view (identity-swap test, GAP-FACE-03).

**Metrics:** false acceptance rate (non-enrolled named, or enrolled named wrongly) per trial;
false rejection rate (enrolled not named within 5 s); identity swaps in two-person scenes.

**Acceptance:** FAR = 0 over ≥ 200 impostor trials (95 % upper bound ≈ 1.5 %); FRR ≤ 20 % frontal at
1-2 m; 0 identity swaps (needs roadmap C4 first); performance acceptance.

**Deletion check:** `api DELETE /faces/Participant_A` → `ls ~/basira/data/faces` no longer lists it,
and the person is no longer named within 5 s.

**Rollback:** `set_flag BASIRA_FACE_RECOGNITION false && restart_basira`; delete all participant
files: `rm ~/basira/data/faces/*.npz` (only after confirming the list).

---

## 6. Egyptian currency

No validation of the existing heuristic for users: it has no denomination (GAP-CUR-01). Optional
false-positive measurement only:

```bash
set_flag BASIRA_CURRENCY_DETECTION true && restart_basira
# 10 minutes in a room with books, boxes and posters, NO banknote in view. A listener counts every
# "Banknote ..." phrase (spoken text is not written to the journal, so it cannot be grepped).
set_flag BASIRA_CURRENCY_DETECTION false && restart_basira
```

Acceptance for the **future model** (roadmap D1): per-class precision ≥ 98 %, recall ≥ 90 %, false
acceptance on negatives ≤ 1 %, zero 10×-denomination confusions on the glasses test set.

---

## 7. Depth and obstacles (after roadmap C1, supervised only)

```bash
set_flag BASIRA_DEPTH_ESTIMATION true
set_flag BASIRA_DEPTH_THREADS 1
restart_basira
journalctl -u basira -n 80 --no-pager | grep -i "\[Depth\]"   # "TFLite model loaded ... input=(256, 256)"
python3 ~/basira/data/validation/perf_sample.py depth_on 600
```

Stationary phase (wearer standing still, a helper places objects): 20 placements each of a wall at
1/2/3 m, a chair, a box 40 cm high, a pole, a glass door, plus 20 empty-corridor periods of 30 s.
Supervised walking phase (helper holds the wearer's arm, clear route, ≤ 0.5 m/s): 10 runs of 20 m
in a corridor with 3 placed obstacles each, 10 runs with none. Record every "Obstacle …" phrase
with time and the true state (video from a second phone).

**Metrics:** detection rate per obstacle type and distance; false alarms per minute; warning lead
distance (distance to obstacle when spoken); latency obstacle-visible → audio (video timestamps).

**Acceptance:** false alarms ≤ 1 per 5 minutes of empty walking; detection ≥ 80 % for walls/boxes
≥ 40 cm at ≥ 1.5 m lead distance; no obstacle warning from a map older than 1 s (log check);
general performance acceptance (detector FPS ≥ 95 % of baseline). Fail → depth stays off for users
and is reported as a limitation. Stairs, drop-offs and glass are expected limitations.

**Rollback:** `set_flag BASIRA_DEPTH_ESTIMATION false && restart_basira`.

---

## 8. Distance (measurement only, metres stay unspoken)

Calibration and validation sets are **separate**: calibration person A, validation persons B and C
plus objects (car only outdoors, if any; chair and door indoors for the box-heuristic report).

```bash
sudo systemctl stop basira
cp -p ~/basira/data/camera_calibration.json ~/basira/data/validation/camera_calibration.failed_20261205.json 2>/dev/null
# Diagnostic check at distances where the whole body CAN be in view with a level camera (>= 4.2 m):
bas -m basira.tools.calibrate --spec --person-height <A's height in m> --distances 4.5 5 6
# The tool overwrites ~/basira/data/camera_calibration.json. Metres would then be spoken if it
# validates: keep them off for this measurement phase:
set_flag BASIRA_DISTANCE_MODE off
sudo systemctl start basira && bash ~/basira/app/scripts/deploy/health_gate.sh
```

Note the geometry: with the camera level at ~1.6 m the feet enter the frame only from ≈ 4.2 m
(vertical FOV 41.9°). 0.5-4 m points therefore measure the **box heuristic** and any future sensor,
not whole-body pinhole distance.

Measured points: 0.5, 1, 1.5, 2, 2.5, 3, 4, 5 m, tape from the lens, ≥ 10 samples per point per
validation subject, standing and facing, frames saved (roadmap C6 adds saving to the tool; until
then save `/detections` box heights with timestamps: `for i in $(seq 10); do api GET /detections >> ~/basira/data/validation/dist_<subject>_<m>.jsonl; sleep 1; done`
with the service running and metres off).

**Report per distance and class:** mean absolute error, median absolute error, mean relative
error, p95 absolute error, max error, failure rate (no estimate, or relative error > 50 %), and the
share of over-estimates (reported farther than true, the dangerous direction).

**Proposed acceptance** (before any metre is spoken): 0.5-2 m MAE ≤ 0.25 m; 2-5 m mean relative
error ≤ 15 %; p95 relative error ≤ 25 % at every distance; over-estimates beyond +20 % ≤ 5 %;
failure rate ≤ 5 %. Justification: spoken values are rounded to 0.5 m; at a walking speed of
1.4 m/s, a 0.25 m error is under 0.2 s of travel, while a +20 % over-estimate at 2 m hides 0.4 m.
**Expected result with the current camera: fail at 0.5-4 m** (body not in view). Then: roadmap E1.

**Rollback:** `set_flag BASIRA_DISTANCE_MODE auto && restart_basira` (metres remain off unless a
calibration validated), or restore the failed file:
`cp -p ~/basira/data/validation/camera_calibration.failed_20261205.json ~/basira/data/camera_calibration.json`.

---

## 9. SOS

### 9.1 Dry run (no approval needed)

```bash
grep '^BASIRA_SOS_DRY_RUN=' ~/basira/.env                      # must be true
api POST /sos '{"request_id":"val-dry-001","message":"validation dry run"}' | python3 -m json.tool
api POST /sos '{"request_id":"val-dry-001","message":"validation dry run"}' | python3 -c "import json,sys; print('created:', json.load(sys.stdin)['created'])"   # False: same alert
api GET /sos | python3 -c "import json,sys; d=json.load(sys.stdin); print('dry_run:', d['dry_run']); [print(e['id'][:8], e['status'], e['request_id']) for e in d['events'][:5]]"
# Power-loss recovery (dry-run alert is terminal; this checks the DB survives):
sudo systemctl kill -s KILL basira; sleep 5; sudo systemctl start basira; sleep 20; api GET /sos | head -c 400; echo
```

App: hold the SOS button → spoken "Emergency alerts are in test mode, nothing was sent"; banner
"SOS is in test mode"; the alert appears in the history. **Acceptance:** one alert per press,
idempotent repeat, survives a kill, honest speech.

### 9.2 Controlled real delivery (**requires explicit approval and a consenting recipient**)

Preconditions: a test Telegram bot and a private chat with the consenting recipient; the recipient
is told the date, the time window and the text "BASIRA TEST, NOT AN EMERGENCY".

```bash
cp -p ~/basira/.env ~/basira/.env.bak_before_live_sos
read -rsp 'Bot token: ' T; echo; read -rp 'Chat id: ' C
set_flag BASIRA_TELEGRAM_BOT_TOKEN "$T" >/dev/null; set_flag BASIRA_TELEGRAM_CHAT_ID "$C" >/dev/null; unset T C
set_flag BASIRA_SOS_DRY_RUN false
chmod 600 ~/basira/.env && restart_basira
bash ~/basira/app/scripts/deploy/verify_pi.sh --expect-live-sos | grep -i sos
api POST /sos '{"request_id":"val-live-001","message":"BASIRA TEST, NOT AN EMERGENCY"}' | python3 -c "import json,sys; e=json.load(sys.stdin)['event']; print(e['id'], e['status'])"
api GET /sos/<id> | python3 -m json.tool                     # history: pending -> sending -> accepted
# Outage test: disconnect Wi-Fi, press SOS in the app, reconnect after 30 s: expect retrying -> accepted
# IMMEDIATELY AFTER: back to dry run
cp -p ~/basira/.env.bak_before_live_sos ~/basira/.env && restart_basira
bash ~/basira/app/scripts/deploy/verify_pi.sh | grep -i sos  # dry_run again
```

**Report separately:** (1) alert recorded (DB row), (2) request sent to the provider (history
`sending`), (3) provider accepted (`accepted`, Telegram `message_id`), (4) recipient confirms
receipt (asked by phone, with the time seen). Only (4) proves delivery; the software can report at
most (3). **Acceptance:** (1)-(3) within 10 s online; after a 30 s outage, accepted within 90 s of
reconnection; the recipient confirms every test message; no duplicate without the "POSSIBLE REPEAT"
label; dry run restored and verified.

---

## 10. Combined performance (after each feature that passed)

```bash
python3 ~/basira/data/validation/perf_sample.py baseline 300
# enable the passed features together (e.g. clothing + face), restart, then:
python3 ~/basira/data/validation/perf_sample.py combined 900
# preview on at 10 FPS from the app during the last 5 minutes; one OCR reading per minute
```

**Record:** detector FPS, inference median/p95, frame-to-result (`e2e`) median/p95, CPU %, RSS MB,
temperature, throttling flags, preview FPS (app diagnostics), OCR camera interruption, speech-start
latency (stopwatch from event to first audio), obstacle-to-audio latency (video). **Acceptance:**
general performance acceptance in §0 for the combination; otherwise drop the most expensive
periodic feature (roadmap scheduling table) and repeat.
