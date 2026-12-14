# BASIRA — Security Review

Audit date: 2026-11-21 · Commit `c2db1a4`. Scope: Python backend, local API, SOS, mobile app, deployment scripts, ESP32 firmware, repository contents. No credentials are reproduced in this report.

## 1. Secrets and repository hygiene

| Check | Result | Evidence |
|---|---|---|
| Tracked secrets | **None found.** `prototypes/seesay/esp32/CameraHttpPoster/CameraHttpPoster.ino:9-10` holds Wi-Fi strings, but they are placeholders (checked by length and pattern without printing them) | manual scan |
| `.env`, faces, SQLite, Wi-Fi header, Pi reports | git-ignored (`.gitignore:31-56`). `hardware/esp32_camera/CameraWebServer/wifi_secrets.h` **exists locally** (ignored, not read in this audit). `pi_inspection.txt` / `pi_preinstall.txt` exist locally (ignored) | `ls`, `.gitignore` |
| Release secret scan | `build_release.py:129-133, 154-156` refuses releases with Telegram-token, `key=`/`token=` or private-key patterns. Allow-list packaging (`APP_INCLUDE`, lines 41-45) | code |
| Hard-coded network addresses | `prototypes/seesay/server.py:22` (a LAN camera IP, in a prototype); `scripts/deploy/pi_preinstall_checks.sh:5` comment and `BASIRA_TEST_RESULTS.md:5` contain the Pi's username and private LAN IP. `tests/test_app_modes.py::test_no_hardcoded_ip_addresses_or_user_paths_in_source` protects only `src/` | low sensitivity (private address); remove from docs before publishing the repo |
| Telegram token handling | Token only in `.env` (mode 600, set by `setup_pi.sh:177-183`). It is placed in the URL path (`sos.py:84`), but exceptions are logged by type only, never `str(e)` (`sos.py:96-98`); covered by `test_token_never_appears_in_an_error` | good |

## 2. Local HTTP API (`src/basira/api/server.py`)

| Area | Finding | Severity |
|---|---|---|
| Authentication | Static bearer token compared with `hmac.compare_digest` (lines 84-87). An empty token locks everything. `/health` returns only `{"ok": true}`. **No expiry, rotation, per-device tokens or lockout** (NFR-05 requires JWT) | P2 |
| Transport | **Plain HTTP.** The app allows cleartext (`mobile/app.json:34` `usesCleartextTraffic: true`; iOS `NSAllowsLocalNetworking`). Anyone on the same Wi-Fi (café or campus network) can read the token and then trigger SOS, mute the glasses (= silencing danger warnings, BUG-001), raise confidence to 0.95 (BUG-014) or delete faces. NFR-06 requires HTTPS | **P1** (because mute and confidence are safety controls) |
| Exposure | Default bind `127.0.0.1` (`config.py:309`): safe, but unusable by the phone (BUG-009). Users are told to set `0.0.0.0`, which also exposes the API on every interface, Ethernet included | P2 |
| Input validation | JSON body ≤ 64 KB; number checks with booleans rejected (lines 40-45); `voice_rate` regex; face id regex `^[A-Za-z0-9_-]+$` blocks path traversal (`test_face_delete_cannot_escape_the_directory`); SOS message truncated to 500 characters and `request_id` to 64. **Negative Content-Length blocks a thread** (BUG-022). Latitude/longitude ranges are not checked | P3 |
| Error disclosure | 500 replies say only "internal error"; details go to stdout (lines 100-102). `/status` returns `last_error` strings to authenticated clients | OK |
| Rate limiting | none. An authenticated client can create one SOS per cooldown window, and can poll without limit | P3 |
| Logging | Request logging disabled (line 52-53). OCR text, SOS messages and face names are not printed | OK |

## 3. SOS safety

| Control | Status | Evidence |
|---|---|---|
| Dry run by default | Yes: `config.py:317`, both edition profiles, `.env.example:52`. Real send needs dry-run off **and** a token **and** a chat id **and** a non-simulation profile (`sos.py:116-122`). Tests force simulation and trip on any `api.telegram.org` call (`tests/conftest.py:41-51`) | strong |
| Accidental trigger | GPIO requires a 2 s hold (`buttons.py:37`, `config.py:332`). The app uses a default long press (≈0.5 s, BUG-029) with no countdown or undo | P3 |
| Deduplication | 60 s cooldown plus `request_id` idempotency, but the id never expires (BUG-003) | P1 |
| Status honesty | "accepted ≠ delivered" wording is correct (`mobile/src/api.js:8-17`), but cancel-during-send gives a false status (BUG-002) | P1 |
| Persistence | WAL, `synchronous=FULL`, append-only history, schema version guard (`sos.py:128-143`) | good |
| Dependency on internet | The Pi must reach `api.telegram.org`. The design says "offline-first"; an SOS from the glasses fails after about 75 s of retries with no internet (`config.py:320-321`, base 5 s doubling ×5). There is no relay through the phone | P2 (design) |
| Location | Never sent by the app; never available from GPIO | P2 (feature) |

## 4. Privacy and biometric data

- Face embeddings are stored unencrypted as `.npz` in `~/basira/data/faces` (directory `chmod 700`, `setup_pi.sh:176`; files get the default umask). Deletion through the API is irreversible and has no confirmation (BUG-029). There is no consent record.
- The SOS database holds messages and coordinates in plain text under the same 700 directory.
- `deploy_pi.sh --migrate-data` copies faces only on request, with `umask 077` (`deploy_pi.sh:152-164`). Good.
- The ESP32 firmware (`hardware/esp32_camera/CameraWebServer/app_httpd.cpp:677-832`, Espressif's stock example) serves `/stream`, `/capture` and raw register-write endpoints (`/reg`, `/xclk`, `/pll`) **without authentication**, with `Access-Control-Allow-Origin: *`. If the ESP32 option is used, anyone on the Wi-Fi can watch the user's camera. Production uses CSI, so this affects the optional path only (P2 privacy if used).

## 5. Deployment and host

| Area | Finding | Severity |
|---|---|---|
| systemd hardening | `NoNewPrivileges=true`, `PrivateTmp=true`, `MemoryMax=6G`, non-root `User=` (`deployment/basira.service`). Missing: `ProtectSystem=strict`, `ProtectHome=read-only` + `ReadWritePaths=~/basira/data`, `RestrictAddressFamilies`, `CapabilityBoundingSet=` | P3 |
| apt use | `apt-get install -y` without a simulation or removal guard (BUG-006) | P1 |
| pip use | Pinned, `--no-deps --only-binary=:all:`, pip config ignored (`setup_pi.sh:131-143`): good supply-chain hygiene. `pip install --upgrade pip` is unpinned (line 132). No hash pinning (`--require-hashes`) | P3 |
| Integrity | SHA-256 manifests verified on the Pi (`install_release.sh:133-136`, `deploy_pi.sh:131-139`, `verify_pi.sh:38-39`); archives refuse dirty trees (`build_release.py:233-235`) | good |
| Sudo use | Only for apt, `usermod`, `loginctl enable-linger`, writing the unit file, `systemctl` | acceptable |
| `.env` | created with `install -m 600`; `verify_pi.sh:52` checks mode 600 | good |
| Ultralytics phoning home | `YOLO_OFFLINE=true`, `YOLO_AUTOINSTALL=false` (`model_manager.py:190-201`) | good |

## 6. Thread safety (security-relevant)

- `Config` class attributes (`LANGUAGE`, `CONFIDENCE`, `VOICE_RATE`) are mutated from API threads without locks (`controller.py:43-53`). Single assignments are atomic in CPython, so there is no corruption, but the voice cache and the setting diverge (BUG-010).
- The face DB reload race (BUG-023) and the non-atomic busy flag (BUG-024) are low impact.

## 7. Recommendations (ordered)

1. Make danger warnings un-mutable (BUG-001). This also removes the most dangerous thing a network attacker could do through the API.
2. Constrain `confidence` to a safe range and announce changes by voice (BUG-014).
3. Add a pairing step that binds the API to the Wi-Fi interface and shows the token as a QR code. Add token rotation. If time allows, use TLS with a self-signed certificate pinned in the app.
4. Fix the SOS state bugs (BUG-002/003). Add a countdown with an undo in the app.
5. Add the apt simulation guard (BUG-006).
6. Before publishing the repository, remove the LAN IP and username from `BASIRA_TEST_RESULTS.md` and `pi_preinstall_checks.sh`.
7. If the ESP32 path is ever used, add HTTP basic auth to the firmware and remove the register endpoints.
