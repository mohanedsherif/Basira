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

### Steps

1. **You, in a terminal (once):** `railway login`. It opens the browser.
   - Connect GitHub when Railway offers it, for the Full Trial.
   - Claude cannot log in for you.
2. **Phone token:** already created on 2026-12-18 in `C:\Users\Mohanad sherif\basira-secrets\ocr-phone-token.txt`. Only your Windows account can read that folder. The SHA-256 is in `ocr-phone-token.sha256.txt` next to it.
3. **Deploy:** from `cloud\ocr_backend`, run `railway init -n basira-ocr`, then `railway up --detach`.
4. **Volume and variables:**
   - Run `railway volume add --mount-path /data`.
   - Run `railway variables --set ...` for every value in the table above. Add `BASIRA_OCR_CLIENT_TOKEN_SHA256=<the digest>`.
5. **OpenAI key: you only, in the Railway dashboard.** Service → Variables → New `OPENAI_API_KEY`, then ⋮ → **Seal**. Use a key from the `basira-demo` project with the hard limit on. Never paste the key into a chat, a file or the app.
6. **Dashboard settings** (railway.json is deprecated): Healthcheck Path `/healthz`, Restart policy On failure, 1 replica.
7. **HTTPS address:** `railway domain`, or Settings → Networking → Generate Domain.
8. **Free check:** `python cloud/ocr_backend/scripts/check_deployment.py https://<name>.up.railway.app`. Paste the token from the file when asked. It must print `READY`, and `persistent` must be true in the limits line.
9. The **first paid reading** (≤ $0.10 in total) needs your go-ahead.

## Part B — the phone app (standalone, no PC on the day)

**Android (recommended; free).** Built locally on this PC from `mobile/`. The `android/` folder is generated and is not committed.

Prerequisite: on this PC the NDK folder `%LOCALAPPDATA%\Android\Sdk\ndk\27.1.12297006` exists but is **empty**, so the first build attempt (2026-12-17) failed with `[CXX1101] NDK ... did not have a source.properties file`. To fix it:
- Open Android Studio → Settings → Languages & Frameworks → Android SDK → **SDK Tools**.
- Tick *Show Package Details*, then **NDK (Side by side) 27.1.12297006** (React Native 0.88 asks for this version).
- Apply. It is about 1.5 GB.
```
cd mobile
echo EXPO_PUBLIC_BASIRA_OCR_ENDPOINT=https://<name>.up.railway.app > .env   # optional: built-in address
npx expo prebuild --platform android
cd android && gradlew assembleRelease -PreactNativeArchitectures=arm64-v8a
```
Install `android/app/build/outputs/apk/release/app-release.apk` on the phone (allow "install unknown apps").
- It is signed with the debug key: fine for a demonstration, not for a store.
- Build in a folder without spaces in the path if Gradle or CMake fails on `Mohanad sherif`.

**iPhone.** A standalone iPhone app needs an Apple Developer account ($99/year, your decision) and EAS Build or a Mac. Without one, the iPhone needs Expo Go plus Metro running on the PC, which means a terminal on the day. For a no-terminal demo, use the Android build.

In the app, once:
1. Connect to the glasses. On the Pi: `bash ~/basira/app/scripts/deploy/pair_phone.sh`, then enter the address and code.
2. Open Reading settings:
   - Service address: built in, or type `https://<name>.up.railway.app`.
   - Enter the service token.
   - Switch **Cloud reading** on.
   - Press **Check reading service**: it should say *Reading service ready.*

The address, glasses token and service token survive app restarts (SecureStore).

## Part C — the glasses (Raspberry Pi), once

1. Install this release in the usual way (`deploy_pi.sh` or `install_release.sh`; see `BASIRA_PI_DEPLOYMENT_HANDOFF.md`).
2. Add the reading provider to `~/basira/.env`:
   ```
   BASIRA_OCR_PROVIDER=mobile_cloud
   ```
   Leave every other feature flag as the profile sets it.
3. Install the boot service and the health timer:
   `bash ~/basira/app/scripts/deploy/setup_pi.sh --edition full --service`
   - It enables `basira.service` and `basira-health.timer` at boot.
   - It re-runs the dependency checks, so expect it to take a few minutes.
4. Save the demo network on the Pi, so it joins on its own. Example for a phone hotspot (higher priority wins):
   ```
   sudo nmcli connection add type wifi ifname wlan0 con-name demo-hotspot ssid "<HOTSPOT NAME>" \
       wifi-sec.key-mgmt wpa-psk wifi-sec.psk "<PASSWORD>" connection.autoconnect yes connection.autoconnect-priority 20
   ```
5. **Rehearse the cold start:**
   - `sudo reboot`. Do not log in.
   - Within about 1–2 minutes the glasses say they are ready.
   - The app turns green without any input.
   - Then turn the hotspot off and on, and power-cycle the Pi. The app should show **Searching**, then **Connected**.
   - Check the journals: `journalctl -u basira -b` and `journalctl -u basira-health -b`.

Which network to use on the day:
- **iPhone hotspot**: always `172.20.10.0/28`, which the app always searches. Most reliable.
- **Travel router or home Wi-Fi**: the address changes only within the same network, which the app searches.
- **Android hotspot**: newer Android versions may pick a different subnet. The app finds the glasses only if the phone reports its own address there, or if `<hostname>.local` resolves. Rehearse it on the exact phone. If it fails, use an iPhone hotspot or a router.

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
