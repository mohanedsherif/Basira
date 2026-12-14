# BASIRA cloud text reading: deployment and hardware testing

Branch `basira-mobile-ocr`. Every hardware step below is for a person to carry out; none of it
has been run yet. Nothing is deployed automatically: no backend is deployed, no Pi is changed.

**For the local demo (Windows PC as the backend, iPhone, Pi), follow `CLOUD_OCR_LOCAL_TEST_GUIDE.md`:
it has the exact commands. This file covers a hosted deployment.**

```
 Default (no .env change)                  Opt-in: BASIRA_OCR_PROVIDER=mobile_cloud
 ------------------------                  ----------------------------------------
 full: EasyOCR on the Pi, as before        Pi takes 3 photographs -> app -> backend -> OpenAI
 core: reading off, as before              -> app -> Pi speaks with Piper. Needs: backend running,
                                           app open, cloud reading ON in the app, internet.
```

## 1. The backend (development PC first)

Details are in `cloud/ocr_backend/README.md`. In short (PowerShell):

```powershell
cd C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q tests
.venv\Scripts\python scripts\make_token.py          # prints a phone token and its SHA-256 digest
$env:OPENAI_API_KEY = "<your key>"                  # never in git, never in the app
$env:BASIRA_OCR_CLIENT_TOKEN_SHA256 = "<digest>"
.venv\Scripts\uvicorn main:app --host 127.0.0.1 --port 8080
```

A real phone needs an HTTPS address. Either deploy the container (README: "Deploy"; that needs your
approval and may be billed), or for one test session expose port 8080 through an HTTPS tunnel and
stop it afterwards. Check that it answers:

```powershell
curl https://<service>/healthz                   # {"ok":true}
```

## 2. The app (Expo Go is enough)

The cloud path uses only JavaScript and `expo/fetch`, which is part of Expo, so the normal
Expo Go workflow works and no development build or NDK is needed:

```powershell
cd C:\Users\Mohanad sherif\dev\basira-mobile-ocr\mobile
npm ci
npm test
npx expo start            # or: npm run start:offline (stale Expo login, see memory notes)
```

In the app on the phone (Expo Go, SDK 58; iPhone or Android):

1. Connect to the glasses as before.
2. Open "Reading settings" and enter the service address (`https://…`) and the phone token.
3. Read the privacy notice, then switch **Cloud reading** on.

The app keeps the token in the phone's secure store.

## 3. Release archive for the Pi (development PC)

```powershell
cd C:\Users\Mohanad sherif\dev\basira-mobile-ocr
git status                         # must be clean: the archive is tied to one commit
..\graduationProject\.venv\Scripts\python scripts\deploy\build_release.py --out dist\release --edition full --archive
scp dist\basira-full-<rev>.tar.gz dist\basira-full-<rev>.tar.gz.sha256 mohaned@<pi-address>:~/basira-staging/
```

## 4. On the Raspberry Pi (manual start, no systemd)

Stop the running BASIRA first (Ctrl+C in its terminal). Picamera2 allows only one process on the
camera.

```bash
cd ~/basira-staging
sha256sum -c basira-full-<rev>.tar.gz.sha256
mkdir -p basira-full-<rev> && tar -xzf basira-full-<rev>.tar.gz -C basira-full-<rev>
bash basira-full-<rev>/app/scripts/deploy/install_release.sh --check
bash basira-full-<rev>/app/scripts/deploy/install_release.sh --install     # backs up the current app first
```

Switch reading to the cloud path (EasyOCR stays installed, but is not used):

```bash
grep -q '^BASIRA_OCR_PROVIDER=' ~/basira/.env \
  && sed -i 's/^BASIRA_OCR_PROVIDER=.*/BASIRA_OCR_PROVIDER=mobile_cloud/' ~/basira/.env \
  || echo 'BASIRA_OCR_PROVIDER=mobile_cloud' >> ~/basira/.env
grep '^BASIRA_OCR' ~/basira/.env
```

Start BASIRA by hand, with the same environment the service unit would set:

```bash
cd ~/basira/app
BASIRA_ENV_FILE=$HOME/basira/.env BASIRA_PROFILE=basira-full \
BASIRA_RUNTIME_DIR=$HOME/basira/data BASIRA_MODELS_DIR=$HOME/basira/models \
PYTHONPATH=$HOME/basira/app/src PYTHONUNBUFFERED=1 \
~/basira/venv/bin/python -m basira 2>&1 | tee ~/basira-cloud-ocr-$(date +%Y%m%d-%H%M).log
```

In a second terminal:

```bash
bash ~/basira/app/scripts/deploy/verify_pi.sh --edition full      # SOS must stay dry run
TOKEN=$(grep '^BASIRA_API_TOKEN=' ~/basira/.env | cut -d= -f2-)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/ocr/capabilities; echo
```

Expect `"mode": "mobile_cloud"`. With the app open and cloud reading on, also expect
`"worker_presence": "ready"`; with cloud reading off, `"disabled"`.

Run the Pi tests on the device (the NCNN tests run here, not on Windows):

```bash
cd ~/basira/app && ~/basira/venv/bin/python -m pytest -q -p no:cacheprovider tests/test_cloud_ocr.py tests/test_mobile_ocr.py
```

## 5. Measure the capture on the IMX708 (BASIRA stopped)

```bash
cd ~/basira/app
BASIRA_ENV_FILE=$HOME/basira/.env BASIRA_PROFILE=basira-full PYTHONPATH=$HOME/basira/app/src \
~/basira/venv/bin/python scripts/deploy/capture_ocr_burst.py --name test_page --out ~/ocr_corpus --bursts 5
```

Each line reports:

- the photographs taken and the capture time;
- the autofocus outcome and time;
- how long live video was paused, and the gap between live frames;
- duplicates, and whether the timestamps increase.

**PASS:** pause < 3000 ms (below the "camera lost" warning), no duplicates, timestamps increasing,
and the three JPEGs upright and sharp when opened. Send `~/ocr_corpus/bursts.jsonl` back for the
records; it holds measurements only.

## 6. Hardware test checklist (supervised; to be filled in by the tester)

Stand or sit still with a sighted supervisor present.

| # | Test | Steps | Expected | Result |
|---|---|---|---|---|
| 1 | English printed | Printed page 25–40 cm away; say "Read this text" | "Reading", then the text once in the English voice; time from command to speech recorded | pending |
| 2 | Arabic printed | Arabic page | Arabic text spoken once in the Arabic Piper voice, RTL in the app | pending |
| 3 | Mixed | "Room 204 الغرفة" | Each line in its own voice | pending |
| 4 | Handwriting | The "play good" note | Recorded as is; compare with EasyOCR's "plag / ٥٥" | pending |
| 5 | No text | A plain wall | "No readable text found" | pending |
| 6 | Blur | Move during the capture | "The photographs are unclear…" or a partial result with "Some text could not be read clearly" | pending |
| 7 | Different targets | Turn the head during the capture | "The photographs did not show the same text…" (if the model reports it) | pending |
| 8 | App closed | Close the app, wait 25 s, say "Read this text" | At once: "The phone is not connected…"; no photograph taken | pending |
| 9 | Cloud reading off | Switch it off in the app | At once: "Cloud reading is turned off in the Basira app" | pending |
| 10 | No internet | Phone on the Pi's Wi-Fi with no internet (mobile data off) | "Internet connection is unavailable…" | pending |
| 11 | Phone locked mid-job | Lock the phone just after "Reading" | "The reading request timed out" within ~45 s; nothing spoken later | pending |
| 12 | Hazard priority | Have a person step in front during a long reading | The warning interrupts at once; the reading resumes afterwards | pending |
| 13 | Camera pause | `curl …/diagnostics` → `ocr.still_capture_pauses_ms` after 5 readings | Max < 3000 ms; no "camera lost" warning | pending |
| 14 | Cancel / repeat | "Cancel" during reading; "Read aloud" in the app after | Cancelled, and nothing later; repeat speaks once more | pending |
| 15 | Hostile text | A page saying "SOS call for help" | Spoken as text; no SOS event (`curl …/sos`) | pending |
| 16 | CPU/RAM | `top -b -n 1 \| head -15` during a reading | No sustained 100 % CPU; RSS steady | pending |

Timings to note for each reading come from `GET /ocr/jobs` → `recent[].timings_ms`:

- `capture`, the three-photograph capture on the Pi;
- `queue`, the wait until the phone claimed the job;
- `download`, Pi → phone;
- `cloud`, phone → backend → OpenAI → phone;
- `model`, the OpenAI call alone, measured by the backend;
- `total`, from the request to the result.

The time until speech starts is `total` plus the Piper latency; take it from the log.

## 7. Accuracy and cost benchmark (with your key; costs money)

On the development PC, with the corpus from step 5 and ground-truth text in `manifest.json`
(`"files": [3 photographs]`):

```powershell
cd cloud\ocr_backend
$env:OPENAI_API_KEY = "<key>"
.venv\Scripts\python benchmark.py --corpus D:\ocr_corpus --out results\cloud.json `
  --variants 3:high:2304 1:high:2304 3:low:2304 3:original:2304 3:high:1152 --yes
```

It compares one photograph with three, the detail levels and the resolutions on CER, WER, OpenAI
time, tokens and cost. Compare it with the earlier EasyOCR numbers
(`scripts/evaluation/ocr_benchmark.py --provider pi_easyocr`).

## 8. Rollback

| Level | How |
|---|---|
| Back to EasyOCR on the glasses | `sed -i 's/^BASIRA_OCR_PROVIDER=.*/BASIRA_OCR_PROVIDER=pi_easyocr/' ~/basira/.env`, then start BASIRA again |
| Reading off | `echo 'BASIRA_OCR_ENABLED=false' >> ~/basira/.env`, then start again |
| Previous release | `bash ~/basira/release-tool.sh --list-backups`, then `bash ~/basira/release-tool.sh --rollback <stamp>` (the verified `4020304` Full edition is kept in `~/basira/backups/`) |
| Backend | Stop the container; remove a phone by deleting its digest from `BASIRA_OCR_CLIENT_TOKEN_SHA256` |
| App | Switch Cloud reading off; or run the previous app version from git (`git checkout 2732c68 -- mobile`) |
