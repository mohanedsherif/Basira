# BASIRA graduation demonstration runbook

Goal: on the day, switch on the glasses, open the app, and read text. Nobody opens CMD, PowerShell or SSH.
Everything that needs a terminal is in the **one-time setup** below and is done days before.

Branch `basira-demo-ready` (worktree `dev/basira-demo`), based on `basira-mobile-ocr` cb173a5.

## What this branch adds

| Need | What is in place | Where |
|---|---|---|
| Reading service health for the app | `GET /api/v1/status` (phone token required). It reports the configuration, whether OpenAI accepts the key and model (a free `models.retrieve`, cached 5 min), and today's limits. It never makes a paid call. | `cloud/ocr_backend/basira_cloud_ocr/app.py` |
| API spending controls | Per phone: 6/min and 300/day (unchanged). **New, for the whole service:** `OCR_SERVICE_PER_DAY` (200) and `OCR_DAILY_BUDGET_USD` ($1.00, estimated from OpenAI's own token counts). Both are checked after every free check and before OpenAI. | same; `.env.example` |
| Checking a deployment from the PC | `scripts/check_deployment.py https://…` calls `/healthz` and `/api/v1/status`. It asks for the token hidden and is free. | `cloud/ocr_backend/scripts/` |
| Glasses start at boot and recover | `basira.service`: `Restart=always`, never gives up (`StartLimitIntervalSec=0`), and waits 3 s growing to 60 s between restarts. Exit 2 (invalid config) is not retried. The watchdog also requires the phone API thread to be alive. | `deployment/basira.service`, `src/basira/control/headless.py` |
| External health check | `basira-health.timer` runs every 30 s. It restarts the service after 3 failed `/health` probes (after a 120 s start grace), restarts a *failed* unit, and leaves a deliberate `systemctl stop` alone. It is skipped while a release is being installed. The script is a root-owned copy. | `deployment/health_probe.sh`, `basira-health.{service,timer}`, `setup_pi.sh --service` |
| Reconnect after a Pi restart or an address change | The app retries the saved address every 0.5 s (as before). After 3 failed rounds it searches the saved address's network, the phone's current network, the iPhone hotspot range and `<hostname>.local`. It moves to the glasses that prove they hold its token (HMAC challenge, so the token is never sent to an unverified device) and saves the new address. | `mobile/src/discovery.js`, `reconnect.js`; `/health?challenge=` in `src/basira/api/server.py` |
| Health indicators | A panel at the top of the app: Glasses (Connected / Searching / Not connected), Camera, Obstacle detection, Voice, Reading service. The Reading settings have a **Check reading service** button. | `mobile/App.js`, `src/status.js` `healthRows`, `src/cloudOcr.js` `checkService` |
| Reading service configuration in the app | The address can be built in (`EXPO_PUBLIC_BASIRA_OCR_ENDPOINT` in `mobile/.env`, not secret). The phone token is typed once and kept in the Android Keystore / iOS Keychain (SecureStore). The OpenAI key is **never** in the app. | `mobile/App.js`, `src/ocrSettings.js` |
| Standalone app (no Metro, no PC) | `app.json` has the iOS local-network permission text. A local Android release build works (see Part B). | `mobile/app.json` |

Unchanged:
- Offline obstacle detection, audio alerts and the voice assistant run on the Pi, with no internet.
- SOS stays in dry run.
- Face recognition, depth, metric distance, clothing colour, colour, currency and emotion stay **off**.
  This branch switches no unvalidated obstacle or distance feature on.

## Part A — the reading service on Railway (Trial plan; nothing paid)

Decision (2026-12-18): use Railway's **Trial** if the account is eligible, otherwise the **Free** plan. Never Hobby without approval.

Railway facts (docs.railway.com, read 2026-12-17/18):
- **Trial:** a one-time $5 credit for 30 days, no card. 1 GB RAM. Volumes up to 0.5 GB.
  - **Full Trial** needs a GitHub account that Railway verifies automatically, based on its age and activity.
  - Otherwise the account is on the **Limited Trial**, which has "restricted outbound network access". The service may then be **unable to reach OpenAI**. `check_deployment.py` shows this as `provider_unreachable`.
  - Trial volumes are deleted 30 days after the credits expire.
- **Free:** $0, with $5 of usage a month. It sleeps after 5–10 minutes without outbound traffic, so the first reading after a pause is slow.
- **Hobby:** $5 a month, always on. **Not used without approval.**

### Spending ceilings for the first real tests

| Where | Setting | Value | Survives a restart |
|---|---|---|---|
| OpenAI project `basira-demo` | Project spend limit with **Enforce a hard limit** on. OpenAI then answers `429 project_spend_limit_exceeded`. Enforcement "is not instantaneous". | the lowest amount the page allows; $1 or less | **yes**, enforced by OpenAI |
| Railway variable | `OCR_TOTAL_LIMIT` | `10` readings, ever | yes, with the volume |
| Railway variable | `OCR_TOTAL_BUDGET_USD` | `0.10` estimated, ever | yes, with the volume |
| Railway variable | `OCR_SERVICE_PER_DAY` / `OCR_DAILY_BUDGET_USD` | `10` / `0.10` | yes, with the volume |
| Railway volume | mounted at `/data`, plus `OCR_USAGE_FILE=/data/usage.json` and `RAILWAY_RUN_UID=0` | | the counters themselves |

Without the volume the counters restart from zero after every redeploy. If the usage file is unreadable or unwritable, the service refuses readings (`503 usage_store_unavailable`) rather than forgetting what was spent. Raising the allowance later means changing `OCR_TOTAL_LIMIT` / `OCR_TOTAL_BUDGET_USD`, which **needs approval** (more API spending).

### Deployed 2026-12-18 (Trial plan, no card, nothing paid)

| | |
|---|---|
| Plan | Railway Trial: `isTrialing: true`, 30 days left on 2026-12-18 (until about 2027-01-17), $5 credit, **no payment method**, no subscription. The API labels the workspace "HOBBY", but that is not a paid subscription. |
| Project / service | `basira-ocr` / `basira-ocr`, environment `production`, built from `cloud/ocr_backend/Dockerfile` with `railway up` (the folder only, no GitHub). |
| HTTPS address | **https://basira-ocr-production.up.railway.app**. TLS is automatic, and plain HTTP is redirected (301). |
| Health check | `/healthz`, timeout 120 s, checked at deploy time and continuously. |
| Restarts / scale | On failure, up to 10 retries; 1 replica; app sleeping **off**. |
| Volume | `basira-ocr-volume`, 500 MB at `/data`. It holds `/data/usage.json`. Writes as uid 0 were checked in the container. |
| Auth | `BASIRA_OCR_CLIENT_TOKEN_SHA256` = digest of the phone token. Without that token: `/api/v1/status` and `/api/v1/ocr` return 401, and `/docs` and `/openapi.json` return 404. |
| Spending | `OCR_TOTAL_LIMIT=10`, `OCR_TOTAL_BUDGET_USD=0.10`, `OCR_SERVICE_PER_DAY=10`, `OCR_DAILY_BUDGET_USD=0.10`, `OCR_RATE_PER_DAY=10`, `OCR_RATE_PER_MINUTE=6`, `OCR_USAGE_FILE=/data/usage.json`, `RAILWAY_RUN_UID=0` |
| Model | `OPENAI_VISION_MODEL=gpt-6-luna`; prices 0.10 / 0.50 USD per 1M tokens, used for the estimate. |
| Outbound | From inside the container, TLS to `api.openai.com` works, so the account is not on the restricted Limited Trial. |
| Still missing | `OPENAI_API_KEY`. Until it is set, the service refuses readings with 503 `not_configured` and calls nothing. |

**Network finding (2026-12-18):** from the home network (`shrif_EXT`), about 15–20% of connections to Railway's edge (153.52.255.37) time out on the transit route (Cogent). In the same test Google answered 10 of 10. IPv6 to Railway does not work from that network. The app now retries a failed connection once (the job id keeps the service from reading the photographs twice), and its health indicator asks twice before turning red. Rehearse on the network you will use on the day. The phone's mobile data may take a different route.

### Your step: the OpenAI key (only you)

1. platform.openai.com → Projects → create `basira-demo` → Limits:
   - Set a monthly spend limit, for example $1, and switch on **Enforce a hard limit**.
   - Create an API key in that project.
2. railway.com → project **basira-ocr** → service **basira-ocr** → **Variables** → **New Variable**:
   - Name `OPENAI_API_KEY`, value: the key.
   - Add it, then open the variable's ⋮ menu → **Seal**.
   - **Deploy** the staged change.
3. Tell Claude. It checks with the free `/api/v1/status`, where OpenAI is asked only `models.retrieve`, which is not billed. The first real reading still needs your go-ahead.

Never paste the key into a chat, a file, the app or a terminal.

### First real reading (2026-12-18, approved: at most 10 readings and $0.10)

Free check first: `/api/v1/status` reported `ready: true` and `provider: ok`, so the key and the `gpt-6-luna` model were accepted.

The reading:
- **Input:** three synthetic 2304×1296 "stills" of the English printed test sheet, rendered on a table with tilt, perspective, blur and noise (481 KB in total). These are **not** Pi camera photographs, so this accuracy is a best case. Sent exactly as the phone sends them (multipart, language `auto`, a job id).
- **Result:** `completed`, not uncertain, language `en`. Every line exactly right: "PHARMACY / Open 9 AM to 10 PM / Take one tablet twice a day after meals". **CER 0.000, WER 0.000.**
- **Latency:** 4.34 s round trip from the PC. 4.03 s inside the service, of which 3.61 s was the OpenAI call. The first connection succeeded.
- **Tokens:** 9,328 in, 65 out → **≈ $0.00097** at $0.10 / $0.50 per 1M tokens. The backend's estimate shows $0.001 of $0.10 used, and 1 of 10 readings. The OpenAI usage page is the authority for the billed amount; check it there.
- **Persistence:** after a restart (new deployment `6a334a40`), the service still showed 1 reading and $0.001. The volume keeps the counters.

## Part B — the phone app (standalone, no PC on the day)

**Android: built 2026-12-18.**
- File: `dist/basira-android-d36d8e0.apk` (git-ignored). Its SHA-256 is in `dist/basira-android-d36d8e0.apk.sha256`.
- Source: commit d36d8e0. Package `org.basira.glasses`, minSdk 24, targetSdk 36. The JS bundle and the Hermes engine are inside, for arm64-v8a (phones) and x86_64 (emulator).
- It contains no dev-launcher or dev-menu code and is not debuggable. It never contacts Metro, Expo Go or ngrok: logcat showed no port-8081 or packager traffic, even while an Expo tunnel server was running on the PC.
- It is signed with the debug key: fine to sideload for a demonstration, not for a store.

Install it on the phone:
- Copy the APK over USB, or run `adb install` with USB debugging on.
- Allow "install unknown apps" for the file manager you open it with.

How it was built: inside WSL Ubuntu, from a copy of `mobile/`, with `scripts/dev/build_android_wsl.sh`. Native builds on this Windows PC fail for three reasons:
1. The SDK sits under `C:\Users\Mohanad sherif\…`. Because of the space, CMake calls the compiler as `CLANG_~1`, clang then acts as a C compiler, and linking fails on `std::` symbols.
2. Windows long paths are disabled, and the React Native codegen object paths exceed the 248/260-character limits.
3. Expo autolinking cannot run from a drive root (`subst`).

The WSL toolchain stays in `~/bbuild` (JDK 17, Node 22, SDK with platform 37, build-tools 37.0.0, NDK 27.1.12297006, CMake 3.22.1), so later rebuilds take about 3 minutes. The command-line tools are pinned to 13114758 (v19.0): newer ones hand over to an interactive "Android CLI" that hangs in a script.

Built-in reading service address (optional): put `EXPO_PUBLIC_BASIRA_OCR_ENDPOINT=https://<name>.up.railway.app` in `mobile/.env` and rebuild. Otherwise type it once in Reading settings; it is stored in SecureStore.

**iPhone:** a standalone app needs an Apple Developer account ($99/year, your decision). Without one, the iPhone needs Expo Go and Metro on the PC.

In the app, once:
1. Connect to the glasses with `pair_phone.sh` on the Pi, then the address and code.
2. Open Reading settings:
   - Enter the address and the token from `C:\Users\Mohanad sherif\basira-secrets\ocr-phone-token.txt`.
   - Switch **Cloud reading** on.
   - Press **Check reading service**: it should say *Reading service ready*.

## Part C — install release 5c3664a on the Pi (exact steps)

Facts for this update:
- The Pi runs release **74fb463** (full edition).
- No pinned package changed since then (`deployment/requirements-pi-*.lock` and `requirements-pi.txt` are identical). The venv stays, and `setup_pi.sh` with packages is **not** needed.
- What changes: the app, the full profile (face recognition now **off** by default, spoken distance **off**), and the boot service with its new health timer.
- `install_release.sh` never deletes. Whatever it replaces goes to `~/basira/backups/<time>/`, including a copy of `.env`. `~/basira/data` (SOS database, faces) and `~/basira/venv` are not touched.

**1. Copy and verify (Windows, CMD).** Use the Pi's current address; the last known one was 192.168.100.193.
```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-demo\dist"
certutil -hashfile basira-full-5c3664a.tar.gz SHA256
type basira-full-5c3664a.tar.gz.sha256
ssh mohaned@192.168.100.193 "df -h ~ && mkdir -p ~/basira-staging"
scp basira-full-5c3664a.tar.gz basira-full-5c3664a.tar.gz.sha256 mohaned@192.168.100.193:basira-staging/
```
The two hashes must match: `5f3ec2916a016fd5d150f22c6f9c63158878f4709d0ca236aa8bdee25cdde91d`.

**2. On the Pi** (`ssh mohaned@192.168.100.193`): check, back up and install.
```bash
cd ~/basira-staging
sha256sum -c basira-full-5c3664a.tar.gz.sha256                 # must print: OK
tar -xzf basira-full-5c3664a.tar.gz
bash basira-full-5c3664a/app/scripts/deploy/install_release.sh --check     # changes nothing
sudo systemctl stop basira
bash basira-full-5c3664a/app/scripts/deploy/install_release.sh --install   # backs up first
```

**3. Settings in `~/basira/.env`.** Reading goes through the phone. Check that no unvalidated feature is switched on there; the profile keeps them off, but `.env` would override it.
```bash
grep -nE 'FACE_RECOGNITION|DEPTH|DISTANCE|COLOR_DETECTION|CLOTHING|CURRENCY|EMOTION|SCENE_VLM|SOS_DRY_RUN|OCR_PROVIDER|PREVIEW' ~/basira/.env
nano ~/basira/.env
```
- Set or add `BASIRA_OCR_PROVIDER=mobile_cloud`.
- Delete or set to `false` any line from the grep that turns a feature on: `...FACE_RECOGNITION=true`, `...DEPTH...=true`, `BASIRA_DISTANCE_MODE=auto` (use `off`), colour, clothing, currency, emotion, scene VLM.
- Leave `BASIRA_SOS_DRY_RUN` unset or `true`: a real SOS needs your separate approval.

**4. Boot service and health timer**, without reinstalling packages:
```bash
bash ~/basira/app/scripts/deploy/setup_pi.sh --edition full --service-only
bash ~/basira/release-tool.sh --start        # starts it; rolls back automatically if it is unhealthy
```

**5. Rehearsal** (about 6 minutes; obstacle warnings pause during the two recovery tests):
```bash
bash ~/basira/app/scripts/deploy/demo_rehearsal.sh
sudo reboot
# after about 2 minutes, without logging in on the Pi itself:
ssh mohaned@192.168.100.193 "bash ~/basira/app/scripts/deploy/demo_rehearsal.sh --after-reboot"
```
Bring the reports back (CMD): `scp mohaned@192.168.100.193:basira/data/validation/rehearsal-* .`, then send them to Claude.

**6. Demo network** (once, on the Pi). Save the phone's hotspot so the Pi joins it at boot:
```bash
sudo nmcli connection add type wifi ifname wlan0 con-name demo-hotspot ssid "<HOTSPOT NAME>" \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "<PASSWORD>" connection.autoconnect yes connection.autoconnect-priority 20
```

**Undo:** `sudo systemctl stop basira && bash ~/basira/release-tool.sh --rollback` puts 74fb463 back from the backup.

## Part D — the standalone Android app

1. Copy `dist\basira-android-bde2700.apk` to the phone over USB, or a cloud drive you trust.
   - Check its SHA-256 first: `certutil -hashfile basira-android-bde2700.apk SHA256` must match `basira-android-bde2700.apk.sha256`.
2. On the phone, open the file and allow your file manager to "install unknown apps". The app is called **Basira** (`org.basira.glasses`). It runs without Expo Go, Metro, ngrok or the PC.
3. **Pair with the glasses** (once):
   - Phone and Pi must be on the same network (the hotspot).
   - On the Pi run `bash ~/basira/app/scripts/deploy/pair_phone.sh`. It prints the address and a 6-digit code; enter both in the app.
   - When the app asks for location, it is used only for SOS.
4. **Reading:** open Reading settings.
   - The service address is already filled in: `https://basira-ocr-production.up.railway.app`.
   - Enter the service token from `C:\Users\Mohanad sherif\basira-secrets\ocr-phone-token.txt`: 23 characters, lowercase, with dashes. Open it in Notepad, type it on the phone, and don't send it by chat or e-mail.
   - Switch **Cloud reading** on, then **Check reading service**: it should say *Reading service ready*.
5. Everything is kept in the phone's secure storage. After a phone or app restart, the app reconnects on its own, and it looks for the glasses if their address changed.

Readings left in the approved test budget: 9 of 10. About $0.099 of the $0.10 is unused.

## Part E — update 5c3664a to 1408d1b on the Pi (spoken names, preview stalls, camera recovery)

What changed and why: `FACE_NAMES_AND_PREVIEW_STALLS.md`. **Not deployed yet.**

Facts for this update:
- The models, the pinned packages, the profile and the service files are the same as in 5c3664a. No package step is needed.
- `~/basira/.env`, `~/basira/data` (faces, settings, SOS database) and the pairing token are not touched. Phones stay paired.
- No setting has to be added. Face recognition and the preview stay on only because your `.env` says so: the profile has them off.
- Obstacle warnings are off from `stop` (step 2) until the service is healthy again (step 3). Do it sitting down.

**1. Copy and verify (Windows, CMD).** Use the Pi's current address.
```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-demo\dist"
ssh mohaned@192.168.100.193 "df -h ~ && mkdir -p ~/basira-staging"
scp basira-full-1408d1b.tar.gz basira-full-1408d1b.tar.gz.sha256 mohaned@192.168.100.193:basira-staging/
```
SHA-256: `23ed3f4e4d71059913e87af08012427ece8ac0b99a7b902fa1e76224f37a4ca3`. Step 2 checks it.

**2. On the Pi: check, stop, install.**
```bash
cd ~/basira-staging
sha256sum -c basira-full-1408d1b.tar.gz.sha256                 # must print: OK
tar -xzf basira-full-1408d1b.tar.gz
grep -nE 'FACE_RECOGNITION|FACE_EVAL_LOG|OCR_PROVIDER|PREVIEW_ENABLED|SOS_DRY_RUN' ~/basira/.env   # note what it says
sudo systemctl stop basira
bash basira-full-1408d1b/app/scripts/deploy/install_release.sh --check     # changes nothing
bash basira-full-1408d1b/app/scripts/deploy/install_release.sh --install   # backs up 5c3664a first
```
`--check` reports a running service as a problem, so stop it first. If `--check` fails, nothing was changed: `sudo systemctl start basira` brings 5c3664a back.

**3. Start with the health check.** It rolls back to 5c3664a by itself if the new release is unhealthy.
```bash
bash ~/basira/release-tool.sh --start
cat ~/basira/app/RELEASE                                       # source_revision=1408d1b
ls ~/basira/data/faces                                         # the enrolled faces are still there
```

**4. Check the name.** Wait until the log says the announcements are ready, then stand in front of the glasses:
```bash
journalctl -u basira -f | grep --line-buffered -E 'Announcements of enrolled|Face|between processed'
```
Expected: "Mohanad is in front of you" in the headphones. The app's diagnostics view lists the sentence only when it was played to the end.

**5. Measure cloud reading on the Pi** (about 2 minutes, nothing is sent to Railway or OpenAI). Close the Basira app and wait 30 s first. Aim the glasses at something with detail: photographs of a blank or dark scene are refused.
```bash
cd ~/basira/app
export BASIRA_API_TOKEN=$(sed -n 's/^BASIRA_API_TOKEN=//p' ~/basira/.env | tr -d "\"'")
~/basira/venv/bin/python scripts/benchmarks/benchmark_ocr_recovery.py \
    --environment "Pi 5, release 1408d1b" --out ~/basira/data/ocr_recovery_1408d1b.json
unset BASIRA_API_TOKEN
journalctl -u basira --since "1 hour ago" --no-pager | grep "between processed"       # every long gap and its cause
```
The report holds numbers only: no pictures, no names, no token.

**6. Update the Android app.** Open `dist\basira-android-1408d1b.apk` on the phone and choose *Update*. Do not uninstall the old app first: that would delete the pairing and the reading token. The old app also works with the new release, but it lacks the fixes for lost connections and the new camera states.

**Roll back by hand at any time:**
```bash
bash ~/basira/release-tool.sh --list-backups                   # the newest one should say: release 5c3664a
sudo systemctl stop basira
bash ~/basira/release-tool.sh --rollback                       # or --rollback <stamp from the list>
cat ~/basira/app/RELEASE                                       # source_revision=5c3664a
sudo systemctl start basira && bash ~/basira/health-gate.sh     # not --start: it could undo the rollback
```
The rollback keeps `.env`, faces, pairing and SOS data as they are, and saves 1408d1b as a `*-before-rollback` backup.

## Part F — install release candidate eca5612 (1408d1b + obstacle delivery + OCR connectivity)

What it contains and how it was tested: `RELEASE_CANDIDATE_INTEGRATION.md`. **Not deployed yet.**
It replaces whatever the Pi runs now (5c3664a, or 1408d1b if Part E was done). Part E is not needed
first.

Facts for this update:
- Models, pinned packages, profile and service files are the same as in 5c3664a and 1408d1b, so no
  package step is needed.
- `~/basira/.env`, `~/basira/data` (faces, settings, SOS database) and the pairing token are not
  touched, so phones stay paired.
- One optional new setting: `BASIRA_ALERT_RETRY_SECONDS` (default 1). Don't add it.
- Obstacle warnings are off from `stop` (step 2) until the service is healthy again (step 3). Do it
  sitting down.

**1. Copy and verify (Windows, CMD).** Use the Pi's current address.
```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-demo\dist"
certutil -hashfile basira-full-eca5612.tar.gz SHA256
ssh mohaned@192.168.100.193 "df -h ~ && mkdir -p ~/basira-staging"
scp basira-full-eca5612.tar.gz basira-full-eca5612.tar.gz.sha256 mohaned@192.168.100.193:basira-staging/
```
SHA-256: `ed05045a9ed3908dd1fb617b4035330457affd1ccf3d4fdb790b003ae800886e`. Step 2 checks it again.

**2. On the Pi: check, stop, install.**
```bash
cd ~/basira-staging
sha256sum -c basira-full-eca5612.tar.gz.sha256                 # must print: OK
tar -xzf basira-full-eca5612.tar.gz
cat ~/basira/app/RELEASE                                       # note the current source_revision
sudo systemctl stop basira
bash basira-full-eca5612/app/scripts/deploy/install_release.sh --check     # changes nothing
bash basira-full-eca5612/app/scripts/deploy/install_release.sh --install   # backs up the current release first
```
If `--check` fails, nothing was changed, and `sudo systemctl start basira` brings the old release back.

**3. Start with the health check.** It rolls back by itself if the new release is unhealthy.
```bash
bash ~/basira/release-tool.sh --start
cat ~/basira/app/RELEASE                                       # source_revision=eca5612
ls ~/basira/data/faces                                         # the enrolled faces are still there
```

**4. Update the phone.** Open `dist\basira-android-eca5612.apk` on the phone and choose **Update**.
Don't uninstall first: that deletes the pairing and the reading token. It has the same signing key
as the installed app.

**Roll back by hand at any time:**
```bash
bash ~/basira/release-tool.sh --list-backups                   # the newest one names the release you had
sudo systemctl stop basira
bash ~/basira/release-tool.sh --rollback                       # or --rollback <stamp from the list>
cat ~/basira/app/RELEASE                                       # the previous source_revision
sudo systemctl start basira && bash ~/basira/health-gate.sh     # not --start: it could undo the rollback
```
The rollback keeps `.env`, faces, pairing and SOS data, and saves eca5612 as a `*-before-rollback`
backup. To roll the phone back, install the previous APK over it with **Update**. All the APKs share
one signing key.

**Hardware checklist** (about 20 minutes; keep the log open):
```bash
journalctl -u basira -f | grep --line-buffered -E 'Announcements of enrolled|\[OCR\]|between processed|Voice'
```
1. **Health:** the app's health panel shows Glasses Connected, Camera Working, Obstacle detection
   Active and Voice on.
2. **Detection speed:** run
   `journalctl -u basira --since "10 min ago" | grep -c "between processed"`. A few lines during
   readings are normal; many lines outside readings are not.
3. **Face name:** stand in front of the glasses. Expected: "Mohanad is in front of you" once. If a
   danger warning plays at the same moment, the name follows about 1 s after it.
4. **Urgent warning:** walk towards a parked car or bicycle until "Danger! … very close, stop
   immediately". It should start at once, even while "Warning, car, …" is playing (that sentence is
   cut off).
5. **Repetition:** stand still in front of one object for 1 minute and count how often it is
   announced. Report it if it is more than about once every 10 s.
6. **Reading:** press Read text 3 times with good Wi-Fi. All three should complete. The log shows
   `[OCR] Job … completed […]` with the stage times.
7. **Cancel:** press Read text, then Cancel. Expected: "Reading cancelled", and the next reading
   works.
8. **Wi-Fi drop:** during a reading, switch the phone's Wi-Fi off for about 5 s and on again.
   Expected: "The phone lost its connection to the glasses…", or the reading completes. The next
   reading must not be refused.
9. **Live preview:** open the preview in the app during detection. It resumes about 2 s after each
   reading.
10. **Wi-Fi power saving:** run `iw dev wlan0 get power_save`, and note `phone_gap_max` from any
    failed reading.

Send back the `[OCR] Job` and `between processed` lines, and the answers to items 3–5 and 8.

## On the day (no terminal)

1. Switch on the phone's hotspot (or be on the demo Wi-Fi). Power the glasses.
2. Open the Basira app. The health panel should show:
   - Glasses **Connected**
   - Camera **Working**
   - Obstacle detection **Active (offline)**
   - Voice **Voice on**
   - Reading service **ready**
3. Obstacle detection and voice alerts work without internet.
4. Press **Read text**. The glasses take three photos, the phone sends them to the reading service, and the glasses speak the text.

| The panel shows | Meaning | What to do (no terminal) |
|---|---|---|
| Glasses **Searching…** | The app is looking for the glasses at a new address | Wait up to ~30 s. Check the Pi is powered and on the same hotspot. |
| Glasses **Not connected** for > 2 min | The Pi did not join the network, or the service is restarting | Power-cycle the Pi. Systemd and the health timer restart the software on their own. |
| Camera **Lost** | The CSI cable is loose | Reseat it. Detection resumes without a restart. |
| Reading service: *cannot reach* | The phone has no internet | Turn on mobile data. Detection still works. |
| Reading service: *refused this phone's token* | The token was mistyped or revoked | Re-enter it in Reading settings. |
| Reading service: *missing its server settings* / *OpenAI refused the key* | Railway variables | Fix them in the Railway dashboard (browser), then **Check reading service**. |
| Reading service: *daily limit reached* | A spending ceiling was hit | Raise `OCR_DAILY_BUDGET_USD` in Railway, or wait until 00:00 UTC. |

## Android emulator test of the APK (2026-12-18, no paid call)

Setup: the release APK on the `Medium_Phone_API_36.1` emulator, with no Expo Go installed and no Metro used. On the PC:
- the **real** Pi API server and controller, with reading set to `mobile_cloud`, a stub camera (three different stills printed "PLATFORM 3"), a stub voice that prints what the glasses say, and SOS dry run;
- the **real** cloud backend with the scripted stand-in for OpenAI (`tests/serve_with_fake_openai.py`).

Results:
- **Launch:** the standalone app starts from its embedded bundle.
- **Connection:** pairing with the API token works.
- **Health panel:** shows Glasses Connected, Camera Working, Obstacle detection Active (offline), Voice on.
- **Saved settings:** the connection and the reading settings survive an app restart and a reinstall (SecureStore).
- **Reading service check:** shows *Reading service ready* against the backend.
- **Full reading:** glasses capture three stills → phone downloads 3 JPEGs (~98 KB) → one multipart POST with `Content-Length` → result checked → glasses speak "Platform 3" and "رصيف ٣". A whole job takes 1.1–2.2 s.
- **Glasses restart:** with the mock glasses stopped and started again, the app reconnected within about 1 s. Its first request was the token-proof `/health?challenge=…`.

Problems found and fixed (commit d36d8e0, tests added):
1. **The app crashed** ("Basira keeps stopping", `alerts.length` of undefined). A cut-off JSON reply was turned into `{}`. An unreadable or wrong-shaped reply is now a failed round, never a crash.
2. **The reading hung until the glasses' 45 s deadline.**
   - `expo/fetch`'s `arrayBuffer()` never settled on a broken transfer. Android now uses React Native's fetch for the photographs, the body read has a deadline, a broken transfer is retried twice, and a failed download is reported to the glasses at once ("The photographs are unclear").
3. **The pairing form flickered in and pushed the screen down** after one slow round. It now appears only after a refused token or three failed rounds.

**Still open:** in the emulator, about half of the photograph transfers from the glasses ended early (`java.net.ProtocolException: unexpected end of stream`).
- The same server, read by a strict client on the PC, delivered 15 of 15 photographs and 60 of 60 JSON rounds complete. The emulator reaches the PC only through userspace relays (10.0.2.2 NAT and `adb reverse`), so they are the likely cause.
- With the retries, 4 of 5 consecutive readings succeeded and the fifth was announced as a failure within about 1.6 s. Nothing hung.
- **Check this on the real phone over Wi-Fi.** `adb logcat | grep "basira ocr"` shows `retrying image` lines if it happens there too.

## Verified here, and not verified

Verified on this PC on 2026-12-17:
- Backend: 107 tests pass, 23 of them new:
  - the status endpoint and the provider check
  - the daily request and budget ceilings, billed-failure accounting and UTC rollover
  - `check_deployment.py`
- The real entry point (`uvicorn main:app`, as the Dockerfile runs it) served `/healthz`. `/api/v1/status` reported a deliberately fake key as `provider_auth` through OpenAI's free models endpoint, and refused a missing token with 401. The Docker image itself was not built (Docker was not running).
- Pi Python: API, app-mode and deployment suites pass, including:
  - the `/health` proof
  - the hostname in `/status`
  - the watchdog requiring the API thread
  - the systemd unit and health timer files
  - the probe's decisions, with stand-in `systemctl`, `curl` and `pgrep` (6 tests)
- Full Pi suite: 1240 passed, 28 skipped, 3 failed. The 3 are `test_pi_migration` model checks: the exported model binaries are untracked, so this fresh worktree does not have them.
- The real Pi API server answered a JavaScript discovery probe. The HMAC proof matched across Python and JS, a wrong token was refused, and discovery found the server.
- Mobile: all 171 Node tests pass, 31 of them new (SHA-256 and HMAC against Node crypto, candidate order, an impostor refused, hotspot and new-subnet discovery, reconnect timing, service health states, the health panel).
- The JS bundle compiles (`expo export`). `expo prebuild` generated the Android project. The Gradle release build stopped at the missing NDK (above), so **no APK was produced yet**.

Not verified, so rehearse them:
- Nothing ran on the Raspberry Pi: the boot, the timer, the restart behaviour or the journal output.
- Nothing ran on a real phone: discovery timings on real Wi-Fi, `expo-network` addresses on a hotspot, or `.local` resolution.
- No Railway deployment and no real OpenAI call were made.
- `check_deployment.py` was not run against a live service.
