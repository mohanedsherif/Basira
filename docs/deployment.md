# Deploying Basira to a Raspberry Pi 5

**Status: not yet run on a real Raspberry Pi.** No Pi was reachable while this was written. The
scripts were exercised against a sandbox with a fake `ssh` (see `tests/test_deployment.py`).

On 2026-11-07 `setup_pi.sh` ran end to end in emulated ARM64 Debian Bookworm (Python 3.11) and
Trixie (Python 3.13), with the Raspberry Pi apt repository, so the apt package names, Picamera2
import, the locked Python packages, the NCNN model, offline Arabic and English speech and a
headless run of the whole app were all exercised on aarch64. That run found and fixed: a lock pin
that pip refuses on Python 3.11+, about 2.5 GB of CUDA libraries pulled in by PyPI's aarch64 torch,
and an abort at shutdown while the detector was still inside NCNN. 360 of 367 tests passed; the 7
others assert frame rates that emulation is far too slow to reach, so they need the real Pi.

Emulation says nothing about speed, temperature, the real camera or audio routing. Expect the
first real run to find something there.

## What you need

- Raspberry Pi 5, 8 GB, with 64-bit Raspberry Pi OS (Bookworm or Trixie)
- CSI camera connected, with the power off while you seat the ribbon
- Official 5 V / 5 A power supply and an active cooler; under-voltage and throttling spoil every measurement
- USB speaker, USB headset or Bluetooth speaker: the Pi 5 has no 3.5 mm headphone jack, and with no HDMI screen attached nothing is audible
- SSH enabled on the Pi, and an SSH key from your PC:

```bash
ssh-keygen -t ed25519            # once, on the PC, if you have no key
ssh-copy-id <user>@<pi-address>
```

To find the Pi: try `<hostname>.local`, or look in your router's device list.

## Layout on the Pi

```text
~/basira/app        code; replaced on each deploy; app.previous is the last release
~/basira/models     model files; app/models is a link to here
~/basira/data       faces, SOS database, audio cache; a deploy never touches this
~/basira/venv       native aarch64 environment, built on the Pi
~/basira/.env       secrets and device settings, mode 600
~/basira/backups    one folder per deploy
```

## Steps

Run these from the repository on your PC, in Git Bash or WSL:

```bash
# 1. Check access and see what would happen. Changes nothing.
bash scripts/deploy/deploy_pi.sh <user>@<pi-address> --dry-run

# 2. Back up, transfer, verify checksums, activate. Edition core is the default;
#    add --edition full for OCR, faces and the depth runtime.
bash scripts/deploy/deploy_pi.sh <user>@<pi-address> --with-eval-data
```

The two editions (`basira-core`, `basira-full`), the read-only first inspection and the full
step-by-step plan are in `BASIRA_RASPBERRY_PI_SETUP.md` at the repository root.

`--with-eval-data` also sends the 2,000 COCO evaluation images (about 330 MB), which the
Windows-versus-Pi accuracy comparison needs. Leave it out on later deploys.

Then on the Pi:

```bash
cd ~/basira/app
bash scripts/deploy/setup_pi.sh --edition core --service   # apt packages, venv, locked wheels, checks, service
# First time over an older installation: add --fresh-venv (the old venv is moved aside, not deleted).
# Log out and back in once, so new group memberships apply.
bash scripts/deploy/verify_pi.sh            # every part of the system, PASS / FAIL / SKIP
sudo systemctl start basira
journalctl -u basira -f
```

Then check it survives a reboot:

```bash
sudo reboot
# after it comes back:
systemctl status basira
bash ~/basira/app/scripts/deploy/verify_pi.sh --no-audio
```

And measure it. This takes about an hour, and its results go into `docs/performance_report.md`:

```bash
sudo systemctl stop basira
bash ~/basira/app/scripts/deploy/run_pi_validation.sh
```

## What each script does

| Script | Runs on | Purpose |
|---|---|---|
| `scripts/deploy/build_release.py` | PC | Copies an allow-list of files, writes SHA-256 manifests, refuses to continue if it finds a secret |
| `scripts/deploy/deploy_pi.sh` | PC | SSH check, verified backup, transfer, checksum verification, activation (needs SSH keys) |
| `build_release.py --archive` | PC | Versioned `basira-<edition>-<commit>.tar.gz` + `.sha256` + manifest; refuses uncommitted code |
| `scripts/deploy/install_release.sh` | Pi | Password-SSH route: `--check` preflight, `--install` (old files moved into `~/basira/backups/<time>/`), `--rollback` via `~/basira/release-tool.sh` |
| `scripts/deploy/pi_readonly_inspect.sh` | Pi (streamed over SSH) | Read-only report of hardware, OS, packages, camera, audio, network, conflicts |
| `scripts/deploy/pi_preinstall_checks.sh` | Pi (streamed over SSH) | Read-only: Debian torch dependents, apt **simulations**, existing venvs' torch/nms, real HTTPS to each index, audio outputs |

With Debian's `python3-torch` installed for other software, run `setup_pi.sh --keep-system-torch`: the venv's pinned `+cpu` pair shadows it, and `check_torch.py` proves both are imported from the venv and NMS runs.
| `scripts/deploy/setup_pi.sh` | Pi | apt packages, venv, dependencies, data directories, `.env`, voice cache, service |
| `scripts/deploy/verify_pi.sh` | Pi | Checks camera, model, speech, database, service, power |
| `scripts/deploy/camera_check.py` | Pi | Captures from the CSI camera and saves a frame so you can check colours |
| `scripts/deploy/run_pi_validation.sh` | Pi | Tests, speed, accuracy, sustained run on the real camera |
| `deployment/basira.service` | Pi | systemd unit: restart on failure, watchdog, memory limit |

## What is transferred

Sent: `src`, `scripts`, `tests`, `config`, `deployment`, `.env.example`, requirements, and the
model files listed in `scripts/deploy/build_release.py`.

Never sent: `.venv`, `.env`, `datasets` (unless you ask for the evaluation images), `.runtime`,
`mobile`, caches, logs, CUDA or Windows binaries. The `.pt` and NCNN files are portable; Python
packages are installed natively on the Pi.

Transfers use `rsync --partial` when available. Plain Git Bash has no rsync, so the script
compares checksums and sends only what differs, which means a rerun after a dropped connection
continues rather than starting over. Nothing goes live until every checksum matches.

## Secrets

`setup_pi.sh` creates `~/basira/.env` with a fresh API token. The Pi profiles set
`BASIRA_API_HOST=lan`: the API listens on the Wi-Fi, and serves only clients with a private,
loopback or link-local address (403 for anyone else).

To connect the phone, run `bash ~/basira/app/scripts/deploy/pair_phone.sh` on the Pi while the
service runs. It prints the Pi's address and a 6-digit pairing code; enter both
in the app, which exchanges the code for the token. The code works once, for two minutes, and five
wrong codes close it. Neither the code nor the token is written to the journal.

### Expo Web development CORS

CORS is off by default. Android Expo Go is a native client and needs no CORS setting. For local
Expo Web development only, add this exact allowlist entry to `~/basira/.env` (never `*`):

```bash
BASIRA_API_DEV_CORS_ORIGINS=http://localhost:8081
```

The setting permits only that origin to preflight and read API replies; it does not bypass Bearer
authentication or change pairing, SOS, or private-network checks. Remove the line (or leave it
empty) to disable browser access again.

Limits of plain HTTP: anyone on the same network who captures the traffic can read the token, and
with it mute the glasses, change the detection threshold, delete enrolled faces or raise an SOS.
Use a home network or the phone's own hotspot, never public Wi-Fi, and never forward port 8765
through a router. To revoke every paired phone, put a new `BASIRA_API_TOKEN` in `~/basira/.env`
and restart the service.

SOS stays in dry-run mode, recording alerts and sending nothing, until you turn it on:

1. Create a bot with @BotFather and get the chat ID of the person who should be alerted.
2. In `~/basira/.env` set `BASIRA_TELEGRAM_BOT_TOKEN`, `BASIRA_TELEGRAM_CHAT_ID` and `BASIRA_SOS_DRY_RUN=false`.
3. Tell that person you are testing, then trigger one alert and confirm it arrived.

Telegram confirms it accepted a message, not that anyone read it. Do not rely on SOS as the only
way of getting help.

## Existing data

A deploy backs up the app, the SOS database, faces and `.env` to `~/basira/backups/<time>/`.
SQLite is copied with its backup command and integrity-checked, so a running service does not
produce a torn copy.

To copy data from the PC to a Pi that has none:

```bash
bash scripts/deploy/deploy_pi.sh <user>@<pi-address> --migrate-data
```

It refuses if the Pi already has data. Face files are biometric data: copy them only with the
consent of the people enrolled.

## Rolling back

Both install routes roll back on their own when a new release does not come up healthy:
`scripts/deploy/health_gate.sh` requires `basira.service` to be active, not restarting, and
answering `/health` for 20 s (within 90 s; `BASIRA_HEALTH_STABLE`, `BASIRA_HEALTH_TIMEOUT`).

- `deploy_pi.sh`: if the service was running, the new release must pass the gate after the
  restart. Otherwise it is moved to `~/basira/app.failed`, `app.previous` is restored and
  restarted, and the deploy exits with status 3.
- Archive route: after `install_release.sh --install` and `setup_pi.sh --service`, start with
  `bash ~/basira/release-tool.sh --start`. An unhealthy release is stopped, the newest backup is
  rolled back and started, and the result is checked again. A first installation has nothing to
  roll back to, so it stays stopped.

The gate shows the process runs and answers. It does not prove the camera sees or the speaker is
audible: that is `verify_pi.sh` and the hardware checklist. Rollback restores files, not the venv:
if `setup_pi.sh --fresh-venv` ran for the failed release, move `~/basira/venv.previous-<date>` back.

By hand:

```bash
sudo systemctl stop basira
mv ~/basira/app ~/basira/app.bad && mv ~/basira/app.previous ~/basira/app
sudo systemctl start basira
```

Older releases: `tar -xzf ~/basira/backups/<time>/app.tar.gz -C ~/basira`.

## Distances

Basira speaks direction only until you calibrate your camera. To enable metres, measure three
distances with a tape:

```bash
sudo systemctl stop basira
cd ~/basira/app
BASIRA_PROFILE=pi BASIRA_RUNTIME_DIR=~/basira/data BASIRA_MODELS_DIR=~/basira/models PYTHONPATH=src \
  ~/basira/venv/bin/python -m basira.tools.calibrate --person-height 1.70 --distances 1.5 2.5 4.0
```

If the measurements disagree by more than 15% it refuses, and Basira stays on direction only.
Redo it if the lens, the crop or the capture aspect ratio changes.

## Troubleshooting

| Symptom | Check |
|---|---|
| `Picamera2 is not importable` | The venv must be created with `--system-site-packages`. Rerun `setup_pi.sh --fresh-venv` (the old venv is kept as `venv.previous-<time>`). |
| `operator torchvision::nms does not exist` | torch and torchvision do not match. Run `~/basira/venv/bin/python scripts/deploy/check_torch.py --expect-cpu`: it shows both versions and where each is loaded from. Fix with `setup_pi.sh --fresh-venv`; never install a separate "nms" package. |
| `setup_pi.sh` refuses: apt packages `python3-torch...` | A system PyTorch would mix with the venv's. Remove it yourself (`sudo apt remove ...`) if nothing else on the Pi needs it. |
| `numpy.dtype size changed` | NumPy in the venv differs from the system one. Rerun `setup_pi.sh`. |
| `No CSI camera at index 0` | `rpicam-hello --list-cameras`. Reseat the ribbon with the power off. |
| Camera busy | Another process has it, usually the service: `sudo systemctl stop basira`. |
| Red objects look blue | Run `scripts/deploy/camera_check.py` and report it: the adapter assumes Picamera2's `RGB888` is BGR in memory. This has not been confirmed on a real sensor. |
| No sound from the service, but it works over SSH | The service may not reach your PipeWire session. Try `SDL_AUDIODRIVER=alsa` in `~/basira/.env`, and list devices with `aplay -l`. |
| "No audio output" in the log | Basira retries every 5 seconds, so plugging the speaker in is enough. |
| Service restarts repeatedly | `journalctl -u basira -n 100`. The watchdog restarts it if the detector thread dies. |
| Slow or stuttering | `vcgencmd get_throttled` should say `0x0`. Check the supply and cooler. |
| `setup_pi.sh` stops with `incomplete-download` | Wi-Fi dropped during a large download. Run it again: finished downloads are cached and it continues. |
| `[Shutdown] Detector still busy in native code` | Harmless. The service was stopped during a model load or a slow inference, so it exited without interpreter cleanup to avoid an abort. |

## After validation

Update `docs/performance_report.md` with the results. `BASIRA_INFERENCE_THREADS=3` and 416 px in
`config/profiles/pi.env` are starting points, not measurements. Change them if the Pi numbers say so.
