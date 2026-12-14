# BASIRA Core — Raspberry Pi Deployment Checklist

For: deploying BASIRA Core to the Raspberry Pi 5 (Trixie, Python 3.13.5, IMX708) by the
archive route (the Pi accepts password SSH only). Prepared 2026-11-21 from branch
`basira-phase1-safety-fixes`, commit `21fe27a`. **Not executed: nothing has been deployed.**
Do not start until deployment is explicitly approved.

Every step lists **who runs it**, the **command**, and the **pass criterion**. Steps are tagged:

- **[NO SPEAKER]** can run and pass with no audio device attached (the Pi's current state);
- **[SPEAKER]** needs a real, audible output device and a person listening;
- **[PHONE]** needs the phone on the same private Wi-Fi.

Hard rules for the whole procedure: no `apt remove`/`purge`, no `pip` outside `~/basira/venv`,
nothing under `~/yolo` is touched, `BASIRA_SOS_DRY_RUN` stays `true`, the camera ribbon is never
handled with power on.

---

## A. Before anything changes (read-only)

| # | Tag | Where | Command | Pass |
|---|---|---|---|---|
| A1 | NO SPEAKER | PC | `git status --short` and `git log -1 --format=%h` | clean tree (except untracked `audit_reports/`); commit is the approved one |
| A2 | NO SPEAKER | Pi | `bash -s < scripts/deploy/pi_preinstall_checks.sh > pi_preinstall.txt` (from the PC, as before) | §2b shows **0 upgraded, 0 to remove**; same day as the install |
| A3 | NO SPEAKER | Pi | Record the Debian PyTorch baseline: `dpkg-query -W python3-torch python3-torchvision`; `/usr/bin/python3 -c "import torch,torchvision;print(torch.__version__,torchvision.__version__,torchvision.ops.nms(torch.tensor([[0.,0,10,10],[1,1,11,11]]),torch.tensor([.9,.8]),.5).tolist())"` | `2.6.0+dfsg-7`, `0.21.0-3`, nms `[0]`; save the output |
| A4 | NO SPEAKER | Pi | Record the YOLO environments: `ls -la --time-style=full-iso ~/yolo ~/yolo/venv ~/yolo/venv-fixed > ~/yolo-before.txt` | file saved (compared in G3) |
| A5 | NO SPEAKER | Pi | `free -h; df -h ~; vcgencmd get_throttled; vcgencmd measure_temp` | ≥ 4 GB free disk, `throttled=0x0` |

## B. Build and transfer the release (SHA-256)

| # | Tag | Where | Command | Pass |
|---|---|---|---|---|
| B1 | NO SPEAKER | PC | `python scripts/deploy/build_release.py --edition core --archive` | prints `basira-core-<rev>.tar.gz` and its SHA-256; refuses a dirty tree |
| B2 | NO SPEAKER | PC | Note the SHA-256 printed and the `.manifest.json` commit | commit = A1 |
| B3 | NO SPEAKER | PC → Pi | `scp dist/basira-core-<rev>.tar.gz dist/basira-core-<rev>.tar.gz.sha256 <user>@<pi>:~/basira-staging/` | copied |
| B4 | NO SPEAKER | Pi | `cd ~/basira-staging && sha256sum -c basira-core-<rev>.tar.gz.sha256` | `OK` (and equals B2) |
| B5 | NO SPEAKER | Pi | `tar -xzf basira-core-<rev>.tar.gz` | extracted outside `~/basira` |
| B6 | NO SPEAKER | Pi | `bash basira-core-<rev>/app/scripts/deploy/install_release.sh --check` | `Preflight passed`; app and model manifests match; `trixie, Python 3.13` OK; apt PyTorch reported as WARN (kept) |
| B7 | NO SPEAKER | Pi | `bash basira-core-<rev>/app/scripts/deploy/install_release.sh --install` | `installed files match their manifests`; `~/basira/release-tool.sh` and `~/basira/health-gate.sh` exist |

## C. Packages, environment, PyTorch preservation

| # | Tag | Where | Command | Pass |
|---|---|---|---|---|
| C1 | NO SPEAKER | Pi | `cd ~/basira/app && bash scripts/deploy/setup_pi.sh --edition core --keep-system-torch` (no `--service` yet) | prints the apt plan; **"The plan only adds packages"**. If it prints "apt would remove/upgrade", nothing was installed: stop and report |
| C2 | NO SPEAKER | Pi | (same run) | `pip check: no problems in Basira's packages`; `check_torch.py --expect-cpu` → `RESULT: PASS`, torch `2.12.1+cpu` from `~/basira/venv/...`, nms OK; Debian copy reported as shadowed (WARNING, not PROBLEM) |
| C3 | NO SPEAKER | Pi | `~/basira/venv/bin/python -c "import sys,torch;print(sys.prefix, torch.__file__)"`; `grep include-system ~/basira/venv/pyvenv.cfg` | prefix `~/basira/venv`; torch inside it; `include-system-site-packages = true` (for Picamera2) |
| C4 | NO SPEAKER | Pi | Repeat A3 exactly | identical to A3: Debian PyTorch untouched |
| C5 | NO SPEAKER | Pi | `ls -la --time-style=full-iso ~/yolo ~/yolo/venv ~/yolo/venv-fixed \| diff ~/yolo-before.txt -` | no differences |

## D. Verification without audio

| # | Tag | Where | Command | Pass |
|---|---|---|---|---|
| D1 | NO SPEAKER | Pi | `bash scripts/deploy/verify_pi.sh --no-audio` | exit 0; every line PASS or SKIP. In particular: checksums, PyTorch pair, Picamera2 import, **CSI camera detected** (`0 : imx708`), **capture frames** (≥ 5 FPS, not blank), **model inference on a real frame** (NCNN 416, prints ms and labels), Piper EN and AR voices present, `.env` 600, **SOS is in the intended mode (dry_run)** |
| D2 | NO SPEAKER | Pi | Hold a red object in front of the lens; open `~/basira/data/verify_*/camera_check.jpg` | red looks red (BGR order correct) |
| D3 | NO SPEAKER | Pi | `PYTHONPATH=~/basira/app/src ~/basira/venv/bin/python ~/basira/app/scripts/benchmarks/benchmark_models.py --models ~/basira/models/exported/yolo11n/yolo11n_416_ncnn_model --threads 3 --runs 100 --out ~/basira/data/bench_quick` (service stopped) | completes, 0 failures; record median/p95 (**first real Pi numbers**) |

## E. Service, health gate, API

| # | Tag | Where | Command | Pass |
|---|---|---|---|---|
| E1 | NO SPEAKER | Pi | `bash scripts/deploy/setup_pi.sh --edition core --keep-system-torch --service` | unit installed and enabled, linger on; apt step says "All present; apt is not run" |
| E2 | NO SPEAKER | Pi | `bash ~/basira/release-tool.sh --start` | `HEALTHY: active and answering for 20s`, exit 0. If unhealthy on this first install it stays stopped: read `journalctl -u basira -n 100 --no-pager` |
| E3 | NO SPEAKER | Pi | `journalctl -u basira -n 60 --no-pager` | model loaded (NCNN 416), `[Camera] picamera2 opened`, `[API] Listening on 0.0.0.0:8765`; **no token or pairing code in the log** |
| E4 | NO SPEAKER | Pi | `curl -fsS http://127.0.0.1:8765/health; curl -fsS http://$(hostname -I \| awk '{print $1}'):8765/health` | both `{"ok": true}`. (Do not rerun the whole `verify_pi.sh` while the service runs: its camera checks cannot open a camera the service holds) |
| E5 | PHONE | Pi + phone | `bash ~/basira/app/scripts/deploy/pair_phone.sh`, then enter the address and code in the app | app goes Online; status, live detections and SOS history appear; the code fails if used again |
| E6 | PHONE | phone | Mute in the app | banner "Muted: only danger warnings and SOS messages are spoken" |
| E7 | NO SPEAKER | Pi | The app banner (or `/status`) with no speaker attached | "Speaker not confirmed yet" or "No working speaker" (never "Voice on") |

## F. SOS dry run (no message may leave the Pi)

| # | Tag | Where | Command | Pass |
|---|---|---|---|---|
| F1 | NO SPEAKER | Pi | `grep -E '^BASIRA_SOS_DRY_RUN' ~/basira/.env` | `true` (or absent: profile default `true`) |
| F2 | PHONE | phone | Hold SOS in the app | "Test mode: nothing was sent to anyone"; a history row with status dry_run; no Cancel button (already ended) |
| F3 | NO SPEAKER | Pi | `sqlite3 ~/basira/data/basira.sqlite3 "select status, source from sos_events order by created_at desc limit 3"` | `dry_run` |
| F4 | — | — | Live Telegram SOS (P-12) | **NOT part of this checklist.** Needs separate approval and a consenting recipient |

## G. Speaker setup and audible checks

| # | Tag | Where | Command | Pass |
|---|---|---|---|---|
| G1 | SPEAKER | Pi | Connect the USB/Bluetooth speaker; `wpctl status` | a sink other than "Dummy Output" is marked `*` (else `wpctl set-default <id>`) |
| G2 | SPEAKER | Pi | `sudo systemctl stop basira && bash scripts/deploy/verify_pi.sh` **in an interactive SSH session** | "Audio output is a real device" PASS, "Speaker plays a sentence" PASS, answer `y` → "Sentence heard by a person" PASS |
| G3 | SPEAKER | Pi | `PYTHONPATH=~/basira/app/src BASIRA_ENV_FILE=~/basira/.env BASIRA_PROFILE=basira-core BASIRA_RUNTIME_DIR=~/basira/data BASIRA_MODELS_DIR=~/basira/models ~/basira/venv/bin/python -m basira.speech.voice --say "مرحبا، هذا اختبار" --lang ar` | exit 0 and audible, intelligible Arabic (a native speaker judges) |
| G4 | SPEAKER | Pi | `bash ~/basira/release-tool.sh --start`; walk toward the camera | "Danger! Person is very close, stop immediately" heard; mute in the app, repeat → the danger warning **is still spoken** |
| G5 | SPEAKER | Pi | Unplug the speaker while the service runs | app banner turns "No working speaker" after the next sentence; plug back in → voice returns within `BASIRA_AUDIO_RETRY_SECONDS` (5 s) |

## H. Real hardware performance (record everything; Pi numbers only)

Follow `audit_reports/PERFORMANCE_AUDIT.md` §5, with the service stopped (`sudo systemctl stop basira`):

| # | Tag | What | Command | Record |
|---|---|---|---|---|
| H1 | NO SPEAKER | Environment | `python scripts/deploy/inspect_raspberry_pi.py --out …/environment.json` | governor, temp, throttled, voltage |
| H2 | NO SPEAKER | Model sweep + accuracy + 30 min CSI soak + tests | `bash scripts/deploy/run_pi_validation.sh` (exits non-zero if tests fail) | FPS/latency per size and threads, accuracy vs Windows, temperature curve, RSS |
| H3 | NO SPEAKER | Live pipeline | `benchmark_stream.py --camera --model …416… --threads 3 --minutes 10` | inference FPS, e2e median/p95, stale, failures |
| H4 | SPEAKER | Alert latency | phone video of a person stepping into view + the speaker, 20 trials | frame entry → first audible word, distribution |
| H5 | SPEAKER | Overnight soak | service running with `BASIRA_PERFORMANCE_LOGGING=true` | `systemctl show -p NRestarts basira` = 0, no throttling, RSS slope |

Label every number "Raspberry Pi 5 8 GB, Trixie, ncnn 1.0.20260526, 3 threads, governor, ambient °C".

## I. Health checks and rollback drills

| # | Tag | Where | Command | Pass |
|---|---|---|---|---|
| I1 | NO SPEAKER | Pi | `sudo systemctl kill -s SIGKILL basira`; wait 10 s; `systemctl status basira` | restarted by systemd (Restart=on-failure); NRestarts +1 |
| I2 | NO SPEAKER | Pi | `sudo kill -STOP $(systemctl show -p MainPID --value basira)`; wait 40 s | watchdog kills and restarts it (WatchdogSec=30); then `kill -CONT` is unnecessary |
| I3 | NO SPEAKER | Pi | Rollback drill once a second release exists: `sudo systemctl stop basira && bash ~/basira/release-tool.sh --rollback && bash ~/basira/release-tool.sh --start` | previous release healthy; `install-history.log` records both |
| I4 | NO SPEAKER | Pi | Camera loss: power off, disconnect the ribbon, power on | spoken/app "camera lost" warning (speaker for audio); reconnect only with power off |

## J. Stop conditions (abort and report, do not improvise)

- `setup_pi.sh` reports apt removals or upgrades (C1), or `check_torch.py` fails (C2).
- A3 and C4 differ, or C5 shows changes under `~/yolo`.
- `release-tool.sh --start` reports UNHEALTHY twice.
- Any sign that an SOS left the Pi.
- `vcgencmd get_throttled` shows under-voltage.

## Summary: what is possible without a speaker

Without a speaker, sections A–F, H1–H3 and I1–I4 can all run and pass. They cover integrity, the
apt gate, PyTorch preservation, the separate venv, camera, NCNN inference, service health,
rollback, API and phone pairing, and the SOS dry run. **Nothing about audible alerts can be
validated until G1 passes**, and the end-to-end alert latency (H4) is the one number examiners
will ask for.
