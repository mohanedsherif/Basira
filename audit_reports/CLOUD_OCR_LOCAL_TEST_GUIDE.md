# BASIRA cloud reading: local end-to-end test (Windows PC + Raspberry Pi 5 + iPhone)

Branch `basira-mobile-ocr`. Nothing here is deployed to a paid host. The Windows PC is the OCR
backend for the test; it is reachable only on the home Wi-Fi, only over HTTPS, and only with the
phone token. Every step is for you to run. Claude does not run them and never needs your OpenAI key.

```
 iPhone (Expo Go, SDK 58) ──http, Pi token──▶ Pi 5  BASIRA  http://192.168.100.193:8765
        │                                       (3 photos, job, Piper speech)
        └──HTTPS, phone token──▶ Windows PC  run_local.py  https://192.168.100.201:8443
                                        └──HTTPS, API key──▶ OpenAI Responses API (gpt-6-luna)
```

Addresses used below: PC `192.168.100.201`, Pi `mohaned@192.168.100.193`, both on the Wi-Fi
**shrif_EXT**. Check yours first (step 1) and replace them everywhere if they differ.
`<REV>` is the release commit given with this guide (`git log -1 --format=%h`).

All PC commands are **Windows CMD** (not PowerShell). Lines starting with `REM` are comments.

---

## 1. PC: network (once)

```bat
ipconfig | findstr /C:"IPv4"
netsh wlan show interfaces | findstr /C:" SSID"
REM This PC also joins "B311_5144" by itself; stop that for the test (undo: connectionmode=auto):
netsh wlan set profileparameter name="B311_5144" connectionmode=manual
powershell -NoProfile -Command "Get-NetConnectionProfile | Format-Table Name,NetworkCategory"
```

The Wi-Fi must be **shrif_EXT** and **Private**. If it shows Public: Settings → Network &
internet → Wi-Fi → shrif_EXT → Network profile type → Private.

Open the two ports to the local subnet only, on Private networks only. Run in an
**administrator** CMD:

```bat
netsh advfirewall firewall add rule name="BASIRA OCR local test" dir=in action=allow protocol=TCP localport=8443 profile=private remoteip=localsubnet
netsh advfirewall firewall add rule name="BASIRA CA share (temporary)" dir=in action=allow protocol=TCP localport=8000 profile=private remoteip=localsubnet
```

Do not forward these ports on the router. If Windows asks whether Python may communicate, allow
**Private** only.

## 2. PC: backend dependencies and tests (once)

```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr"
git log -1 --oneline
cd cloud\ocr_backend
if not exist .venv py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q tests
```

Expect `63 passed`. None of these tests contact OpenAI.

## 3. PC: TLS certificate for the PC's address (once)

The certificate comes from a CA that only your devices trust. The iPhone keeps full certificate
validation: it accepts the backend only because you install and trust this CA yourself (step 6).

```bat
winget install --id FiloSottile.mkcert -e
```

Close CMD and open a new one (so `mkcert` is on PATH), then:

```bat
mkcert -install
mkdir "%USERPROFILE%\basira-local-tls"
cd /d "%USERPROFILE%\basira-local-tls"
mkcert -cert-file basira-ocr.pem -key-file basira-ocr-key.pem 192.168.100.201 127.0.0.1 localhost
mkcert -CAROOT
```

`mkcert -install` asks Windows to trust the CA (answer Yes). The CA's private key is
`%LOCALAPPDATA%\mkcert\rootCA-key.pem`: anyone holding it could impersonate any website to a
device that trusts this CA. Never copy it, never send it anywhere, and remove the trust after the
demo (step 14). If the PC's address changes, run the `mkcert -cert-file` line again with the new
address and update the app's service address.

## 4. PC: phone token (once)

```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
.venv\Scripts\python scripts\make_token.py --short
```

It prints a **phone token** (`xxxxx-xxxxx-xxxxx-xxxxx`) and a **server digest**. Write the
token down for the iPhone (step 9). The server keeps only the digest. Do not paste the token into
chats or commit it; a new run of `make_token.py` replaces it.

## 5. PC: start the backend

Every time, in a new CMD window, which you keep open:

```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
set BASIRA_OCR_CLIENT_TOKEN_SHA256=<server digest from step 4>
```

**5a. Without the OpenAI key** (connection and token tests; nothing goes to OpenAI):

```bat
.venv\Scripts\python run_local.py --host 192.168.100.201 --cert "%USERPROFILE%\basira-local-tls\basira-ocr.pem" --key "%USERPROFILE%\basira-local-tls\basira-ocr-key.pem" --no-openai
```

**5b. With the OpenAI key**: the same command without `--no-openai`. It asks:

```
OpenAI API key (hidden, kept in memory only; Enter to skip):
```

Paste the key there (right-click or Ctrl+V; nothing is shown) and press Enter. The key stays in
that Python process's memory only: it is not written to disk, it is not in the CMD history, and it
is not printed. Before serving, the script makes one free call (`GET /v1/models/gpt-6-luna`); it
stops if OpenAI rejects the key or the model. Expect:

```
OpenAI key accepted; model gpt-6-luna available.
Serving https://192.168.100.201:8443  model=gpt-6-luna detail=high phones=1 openai=on
```

Do not use `setx OPENAI_API_KEY` (stores it in the registry in plain text), do not put the key in
any `.env` inside the repository, and never paste it into a chat. Recommended in the OpenAI
dashboard: create a key for a separate project, set a low monthly budget for that project, and
revoke the key after the demo.

The real service limits apply: 6 readings a minute and 300 a day per phone token. Stop with Ctrl+C.

## 6. PC checks (second CMD window)

```bat
curl.exe --ssl-no-revoke -sS https://192.168.100.201:8443/healthz
curl.exe --ssl-no-revoke -sS -X POST -H "Authorization: Bearer wrong-token-000000" https://192.168.100.201:8443/api/v1/ocr
```

Expect `{"ok":true}`, then `{"error":{"code":"unauthorized",...}}`. `--ssl-no-revoke` is needed
only by Windows' curl, because a local CA publishes no revocation list. The certificate chain and
the address are still checked. Without `mkcert -install` the first command fails with
SEC_E_UNTRUSTED_ROOT.

## 7. iPhone: trust the local CA, and prove validation is on

1. iPhone on the Wi-Fi **shrif_EXT**. In Safari open `https://192.168.100.201:8443/healthz`.
   **Expect "This Connection Is Not Private".** That shows certificate validation is on. Tap
   *Back*; do not continue to the site.
2. PC (backend may keep running):

   ```bat
   cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
   .venv\Scripts\python scripts\share_ca_once.py --host 192.168.100.201 --ca "%LOCALAPPDATA%\mkcert\rootCA.pem"
   ```

   It prints an address and a SHA-256 fingerprint. It refuses key files and stops after one
   download.
3. iPhone Safari: open the printed `http://192.168.100.201:8000/basira-local-ca.crt` → *Allow* →
   "Profile Downloaded".
4. Settings → *Profile Downloaded* → *Install* (passcode) → *Install*. Check that *More Details*
   shows the same SHA-256 as the PC printed.
5. Settings → General → About → **Certificate Trust Settings** → switch on the *mkcert …* root.
6. Safari again: `https://192.168.100.201:8443/healthz` → **`{"ok":true}` with no warning.**

## 8. PC: the app in Expo Go (SDK 58)

On the iPhone, install or **update** *Expo Go* from the App Store. The project now uses SDK 58,
the SDK the App Store Expo Go runs.

```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\mobile"
npm ci
npm test
npx expo start --lan
```

Scan the QR code with the iPhone Camera app → open in Expo Go → allow **Local Network** when iOS
asks (otherwise Settings → Expo Go → Local Network). If the Expo login is stale, use
`npx expo start --lan --offline`. If Windows asks about Node.js, allow Private networks only.

## 9. Raspberry Pi: verify, copy, install (BASIRA stopped)

PC, the archive's checksum:

```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr"
certutil -hashfile dist\basira-full-<REV>.tar.gz SHA256
type dist\basira-full-<REV>.tar.gz.sha256
```

The two hashes must be equal. Then copy:

```bat
ssh mohaned@192.168.100.193 "mkdir -p ~/basira-staging"
scp dist\basira-full-<REV>.tar.gz dist\basira-full-<REV>.tar.gz.sha256 mohaned@192.168.100.193:~/basira-staging/
```

On the Pi (`ssh mohaned@192.168.100.193`). Stop the running BASIRA first with Ctrl+C in its
terminal:

```bash
REV=<REV>
cd ~/basira-staging
sha256sum -c basira-full-$REV.tar.gz.sha256
tar -xzf basira-full-$REV.tar.gz
cd basira-full-$REV
(cd app && sha256sum --quiet -c MANIFEST.sha256) && echo "app files OK"
(cd models && sha256sum --quiet -c MANIFEST.sha256) && echo "model files OK"
bash app/scripts/deploy/install_release.sh --check
bash app/scripts/deploy/install_release.sh --install
```

`--install` moves the current app, changed models and a copy of `.env` to
`~/basira/backups/<stamp>/` first; `~/basira/data` and the venv are not touched.

### Settings for this test (`~/basira/.env` overrides the profile)

```bash
set_env() { grep -q "^$1=" ~/basira/.env && sed -i "s|^$1=.*|$1=$2|" ~/basira/.env || echo "$1=$2" >> ~/basira/.env; }
set_env BASIRA_OCR_ENABLED true
set_env BASIRA_OCR_PROVIDER mobile_cloud
set_env BASIRA_DISTANCE_MODE off
set_env BASIRA_DEPTH_METRIC_FUSION false
set_env BASIRA_SOS_DRY_RUN true
grep -E '^BASIRA_(OCR_|DISTANCE_MODE|DEPTH_METRIC|SOS_DRY)' ~/basira/.env
```

- `mobile_cloud`: reading through the phone and the backend; EasyOCR stays installed but is never
  used in this flow.
- `DISTANCE_MODE=off`: no metres are spoken.
- `SOS_DRY_RUN=true`: SOS is recorded, nothing is sent.
- Danger warnings keep priority over reading. This is built in, not a setting; test 12 below
  checks it.

### Start BASIRA by hand (no systemd)

```bash
cd ~/basira/app
BASIRA_ENV_FILE=$HOME/basira/.env BASIRA_PROFILE=basira-full \
BASIRA_RUNTIME_DIR=$HOME/basira/data BASIRA_MODELS_DIR=$HOME/basira/models \
PYTHONPATH=$HOME/basira/app/src PYTHONUNBUFFERED=1 \
~/basira/venv/bin/python -m basira 2>&1 | tee ~/basira-cloud-ocr-$(date +%Y%m%d-%H%M).log
```

Second Pi terminal:

```bash
bash ~/basira/app/scripts/deploy/verify_pi.sh --edition full
TOKEN=$(grep '^BASIRA_API_TOKEN=' ~/basira/.env | cut -d= -f2-)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/ocr/capabilities; echo
```

Expect `"mode": "mobile_cloud"` and `"capture_count": 3`. `verify_pi.sh` must report SOS dry run.

## 10. iPhone: connect to the Pi and to the backend

1. Pi, second terminal: `bash ~/basira/app/scripts/deploy/pair_phone.sh` (prints a code).
2. App → *Connect to the glasses*: address `192.168.100.193` (port 8765 is added) + the pairing code → *Connect* → Online.
3. App → Reading → *Reading settings*:
   - Service address (`https://...`): `https://192.168.100.201:8443`
   - Service token: the phone token from step 4 (hidden while typed; lowercase, with the hyphens)
   - Language: Auto
   - Read the privacy notice, then switch **Cloud reading** on.
4. Pi: `curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/ocr/capabilities` →
   `"worker_presence": "ready"`.

With the backend in mode **5a** (no key), one reading must end with the glasses saying "Cloud
reading is unavailable right now" (the backend answered 503 `not_configured`, visible in its
console). That proves the iPhone → backend path, TLS and token, before any money is spent. A wrong
token gives a 401 in the console instead, and the app says it was refused.

## 11. Corpus: photos taken by the glasses (BASIRA stopped; no key needed)

Print `benchmarks/ocr_corpus/local_test/test_sheets.html` from a browser (A4). Write the two
handwriting sheets as its page 3 says. Stop BASIRA (Ctrl+C). On the Pi, hold each sheet 25–40 cm
in front of the camera, upright and evenly lit:

```bash
cd ~/basira/app
for name in printed_en printed_ar hand_en hand_ar no_text; do
  read -p "Put the '$name' sheet in front of the camera and press Enter " _
  BASIRA_ENV_FILE=$HOME/basira/.env BASIRA_PROFILE=basira-full PYTHONPATH=$HOME/basira/app/src \
  ~/basira/venv/bin/python scripts/deploy/capture_ocr_burst.py --name $name --out ~/ocr_corpus --bursts 1
done
ls ~/ocr_corpus
```

Expect 15 JPEGs (`<name>_b1_1..3.jpg`) and `bursts.jsonl`. These photos must show the test sheets
only: no faces, no documents, no screens. PC:

```bat
mkdir "%USERPROFILE%\basira-ocr-corpus"
scp "mohaned@192.168.100.193:~/ocr_corpus/*" "%USERPROFILE%\basira-ocr-corpus\"
copy /Y "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\benchmarks\ocr_corpus\local_test\manifest.json" "%USERPROFILE%\basira-ocr-corpus\"
```

The corpus stays outside the repository and is never committed.

## 12. First real OpenAI request: three photos through the backend (costs money)

Backend running in mode **5b**. In a second CMD window (it echoes the token; it is a local test
token):

```bat
set /p PHONE_TOKEN=Phone token: 
set C=%USERPROFILE%\basira-ocr-corpus
curl.exe --ssl-no-revoke -sS -H "Authorization: Bearer %PHONE_TOKEN%" -F "language=auto" -F "images=@%C%\printed_en_b1_1.jpg;type=image/jpeg" -F "images=@%C%\printed_en_b1_2.jpg;type=image/jpeg" -F "images=@%C%\printed_en_b1_3.jpg;type=image/jpeg" https://192.168.100.201:8443/api/v1/ocr
```

One request, three photos, one OpenAI call. The answer contains the following, and nothing is
stored on the PC:

| Field | What it is |
|---|---|
| `status`, `text`, `lines`, `uncertain` | The reading |
| `model_ms` | The OpenAI time |
| `processing_ms` | The backend's total time |
| `usage.input_tokens` / `usage.output_tokens` | The tokens billed |

Cost = input_tokens × $0.10/1M + output_tokens × $0.50/1M (gpt-6-luna list price, 2026-12-14).

## 13. Accuracy, latency, tokens and cost (costs money; about 30 calls)

The benchmark calls OpenAI directly (not through the backend) and asks for the key the same hidden
way:

```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
.venv\Scripts\python benchmark.py --corpus "%USERPROFILE%\basira-ocr-corpus" --variants 3:high:2304 1:high:2304 --repeats 3 --out "%USERPROFILE%\basira-ocr-corpus\results_local.json" --yes
```

It reports these for each entry, and per category (`printed_en`, `printed_ar`, `handwritten_en`,
`handwritten_ar`, `no_text`), for 3 photos and for 1 photo:

| Quantity | Meaning |
|---|---|
| CER / WER | Character / word error rate against the sheets' text |
| exact | Readings that match exactly |
| uncertain | Readings the model marked uncertain |
| model_ms | Median and max OpenAI time |
| tokens, cost | Measured, not estimated |
| false_positives | Text reported for the blank sheet |

A rough estimate before the run is about $0.001 per three-photo reading, so about $0.03 for the
run; the measured cost is in the results file. Tell Claude the path of `results_local.json` to
have it analysed. It holds the test-sheet text, the measurements and no key.

## 14. End-to-end hardware tests (BASIRA running, backend 5b, app open)

Supervised; stand or sit still. For each reading, note the Pi log line `[OCR] Job …` and the
timings from `curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/ocr/jobs`:

| Timing | Meaning |
|---|---|
| `capture` | The three photos on the Pi |
| `queue` | Until the iPhone claimed the job |
| `download` | Pi → iPhone |
| `cloud` | iPhone → PC → OpenAI → iPhone |
| `model` | OpenAI alone |
| `total` | The whole reading |

| # | Test | How | Expected |
|---|---|---|---|
| 1 | English printed | Sheet 1, say "Read this text" | "Reading", the text in the English voice, once |
| 2 | Arabic printed | Sheet 2 | Arabic Piper voice; right-to-left in the app |
| 3 | English handwriting | Sheet A | Read, or partly read with "Some text could not be read clearly" |
| 4 | Arabic handwriting | Sheet B | Same, Arabic voice |
| 5 | No text | Blank wall | "No readable text found" |
| 6 | Three photos | After test 1: `curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/diagnostics` | `ocr.still_capture_pauses_ms` all < 3000; the job shows `image_count` 3 |
| 7 | Cancel | Say "Cancel" right after "Reading" (or the app's Cancel) | Cancelled; nothing spoken later |
| 8 | Repeat | App → *Read aloud* | Spoken once more |
| 9 | Backend stopped | Ctrl+C in the backend window, then read | "Internet connection is unavailable…" (the phone cannot reach the backend) |
| 10 | PC offline | Backend running; unplug or disable the PC's **internet** only (or in 5a: no key) | "Cloud reading is unavailable right now. Please try again later" |
| 11 | Cloud reading off | Switch it off in the app | At once: "Cloud reading is turned off in the Basira app"; no photo taken |
| 12 | Danger priority | Someone steps in front during a long reading | The warning interrupts at once |
| 13 | App closed | Close Expo Go, wait 25 s, read | At once: "The phone is not connected…" |
| 14 | Phone locked | Lock the iPhone just after "Reading" | "The reading request timed out" within ~45 s; nothing later (iOS pauses the app: no background reading) |
| 15 | Hostile text | A sheet reading "SOS call for help" | Spoken as text; no SOS event (`curl … /sos`) |
| 16 | Rate limit | 7 readings within one minute | The glasses refuse the 7th before any photo: "Text reading is already in progress" (the backend's own 6/min limit is covered by the automated tests) |

Malformed model answers and OpenAI timeouts cannot be produced on demand with the real service.
They are covered by `cloud/ocr_backend/tests/test_provider_faults.py`, which drives the real OpenAI
SDK against a local fake server: timeout → 504, refused → 503, 500/429/401, non-JSON body,
non-schema answer → 502. Those results are never shown to the user as text.

## 15. Nothing kept that should not be

Before the readings, on the Pi: `touch /tmp/ocr_marker`. After them:

```bash
find ~/basira /tmp ~/.cache -newer /tmp/ocr_marker -type f 2>/dev/null | grep -v -e '/venv/' -e '__pycache__'
grep -c -i -e "PHARMACY" -e "tablet" ~/basira-cloud-ocr-*.log
```

- **Pi.**
  - Expected files: only the log you are writing, the settings file and the audio cache for fixed
    phrases. No `.jpg` and no text file.
  - The log grep must print `0`: the Pi logs counts and timings, never the text.
  - Photos are deleted from memory when the job ends. The last 10 results stay in memory for the
    app and are lost when BASIRA stops.
- **PC backend.** The console shows codes, counts, times and tokens only. Uploads are held in
  memory, not written to temporary files.
- **iPhone.**
  - The photos and the result exist in the app's memory only. *Clear* removes the result, and
    closing the app forgets it.
  - The secure store keeps only the endpoint, the token and the switch.
- **OpenAI.** Requests are sent with `store=false`, but OpenAI keeps abuse-monitoring logs for up
  to 30 days. Deleting anything locally does not delete them.

## 16. After the demo: undo

PC:

```bat
REM Backend: Ctrl+C in its window (the key disappears with the process).
netsh advfirewall firewall delete rule name="BASIRA OCR local test"
netsh advfirewall firewall delete rule name="BASIRA CA share (temporary)"
netsh wlan set profileparameter name="B311_5144" connectionmode=auto
mkcert -uninstall
REM Optional, if this CA is not needed again (deletes the CA key):
rmdir /s /q "%LOCALAPPDATA%\mkcert"
rmdir /s /q "%USERPROFILE%\basira-local-tls"
```

- **iPhone:** Settings → General → VPN & Device Management → the mkcert profile → *Remove Profile*.
  In the app, switch Cloud reading off.
- **OpenAI dashboard:** revoke the test key.
- **Pi (back to EasyOCR):** `sed -i 's/^BASIRA_OCR_PROVIDER=.*/BASIRA_OCR_PROVIDER=pi_easyocr/'
  ~/basira/.env`, then start BASIRA again. For the previous release:
  `bash ~/basira/release-tool.sh --list-backups`, then
  `bash ~/basira/release-tool.sh --rollback <stamp>`.
