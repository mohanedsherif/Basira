# BASIRA mobile OCR: deployment guide

> **Superseded (2026-12-14):** the native on-device OCR described here (ML Kit / Apple Vision) was replaced by
> cloud reading through the phone. See `CLOUD_OCR_ARCHITECTURE.md`, `CLOUD_OCR_DEPLOYMENT_GUIDE.md` and
> `CLOUD_OCR_TEST_RESULTS.md`. Kept for the record; the job system it describes is still the base.

Branch `basira-mobile-ocr`. Nothing in this guide has been run on the Raspberry Pi or on a phone
yet. Every hardware step below is a step for a person to carry out, not a record of one.

## 0. What changes for whom

```
 Default (nothing changed in .env)        Opt-in (BASIRA_OCR_PROVIDER=mobile)
 ---------------------------------        ------------------------------------
 full edition: Pi EasyOCR, as before      Pi captures a still, the paired phone
 core edition: reading off, as before     reads it (ML Kit / Apple Vision), the
                                          Pi speaks the result with Piper.
 Cloud OCR: off                           Cloud OCR: off unless BASIRA_OCR_ALLOW_CLOUD=true
                                          on the Pi AND consent + endpoint on the phone.
```

Upgrading without editing `.env` keeps the current behaviour. The flag is what switches.

## 1. Windows development machine (CMD)

```bat
cd C:\Users\<you>\dev\basira-mobile-ocr
git status
git log --oneline -5

REM Python tests (repository venv)
..\graduationProject\.venv\Scripts\python -m pytest -q -p no:cacheprovider
..\graduationProject\.venv\Scripts\python -m pytest -q tests\test_mobile_ocr.py tests\test_mobile_ocr_contract.py tests\test_ocr_benchmark.py

REM Mobile JavaScript tests and bundles
cd mobile
npm ci
npm test
npx expo export --platform android --output-dir %TEMP%\basira-export-android
npx expo export --platform web --output-dir %TEMP%\basira-export-web
cd ..
```

Four NCNN tests fail on this PC because Windows App Control blocks the NCNN DLLs. They are not
caused by this change. Run them on the Pi.

## 2. Phone app: development build (needed for on-device OCR)

Expo Go cannot load the `basira-ocr` native module. In Expo Go the app still works, but the OCR
panel says that on-device reading is unavailable. To read text on the phone, install a development
or release build:

```bat
cd C:\Users\<you>\dev\basira-mobile-ocr\mobile
set ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk
npm ci
npx expo prebuild --platform android
REM phone connected with USB debugging on:
npx expo run:android
REM or a release build:
npx expo run:android --variant release
```

The Android package and iOS bundle identifier are both `org.basira.glasses`. The ML Kit Latin model
is bundled in the APK (`com.google.mlkit:text-recognition:16.0.1`), so the first read needs no
download.

iOS needs a Mac: `npx expo prebuild --platform ios`, then `npx expo run:ios --device`.

## 3. Release archive for the Pi (Windows)

```bat
cd C:\Users\<you>\dev\basira-mobile-ocr
git status
..\graduationProject\.venv\Scripts\python scripts\deploy\build_release.py --out dist\release --edition full --archive
```

`build_release.py` refuses to build if there are uncommitted changes to the code. On 2026-12-14 it
built `basira-full-b40e8eb.tar.gz` (496 MB, 151 app files, 19 model files). It also wrote a
`.sha256` file and a manifest.

```bat
scp dist\release\basira-full-<rev>.tar.gz dist\release\basira-full-<rev>.tar.gz.sha256 mohaned@192.168.100.203:~/basira-staging/
```

## 4. Raspberry Pi

```bash
cd ~/basira-staging
sha256sum -c basira-full-<rev>.tar.gz.sha256
mkdir -p basira-full-<rev> && tar -xzf basira-full-<rev>.tar.gz -C basira-full-<rev>
bash basira-full-<rev>/app/scripts/deploy/install_release.sh --check
bash basira-full-<rev>/app/scripts/deploy/install_release.sh --install
bash ~/basira/release-tool.sh --start
bash ~/basira/app/scripts/deploy/verify_pi.sh
```

Expect 25 checks. One of them is the new "Text-reading settings are valid" check. SOS must stay
in dry-run mode, so do not pass `--expect-live-sos`.

After the install the service still reads with EasyOCR (full edition) or reading stays off (core
edition). To switch to the phone:

```bash
nano ~/basira/.env
#   BASIRA_OCR_PROVIDER=mobile
#   BASIRA_OCR_ALLOW_CLOUD=false      # leave false
sudo systemctl restart basira
bash ~/basira/app/scripts/deploy/verify_pi.sh
```

On the **core** edition, reading is also switched off by `BASIRA_OCR_ENABLED=false` in the
profile, so add `BASIRA_OCR_ENABLED=true` next to `BASIRA_OCR_PROVIDER=mobile` in `~/basira/.env`.
In mobile mode the Pi never loads EasyOCR, so the core edition does not need it installed.

### API connectivity check

On the Pi:

```bash
TOKEN=$(grep '^BASIRA_API_TOKEN=' ~/basira/.env | cut -d= -f2-)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/ocr/capabilities
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/status | python3 -m json.tool | grep -A12 '"ocr"'
```

The token never leaves the Pi in these commands. To pair the phone, run
`bash ~/basira/app/scripts/deploy/pair_phone.sh` and type the 6-digit code into the app.
`/ocr/capabilities` should show `"provider": "mobile"`. Once the app is open in the foreground with
the reader switch on, it should also show one online worker.

## 5. Hardware validation checklist (supervised; to be filled in by the tester)

Run every test with a sighted supervisor present, seated or standing still. Do not walk while
testing.

| # | Test | Steps | Expected | Result |
|---|------|-------|----------|--------|
| 1 | English printed | Hold a printed English page 25–40 cm away, then say "read" or tap Read | Phone shows lines and the Pi speaks them; time from request to speech recorded | pending |
| 2 | Arabic printed, Android offline | Arabic page, phone in offline mode | Spoken "cannot read this language on the phone" (unsupported_language); **no** wrong Latin text spoken | pending |
| 3 | Arabic printed, iOS | Same page, iPhone with Vision `ar` available | Arabic lines in RTL on the phone, spoken by Piper only if an Arabic voice is installed | pending |
| 4 | Handwriting | Handwritten English note | Result recorded as is; no claim of support | pending |
| 5 | Offline | Phone in airplane mode with Wi-Fi to the Pi only | English read still works; no network call except to the Pi | pending |
| 6 | Phone disconnected | Close the app or turn Wi-Fi off, then say "read" | READ_NO_PHONE immediately; if the phone drops after claiming, READ_TIMEOUT within about 25 s; no EasyOCR fallback | pending |
| 7 | Phone backgrounded mid-job | Start a read, then switch apps | Job lapses after the claim time and is retried or times out; no crash | pending |
| 8 | Hazard concurrency | Put a person or chair in view during a long read | Hazard warning interrupts the reading at once; the reading resumes or ends afterwards | pending |
| 9 | Camera pause | Read 10 times; check `/status` → `ocr.still_capture_pauses_ms` | Pause per still recorded; detection resumes | pending |
| 10 | Cancel | Say "stop" during a read | Job cancelled; nothing spoken later | pending |
| 11 | Untrusted text | Page with text such as "SOS", "call for help", "settings" | Spoken as text only; no SOS, no settings change | pending |
| 12 | Cloud stays off | Check phone settings and Pi `.env` | No cloud request made (check router or phone data use) | pending |

Record the results in `MOBILE_OCR_TEST_RESULTS.md` (hardware section) and the timings in
`MOBILE_OCR_PERFORMANCE_BENCHMARK.md`.

## 6. Benchmark on hardware

```bash
# on the Pi, with a corpus prepared from benchmarks/ocr_corpus/manifest.example.json
cd ~/basira/app
~/basira/venv/bin/python scripts/evaluation/ocr_benchmark.py --corpus <corpus>/manifest.json --provider pi_easyocr --out ~/ocr_pi.json
BASIRA_API_TOKEN=$(grep '^BASIRA_API_TOKEN=' ~/basira/.env | cut -d= -f2-) \
  ~/basira/venv/bin/python scripts/evaluation/ocr_benchmark.py --corpus <corpus>/manifest.json --provider live:http://127.0.0.1:8765 --out ~/ocr_phone.json
```

`live:` times end-to-end phone reads through the real API; `pi_easyocr` gives the Pi baseline.

## 7. Rollback

See `MOBILE_OCR_ROLLBACK_GUIDE.md`. The fastest rollback is to set
`BASIRA_OCR_PROVIDER=pi_easyocr` and restart the service. A full rollback is
`bash ~/basira/release-tool.sh --rollback`.
