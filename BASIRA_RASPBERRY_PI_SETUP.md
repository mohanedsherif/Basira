# Basira — Raspberry Pi 5 Setup and Deployment Plan

> **Status: nothing has been transferred to, installed on, or changed on the Raspberry Pi.** This is the plan and the exact commands. Each phase ends with a gate; Phase 2 onwards starts only after you have seen the Phase 1 inspection.

Source: branch `pi-migration-baseline`. Baseline commit `aa23ef6`; the preparation changes are described in `BASIRA_CODEBASE_AUDIT.md` §7.

## 1. The two configurations

The code is the same in both. Every feature, including currency, emotion, depth and scene description, stays in the release. The profile decides what is switched on, and the edition decides which packages and models are installed.

| | `basira-core` | `basira-full` |
|---|---|---|
| Profile file | `config/profiles/basira-core.env` | `config/profiles/basira-full.env` |
| Install | `setup_pi.sh --edition core` | `setup_pi.sh --edition full` |
| CSI camera → YOLO11n NCNN 416 (fallback 320) → obstacle alerts | on | on |
| Offline voice, Arabic and English (Piper; espeak-ng fallback) | on | on |
| Local API for the mobile app (token required) | on | on |
| SOS | **dry run**: records alerts, sends nothing | **dry run** |
| OCR (EasyOCR, on request) | not installed, off | **on** |
| Face recognition (YuNet + SFace) | not installed, off | **on** (needs enrolled faces, with consent) |
| Depth (MiDaS LiteRT) | not installed, off | installed, **off** until validated on head-mounted footage |
| Scene description (Ollama + Qwen2.5-VL) | off | off: Ollama is **not** installed; the button gives the YOLO summary |
| Colour, currency, emotion | off | off (unreliable or no model) |
| Cloud voices (edge-tts, gTTS) | not installed | installed, off |
| Python packages (exact pins) | 47 | 70 + EasyOCR |
| Model files shipped | 10 files, **141 MB** | 18 files, **536 MB** |

Turning a feature on means setting its variable in `~/basira/.env`. That only works in the edition that installs the feature's packages.

## 2. Connecting to the Raspberry Pi over SSH (Windows 11)

Windows 11 has the OpenSSH client built in. Use **PowerShell** on the PC.

### 2.1 Create a key for Basira (on the PC, once)

```powershell
ssh-keygen -t ed25519 -C "basira-deploy" -f "$env:USERPROFILE\.ssh\basira_ed25519"
Get-Content "$env:USERPROFILE\.ssh\basira_ed25519.pub"     # the public key, one line
```

A passphrase is recommended. Never copy the private key (the file without `.pub`) anywhere.

### 2.2 Get the key onto the Pi

**A. Re-flashing the SD card (cleanest).** In Raspberry Pi Imager choose *Raspberry Pi 5* → *Raspberry Pi OS (64-bit)* → *Edit settings*:
- **General:** hostname `basira`, a username and password, your Wi-Fi network and its country.
- **Services:** *Enable SSH*, *Allow public-key authentication only*, and paste the public key from 2.1.

Re-flashing erases the card. Back up anything from the previous installation first.

**B. Keeping the current installation.** On the Pi (keyboard and screen, or a password SSH login), enable SSH:

```bash
sudo systemctl enable --now ssh
```

Then on the PC, copy the key. Windows has no `ssh-copy-id`; this does the same:

```powershell
Get-Content "$env:USERPROFILE\.ssh\basira_ed25519.pub" | ssh <user>@basira.local "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
```

### 2.3 Give the Pi a short name (on the PC)

Add this to `C:\Users\<you>\.ssh\config` (create the file if it does not exist). Replace `<user>`, and `HostName` too if `.local` names do not resolve on your network:

```
Host basira
    HostName basira.local
    User <user>
    IdentityFile ~/.ssh/basira_ed25519
    IdentitiesOnly yes
    ServerAliveInterval 30
```

### 2.4 Test it

```powershell
ssh -o BatchMode=yes basira "echo connected; uname -m"
```

You should see `connected` and `aarch64`. `BatchMode=yes` proves the key works without a password prompt; the deploy script requires that.

**If `basira.local` does not resolve:**
- `ping basira.local`, or find the Pi in your router's device list. Pi 5 MAC addresses start with `2c:cf:67` or `d8:3a:dd`.
- `arp -a` in PowerShell lists the devices this PC has seen.
- Put the IP address in `HostName`, and ideally give the Pi a DHCP reservation in the router so the address does not change.
- The PC and the Pi must be on the same network. Guest Wi-Fi and phone hotspots often block devices from seeing each other.

### 2.5 What to send me

The host alias (`basira`) works once 2.4 succeeds. With SSH access I will start with Phase 1 only.

## 3. Deployment plan

Run all PC commands from the repository root in **Git Bash**. `deploy_pi.sh` uses `bash`, `ssh` and `tar`, and falls back from `rsync` automatically.

### Phase 1 — Read-only inspection (changes nothing)

```bash
ssh basira 'bash -s' < scripts/deploy/pi_readonly_inspect.sh > pi_inspection.txt
```

This records the model, OS, Python, glibc, RAM, disk, temperature and throttling, the camera list (`rpicam-hello --list-cameras`), audio devices, network, any Hailo / AI HAT+, the relevant apt packages (including any `python3-torch*`), and any existing `~/basira`. If an old venv exists, it also records whether that venv reproduces the `torchvision::nms` error. The script contains no `sudo`, install, copy, move or delete (enforced by a test).

**Gate 1:** you and I review `pi_inspection.txt`. In particular:
- Bookworm or Trixie: both have locks; anything else stops here.
- Whether the camera is detected.
- Whether there is an audio output device. The Pi 5 has no headphone jack.
- Whether `python3-torch*` is installed. `setup_pi.sh` refuses to continue if so, and removing it is your decision.
- What the old installation contains.

### Phase 2 — Dry run (changes nothing on the Pi)

```bash
bash scripts/deploy/deploy_pi.sh basira --dry-run
```

This checks SSH, architecture, disk and RAM, and builds the core release locally.

### Phase 3 — Transfer `basira-core`

```bash
bash scripts/deploy/deploy_pi.sh basira                 # edition core is the default
```

- **Backs up first:** an existing `~/basira/app`, the SOS database (via the sqlite backup API, integrity-checked), the faces and `.env` go to `~/basira/backups/<time>/`.
- **Transfers only the allow-listed release** (103 app files, 10 model files; `BASIRA_RELEASE_MANIFEST.md`) and verifies every SHA-256 on the Pi before switching over.
- **Keeps the previous release** as `~/basira/app.previous`.
- **Never** sends `.env`, the Windows venv, `node_modules`, datasets, caches or unused models.

### Phase 4 — Install `basira-core` on the Pi

```bash
ssh -t basira 'cd ~/basira/app && bash scripts/deploy/setup_pi.sh --edition core --fresh-venv'
```

`--fresh-venv` matters on the first run over an older installation: the old venv is renamed to `venv.previous-<time>`, not deleted. What the script does:
1. Refuses apt `python3-torch*`, an unknown OS, or a missing lock.
2. Installs apt packages, including `python3-picamera2` (apt only) and `espeak-ng`.
3. Installs exactly the 47 pinned wheels, with `--no-deps --only-binary=:all:`; torch and torchvision come from the PyTorch CPU index.
4. Runs `pip check`, the duplicate-OpenCV guard, and `check_torch.py --expect-cpu`, which calls the real `torchvision.ops.nms`. **Setup stops if any of these fail.**
5. Creates `~/basira/.env` (mode 600) with a fresh API token, and pre-renders the voice phrases.

### Phase 5 — Verify on the hardware

```bash
ssh -t basira 'cd ~/basira/app && bash scripts/deploy/verify_pi.sh'
```

Covers checksums, the torch/torchvision pair with real NMS, imports, Picamera2, camera detection and capture with colour-order detection, model inference on a real frame, offline speech in English and Arabic, **a sentence played on the speaker**, the SOS database and SOS mode, thermal state and the accelerator.

**Gate 2:** every FAIL is fixed before going on.

### Phase 6 — First real run, in the foreground

```bash
ssh -t basira 'cd ~/basira/app && BASIRA_PROFILE=basira-core BASIRA_RUNTIME_DIR=~/basira/data \
  BASIRA_MODELS_DIR=~/basira/models BASIRA_ENV_FILE=~/basira/.env PYTHONPATH=src ~/basira/venv/bin/python -m basira'
```

Walk a person or a chair into view: expect a spoken warning. Then test the API from the PC:

```bash
curl http://basira.local:8765/health
```

Then try the mobile app and the SOS button in dry run. Ctrl+C stops it.

### Phase 7 — Install the service

```bash
ssh -t basira 'cd ~/basira/app && bash scripts/deploy/setup_pi.sh --edition core --service && sudo systemctl start basira'
ssh basira 'journalctl -u basira -f'          # logs
```

### Phase 8 — Measure

```bash
ssh -t basira 'sudo systemctl stop basira; cd ~/basira/app && bash scripts/deploy/run_pi_validation.sh'
```

Records speed per input size and thread count, accuracy against the Windows run (needs `deploy_pi.sh --with-eval-data`), and a CSI camera soak test for temperature, memory and stability. Results go to `BASIRA_PI_PERFORMANCE.md`.

**Gate 3:** core is measured. Only then:

### Phase 9 — `basira-full`

```bash
bash scripts/deploy/deploy_pi.sh basira --edition full
ssh -t basira 'cd ~/basira/app && bash scripts/deploy/setup_pi.sh --edition full --service && bash scripts/deploy/verify_pi.sh'
```

Then measure OCR time and memory on real signs, faces on enrolled people, and depth on head-mounted footage. Depth stays off until it passes.

### Phase 10 — Scene description feasibility (only after Gate 3, only with your approval)

Ollama and Qwen2.5-VL are not installed by any script. The evaluation will measure free RAM with Basira running, the model's size and load time, and the time per description. Then you decide.

## 4. Starting and stopping

| | Command (on the Pi) |
|---|---|
| Start / stop / restart | `sudo systemctl start basira` / `stop` / `restart` |
| Logs | `journalctl -u basira -f` |
| Status | `systemctl status basira` |
| API token for the app | `grep API_TOKEN ~/basira/.env` |
| Switch edition | redeploy with `--edition`, rerun `setup_pi.sh --edition <e> --service`, `sudo systemctl restart basira` |

## 5. Rollback

| What | How |
|---|---|
| Code | `sudo systemctl stop basira; mv ~/basira/app ~/basira/app.bad; mv ~/basira/app.previous ~/basira/app; sudo systemctl start basira` |
| Older release, data, `.env` | Restore from `~/basira/backups/<time>/` (`app.tar.gz`, `basira.sqlite3`, `faces.tar.gz`, `env.backup`) |
| Python environment | `mv ~/basira/venv ~/basira/venv.bad; mv ~/basira/venv.previous-<time> ~/basira/venv` |
| Source code on the PC | `git switch pi-migration-baseline` and `git checkout aa23ef6` for the audited baseline |

## 6. Uninstall

```bash
sudo systemctl disable --now basira && sudo rm /etc/systemd/system/basira.service && sudo systemctl daemon-reload
tar -C ~ -czf ~/basira-backup-$(date +%F).tar.gz basira/data basira/.env    # keep SOS history and faces
rm -rf ~/basira                                                            # only after checking the backup
```

The apt packages that `setup_pi.sh` added (python3-picamera2, python3-libcamera, python3-gpiozero, python3-lgpio, espeak-ng, libsdl2-mixer, alsa-utils, sqlite3, rsync) are common Raspberry Pi OS packages and are left installed. `setup_pi.sh` also added your user to the `video`, `audio`, `gpio` and `render` groups and enabled lingering for the service.
