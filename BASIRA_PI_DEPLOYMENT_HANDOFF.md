# Basira Core — Pre-deployment Handoff (Raspberry Pi 5)

Date: 7 November 2026 · Branch `pi-migration-baseline` · Release built from commit **`01b4d70`** (baseline `aa23ef6` preserved).

> **Nothing has been transferred to or installed on the Raspberry Pi.** Every Pi-side result below is either a command for you to run or **NOT TESTED**. Deployment is not complete until the hardware acceptance tests in §9 pass.

## 1. Recommendation (updated after `pi_inspection.txt`)

**Conditional GO for Basira Core, keeping Debian PyTorch installed.** Install once `pi_preinstall.txt` (§1b) shows the three gates below. Voice acceptance tests (A5–A7) additionally need a real speaker (§1c).

| Gate | Result |
|---|---|
| G1 OS | **PASS**: Debian 13.7 Trixie, Raspberry Pi reference image 2026-10-06, kernel 6.18.50 (`rpi-2712`), glibc 2.41, Python 3.13.5, aarch64, 64-bit userland |
| G2 Disk / RAM | **PASS**: 43 GB free on `/`; 7.9 GiB RAM, 7.4 GiB available; 46 °C, `throttled=0x0`, 5.15 V |
| G3 Conflicts | **RESOLVED by design** (§1a): Debian `python3-torch 2.6.0` / `python3-torchvision 0.21.0` stay; the venv's pinned pair shadows them and is verified. No `~/basira`; `~/yolo/venv` and `~/yolo/venv-fixed` are left untouched |
| G4 Network | DNS **PASS**, NTP **PASS**. Real HTTPS **NOT TESTED**: §1b section 4 must show HTTP 200/206 for every index |
| G5 apt changes | **NOT TESTED**: §1b section 2b must show only new packages (expected `espeak-ng`, `sqlite3` and their libraries), **0 upgraded, 0 removed** |
| G6 YOLO venvs | **NOT TESTED**: §1b section 3 records what they import, as a before-picture. Basira does not change them either way |
| Audio | **BLOCKED for voice tests**: only HDMI outputs exist and PipeWire uses "Dummy Output". Setup and camera/detection tests can run first (`verify_pi.sh --no-audio`) |

NO-GO if: any index fails over HTTPS; the apt simulation upgrades or removes anything; or `check_torch.py` on the Pi reports a FAIL after setup (then nothing is started; see §10).

### 1a. Debian PyTorch: keep it, shadow it in the venv

| Question | Answer |
|---|---|
| What is installed? | `python3-torch 2.6.0+dfsg-7` and `python3-torchvision 0.21.0-3` in `/usr/lib/python3/dist-packages`. They are a matched pair (2.6 ↔ 0.21) for the system Python |
| Who probably uses it? | Both `~/yolo/venv` and `~/yolo/venv-fixed` have `include-system-site-packages = true` and very likely import this pair; "venv-fixed" suggests it was the fix for the earlier `nms` error. §1b section 3 shows this for certain |
| Remove it? | **No.** It would very likely break your YOLO environments, and Basira does not need it gone. If you ever decide to remove it, read the simulation in §1b section 2a first. Removal needs your explicit approval and is not part of any Basira script |
| Can it coexist with Basira's venv? | **Yes, with verification.** In a venv, the venv's `site-packages` comes **before** `/usr/lib/python3/dist-packages` on `sys.path`. Basira's venv installs `torch 2.12.1+cpu` and `torchvision 0.27.1+cpu` itself, so both are imported from the venv. pip does not touch the system copies ("not uninstalling, outside environment"). Picamera2, libcamera, system NumPy and the GPIO libraries stay visible through `--system-site-packages`, unchanged |
| What could still go wrong? | Only a **half** pair in the venv: venv torch 2.12 with Debian torchvision 0.21 is exactly the `torchvision::nms` failure. It is prevented and detected: pip runs with `--no-deps`; `set -e` stops setup on any failed install; `check_torch.py --expect-cpu` fails unless **both** are loaded from the venv, are a matched `+cpu` pair, and a real `torchvision.ops.nms` returns `[0, 2]`; `verify_pi.sh` repeats that every time |
| What changed in the code (smallest change) | `setup_pi.sh --keep-system-torch`: an explicit opt-in that leaves Debian torch in place. Without the flag it still refuses, now naming both choices. `check_torch.py` accepts a different-version system copy **only** when exactly one copy is inside the venv; the import-location check and NMS call are unchanged. `install_release.sh` reports Debian torch as a warning, not a failure. apt now installs **only missing** packages, with `--no-upgrade`, so Picamera2/libcamera/OpenCV keep their working versions. Nothing uses `--break-system-packages`; no script removes packages or venvs |
| Other overlaps | Debian `python3-opencv 4.10` (`cv2`) vs venv `opencv-python 4.13`: the venv copy wins and the setup refuses a second pip OpenCV. Debian `pygame 2.6.1` = the locked version, so pip reuses it. NumPy is deliberately the system 2.2.4 (Picamera2 is built against it). `/etc/pip.conf` (piwheels) is ignored by setup |

### 1b. Run the pre-install checks (read only)

CMD:
```bat
cd /d "C:\Users\Mohanad sherif\dev\graduationProject"
ssh mohaned@192.168.100.193 "bash -s" < scripts\deploy\pi_preinstall_checks.sh > pi_preinstall.txt
```
It uses no sudo, runs apt only with `-s` (simulate), writes no files (not even Python bytecode in `~/yolo`), and discards everything it downloads. Sections: (1) who depends on Debian torch and when it was installed; (2a) **simulated** removal; (2b) **simulated** install of exactly what `setup_pi.sh` will add; (3) for each `~/yolo` venv, where torch/torchvision/ultralytics/cv2 load from and whether `nms` works; (4) real HTTPS: PyPI index, a 1 MB wheel range from files.pythonhosted.org, the PyTorch CPU index, a 5 MB range of the exact torch wheel, both apt archives, forced IPv4 and IPv6 (your Wi-Fi has no global IPv6 address while DNS answers IPv6 first, so this is worth seeing), and Python's own HTTPS as pip uses it; (5) audio cards, PipeWire sinks, USB and Bluetooth devices, HDMI connection state; (6) time zone. Send me `pi_preinstall.txt`.

### 1c. Audio

| Finding | Meaning |
|---|---|
| `aplay -l` shows only `vc4hdmi0/1` | The Pi 5 has **no 3.5 mm jack**. The only built-in outputs are HDMI, and they play only through a connected display that has speakers |
| PipeWire default sink "Dummy Output" | No usable output now: Basira would "speak" into nothing |
| No capture device | **Not a blocker**: Basira Core has no microphone feature (no audio-input code in `src/basira`) |

**Recommended for Core: a USB audio output**, either a USB speaker or a USB-to-3.5 mm adapter with earphones. It appears as a normal ALSA/PipeWire sink, needs no driver or pairing, and has low latency. For smart glasses later, a small USB-C DAC with a bone-conduction or open-ear headset keeps the ears free. A Bluetooth headset works with PipeWire but adds ~150–300 ms latency and reconnection states; leave it until after Core is accepted. An HDMI monitor with speakers is fine for a bench test only.

Validation procedure (after plugging in the USB audio device; on the Pi):
```bash
cat /proc/asound/cards                      # a new USB card appears
wpctl status                                # under Sinks: the USB device; note its ID (e.g. 63)
wpctl set-default 63                        # only if it is not already marked with '*' (your choice; user setting, reversible)
wpctl set-volume @DEFAULT_AUDIO_SINK@ 0.8
pw-play /usr/share/sounds/alsa/Front_Center.wav     # you hear "Front center"
```
PASS: the voice is clear at arm's length (open-ear) or comfortable in earphones, with no crackle. After Basira is installed: `~/basira/venv/bin/python -m basira.speech.voice --say "Basira audio test"` (A5) and the Arabic test (A6). The service reaches the same PipeWire session through `XDG_RUNTIME_DIR=/run/user/1000`; `setup_pi.sh --service` enables lingering so this also works after reboot without a login (A13 checks it).

### 1d. Time zone

The Pi reports `Asia/Dushanbe` (UTC+5); Cairo is UTC+2. NTP is synchronized, so the clock itself is correct and HTTPS is unaffected. Only local timestamps (logs, SOS records) are 3 hours off. **Proposed, not applied:** `sudo timedatectl set-timezone Africa/Cairo`. It is reversible, and it is a system setting, so run it only if you approve. Do it before installing so the logs start consistent.

## 2. Requirement status

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 2.1 | Review uncommitted preparation changes | PASS | 13 modified + 12 new files reviewed |
| 2.2 | Secret scan of staged files | PASS | 25 files, token/key/password patterns: no hits. The release build repeats a scan of every shipped file |
| 2.3 | Commit to `pi-migration-baseline`, keep `aa23ef6` | PASS | `0895b15` (preparation), `c25ccfb` (archive route, inspection), `01b4d70` (Debian torch coexistence, missing-only apt), plus docs commits. No force-push, nothing deleted |
| 2.4 | Clean working tree | PASS | `git status` clean after the docs commit |
| 2.5 | Test results recorded | PASS | **475 passed, 2 skipped, 0 failed** (Windows, at `01b4d70`); `BASIRA_TEST_RESULTS.md` |
| 2.6 | Incomplete ARM64 reruns documented | PASS | `BASIRA_TEST_RESULTS.md` §3, E-10 |
| 2.7 | Release rebuilt from the committed code | PASS | `basira-core-01b4d70.tar.gz`, built from `01b4d70` (not `+dirty`; the build refuses uncommitted code) |
| 2.8 | Mandatory YOLO and Piper checksums | PASS | §4; all 10 core model files match `BASIRA_RELEASE_MANIFEST.md`, and each model loaded and ran on Windows |
| 2.9 | No PC-only dependencies in the release | PASS | §6; no `.venv`, CUDA, datasets, `node_modules`, `.pt` or ONNX benchmark exports |
| 2.10 | Manifest records commit and package versions | PASS | `RELEASE_MANIFEST.json` in the archive: full commit, branch, 47 exact pins per OS, SHA-256 of every file |
| 3 | Read-only Pi inspection | PASS (run by you, 2026-11-07) | `pi_inspection.txt` (kept local; contains network names) |
| 4 | Exact target environment validated | PASS for OS/Python/arch/disk/RAM/camera listing; Debian torch conflict resolved (§1a); HTTPS and apt simulation **NOT TESTED** until `pi_preinstall.txt` | §1, §5 |
| 5 | Basira Core is minimal | PASS (on paper) | §6 |
| 6 | No overload: no Qwen/Ollama/CUDA/datasets in Core | PASS | Core profile and locks; test T-L-20..26 |
| 7 | Safe deployment tooling | PASS (sandbox-tested on Windows) / **NOT TESTED** on the Pi | §7, §10 |
| 8 | Hardware acceptance criteria defined | PASS (defined) / **NOT TESTED** (run) | §9 |
| 9 | Windows-to-Pi commands | PASS (prepared) | §7 |
| — | Raspberry Pi deployment | **NOT TESTED** | Nothing transferred |

## 3. Access from this agent

Port 22 on `192.168.100.193` is reachable from this PC (my commands run on it, over the same Wi-Fi as `192.168.100.201`). The Pi accepts `publickey,password` and has no key for this PC, so I cannot log in without your password, which I will not ask for. **Every Pi command below is for you to run in your own terminal.** If you later want me to run them directly, `ssh-copy-id`-style key setup is optional and up to you.

## 4. Model checksums (release `basira-core-01b4d70.tar.gz`; model files byte-identical to the functionally tested `c25ccfb` build)

Verified three ways: the build checks structure (NCNN magic, JSON, no LFS pointers); the SHA-256 values below match `BASIRA_RELEASE_MANIFEST.md`; and each file was loaded **from the built release** and run on Windows.

| File | SHA-256 | Functional check (Windows CPU) |
|---|---|---|
| `exported/yolo11n/yolo11n_416_ncnn_model/metadata.yaml` | `16971807e48cc9ab665e19ae97f7e426772b0dc7437294fb4033b320d8e43005` | part of the model above |
| `exported/yolo11n/yolo11n_416_ncnn_model/model.ncnn.param` | `1bbfb090664754d6656c0b929777e45102aa03f920a088da3811b3ed86ed5534` | part of the model above |
| `exported/yolo11n/yolo11n_416_ncnn_model/model.ncnn.bin` | `619e1f7263b1dec5e0647e6fabe25757fcd85a8f68ee721f55eb9e961af54d08` | Loads; bus + 3 persons on `bus.jpg`, 19 ms |
| `exported/yolo11n/yolo11n_320_ncnn_model/metadata.yaml` | `343dfbdf13f555222500dc7cac41546599e63f0159ee5b4e3596d5d561f97546` | part of the model above |
| `exported/yolo11n/yolo11n_320_ncnn_model/model.ncnn.param` | `c11546d47158550bedbabe2126a3904f07a07c156c0e5cd04b5ddc04887f9fd5` | part of the model above |
| `exported/yolo11n/yolo11n_320_ncnn_model/model.ncnn.bin` | `7cc9cf4a4a431642c912e2b583c0d25de262299ab04b140004e1a6caa4901d1c` | Loads; bus + 3 persons, 14 ms |
| `piper/en_US-lessac-medium.onnx` | `5efe09e69902187827af646e1a6e9d269dee769f9877d17b16b1b46eeaaf019f` | Synthesized 1.7 s of English speech |
| `piper/en_US-lessac-medium.onnx.json` | `efe19c417bed055f2d69908248c6ba650fa135bc868b0e6abb3da181dab690a0` | part of the model above |
| `piper/ar_JO-kareem-medium.onnx` | `9e95cab07b679da603bba17c4dec7ab3111320571964ee95c0379603c086491e` | Synthesized 2.4 s of Arabic speech |
| `piper/ar_JO-kareem-medium.onnx.json` | `ea6d9b9d9076dbdb6bf5c98c6a141ef154959d2359709b37855727964e7d6c4d` | part of the model above |

## 5. ARM64 dependency compatibility (target: Raspberry Pi OS Trixie, Python 3.13, aarch64)

| Component | Version in core lock | How it gets there | aarch64 cp313 wheel | Status |
|---|---|---|---|---|
| Python | 3.13.5 (system) | Raspberry Pi OS | — | PASS on paper; confirm via G1 |
| NumPy | system `python3-numpy` (2.2.4 on Trixie) | apt; venv pinned to the same version | — | PASS (emulated E-05/E-06) |
| Picamera2 / libcamera | `python3-picamera2`, `python3-libcamera` | apt only; must match the kernel and libcamera | — | NOT TESTED on the Pi; apt install PASS emulated |
| OpenCV | `opencv-python==4.13.0.92` | pip wheel | yes (45.5 MB) | PASS emulated; the setup refuses a second OpenCV |
| PyTorch | `torch==2.12.1+cpu` | PyTorch CPU index | yes (143 MB) | PASS emulated, CPU only |
| Torchvision | `torchvision==0.27.1+cpu` | same index, matched pair | yes (2.1 MB) | PASS emulated: **`torchvision.ops.nms` ran on aarch64** |
| Ultralytics | `ultralytics==8.4.84` | pip, `--no-deps` | pure Python | PASS emulated |
| NCNN | `ncnn==1.0.20260526` | pip | yes (4.1 MB) | install PASS emulated; model load NOT TESTED on ARM |
| Piper TTS | `piper-tts==1.8.0` + `onnxruntime==1.30.0` | pip | yes (32.6 + 20.4 MB) | install PASS emulated; synthesis NOT TESTED on ARM |
| Pygame | `pygame==2.6.1` + `libsdl2-mixer-2.0-0` | pip + apt | yes (13.0 MB) | install PASS emulated; audio NOT TESTED |
| The other 37 pins | see the lock | pip | all present | `pi_locks.py check` PASS; `pip check` PASS emulated |

**The `torchvision::nms` failure** came from a torch and torchvision that did not belong together, typically a pip torch next to an apt or older torchvision. It is now prevented four ways: (1) the lock pins one matched `+cpu` pair; (2) `--no-deps --only-binary` means pip cannot pull a different torch; (3) setup refuses to run while any `python3-torch*` apt package is installed; (4) `check_torch.py --expect-cpu` imports both, checks where each is loaded from, and **runs a real NMS** before setup reports success. `verify_pi.sh` repeats (4) every time. EasyOCR, where the error first appeared, is not installed in Core.

**Two Raspberry Pi OS specifics handled in this release:** Raspberry Pi OS's `/etc/pip.conf` adds piwheels as an extra index, so `setup_pi.sh` now ignores pip config files and uses only PyPI and the PyTorch CPU index. Picamera2 is built against the system NumPy, so the venv is pinned to that NumPy, which avoids `numpy.dtype size changed`.

**Existing packages on your Pi:** unknown until the inspection runs. The Basira venv is new and separate (`~/basira/venv`); it does not modify system Python packages. It does see them (`--system-site-packages`, needed for Picamera2), and its own pins take precedence. The inspection's "Possible conflicts" section lists anything that needs a decision.

## 6. Basira Core components

Storage figures are measured: model files from the release, wheels from the exact aarch64 files on PyPI or the PyTorch index. Installed venv size is an estimate (wheels expand about 3×).

| Component | Why Core needs it | Storage | Resident in RAM? | Trigger | Depends on | Runs on | Verified by |
|---|---|---|---|---|---|---|---|
| IMX708 camera (Picamera2/libcamera) | Only input | apt, ~30 MB | Yes, frame buffers | Service start; continuous | `python3-picamera2`, system NumPy | ISP + CPU | `rpicam-hello --list-cameras`; `camera_check.py` (A1) |
| YOLO11n NCNN 416 px | Object/obstacle detection | 10.6 MB | Yes, about 30–60 MB | Every frame | `ncnn`, `ultralytics`, `torch` (Ultralytics imports it even for NCNN) | CPU, 3 threads | A2, A3 |
| YOLO11n NCNN 320 px | Fallback if 416 fails to load or is too slow | 10.5 MB | Only when used | Load failure | same | CPU | verify_pi "Detection model present" |
| Obstacle/alert logic | Turns detections into prioritized, rate-limited warnings | in app (<1 MB) | Yes | Per detection | — | CPU | A4 |
| Piper voices EN + AR | Offline speech, no network | 63.2 MB + 63.2 MB | Loaded on first use per language; fixed phrases pre-rendered to cache | Alerts, `--say` | `piper-tts`, `onnxruntime` | CPU | A5, A6 |
| Audio output | Speaker | `pygame` 13 MB + SDL mixer | Yes, small | Each phrase | `libsdl2-mixer`, ALSA/PipeWire | CPU | A5, A6 |
| Local API | Phone app status/controls/SOS | in app | Yes, a thread | HTTP on 8765 | stdlib | CPU | A8 |
| SOS (dry run) | Records SOS, says "not configured", sends nothing | SQLite in `~/basira/data` | Yes, small | Button, API, voice | `sqlite3` | CPU | A9 |
| PyTorch + torchvision (CPU) | Required by Ultralytics; NMS | 145 MB wheels, ~550 MB installed | Yes, about 150–250 MB once imported | Service start | — | CPU | `check_torch.py` |
| Matplotlib, Polars, etc. | Hard dependencies of Ultralytics 8.4 (`pip check` fails without them) | ~65 MB wheels | Mostly not imported at runtime | — | — | — | `pip check` |
| pytest (+ pluggy, iniconfig, pygments) | Runs the test suite on the device (`run_pi_validation.sh`) | ~2 MB | No | Manual only | — | — | — |

**Not in Core** (kept in the repository and in Basira Full): EasyOCR (298 MB models + runtime), face recognition (39 MB), MiDaS depth (66 MB, plus LiteRT), Qwen2.5-VL/Ollama (not installed in any Pi edition), cloud TTS, currency/emotion/colour detection (switched off as unreliable). No CUDA or NVIDIA GPU packages: `nvidia-ml-py` is a 0.1 MB pure-Python library that Ultralytics imports on every platform; it contains no CUDA.

### Estimated storage (Core, Trixie)

| Item | Size |
|---|---|
| Release archive (copied to the Pi) | 129 MB |
| Extracted staging copy (`~/basira-staging`) | 141 MB |
| Installed app + models (`~/basira/app`, `~/basira/models`) | 141 MB |
| Python wheels downloaded (pip cache) | 348 MB (47 wheels, measured) |
| venv installed | ~1.1–1.3 GB (estimate) |
| apt packages (Picamera2 stack, SDL mixer, espeak-ng, dev headers) | ~150–300 MB (estimate) |
| Voice cache, logs, SOS DB | < 50 MB |
| **Total, first install** | **about 2.5 GB**; preflight requires about 3.5 GB free. After success you can delete the archive and staging copy yourself (~280 MB) |

Expected RAM for Core while running: about 600–900 MB of the 8 GB (estimate, to be measured in A10). `basira.service` caps it at `MemoryMax=6G`.

## 7. Exact commands (Windows → Pi)

Use **CMD** for steps that redirect files with `<` or `>`: Windows PowerShell 5.1 rejects `<` and writes `>` output as UTF-16. Every path with your username is quoted. SCP destinations are the bare form `mohaned@192.168.100.193:` (your Pi home folder), so there is no remote quoting to get wrong. Each `ssh`/`scp` asks for your Pi password.

### Step 1 — Read-only inspection (changes nothing; copies nothing to the Pi) — DONE 2026-11-07, then §1b

CMD:
```bat
cd /d "C:\Users\Mohanad sherif\dev\graduationProject"
ssh mohaned@192.168.100.193 "bash -s" < scripts\deploy\pi_readonly_inspect.sh > pi_inspection.txt
type pi_inspection.txt | more
```
PowerShell (same thing, run through CMD):
```powershell
Set-Location "C:\Users\Mohanad sherif\dev\graduationProject"
cmd /c 'ssh mohaned@192.168.100.193 "bash -s" < scripts\deploy\pi_readonly_inspect.sh > pi_inspection.txt'
```
**Send me `pi_inspection.txt`** (or paste it). It contains no passwords, tokens, keys, `.env` contents or command lines. Pip index URLs are masked. Hostname, IP addresses and Wi-Fi name do appear in it; remove them if you prefer. **Stop here until the four gates in §1 are confirmed.**

### Step 2 — Transfer and verify the archive (after GO)

CMD, from the project folder:
```bat
cd /d "C:\Users\Mohanad sherif\dev\graduationProject\dist"
certutil -hashfile basira-core-01b4d70.tar.gz SHA256
type basira-core-01b4d70.tar.gz.sha256
ssh mohaned@192.168.100.193 "df -h ~ && mkdir -p ~/basira-staging"
scp basira-core-01b4d70.tar.gz basira-core-01b4d70.tar.gz.sha256 mohaned@192.168.100.193:basira-staging/
```
The two hashes printed must be identical (certutil prints it without spaces, upper or lower case): `957fced907cc1c28e0568ca28ea0cd19755d2abdc20a402c535696183d7dc688`.

### Step 3 — On the Pi: verify, extract, preflight (changes nothing in `~/basira`)

```bat
ssh mohaned@192.168.100.193
```
Then, in the Pi shell:
```bash
cd ~/basira-staging
sha256sum -c basira-core-01b4d70.tar.gz.sha256            # must print: OK
tar -xzf basira-core-01b4d70.tar.gz
bash basira-core-01b4d70/app/scripts/deploy/install_release.sh --check
```
`--check` verifies all 116 file checksums, the OS/Python pair, the lock file, apt-torch conflicts, free disk space and the service state, and lists any existing `~/basira` content it would replace. It prints `Preflight passed. Nothing was changed.` or `FAIL` lines.

### Step 4 — Install the files (backs up before it replaces anything)

```bash
bash ~/basira-staging/basira-core-01b4d70/app/scripts/deploy/install_release.sh --install
```
### Step 5 — Dependencies (the only step that uses sudo/apt and the network)

```bash
cd ~/basira/app
bash scripts/deploy/setup_pi.sh --edition core --keep-system-torch
# Expected: 'Keeping python3-torch python3-torchvision ...', 'Installing: espeak-ng sqlite3' (no upgrades),
# then 47 pinned wheels, 'pip check: no problems', and check_torch.py ending with:
#   torch 2.12.1+cpu  /home/mohaned/basira/venv/...   torchvision 0.27.1+cpu  /home/mohaned/basira/venv/...
#   WARNING: ... (the venv copy shadows the system copy)   nms OK, kept boxes [0, 2]   RESULT: PASS
```
This takes 15–40 minutes, depending on Wi-Fi. If the network drops, rerun the same command; finished downloads are kept in pip's cache.

### Step 6 — Verify, then the acceptance tests in §9

```bash
bash scripts/deploy/verify_pi.sh              # add --no-audio until the USB speaker is connected (§1c)
```
Only after `verify_pi.sh` passes and A1–A9 pass:
```bash
bash scripts/deploy/setup_pi.sh --edition core --keep-system-torch --service
sudo systemctl start basira
journalctl -u basira -f
```

### Bring results back to Windows (CMD)
```bat
cd /d "C:\Users\Mohanad sherif\dev\graduationProject"
mkdir pi_results
scp -r mohaned@192.168.100.193:basira/data/verify_* pi_results\
```

## 8. Known risks

| Risk | Likelihood | Effect | Mitigation |
|---|---|---|---|
| OS is not Trixie, or Python is not 3.13 | Low (3.13.5 points to Trixie) | Wrong lock | G1; preflight refuses; a Bookworm lock also exists |
| Pi's libcamera/Picamera2 differs from the emulated run | Medium | Camera import error | apt picks the version matching the kernel; A1 checks |
| Slow or dropping Wi-Fi during `setup_pi.sh` | Medium (seen in emulation) | Setup stops partway | Retries/resume; rerun continues; nothing is half-activated |
| Detection accuracy on real scenes unknown | **High** | Missed or false obstacles | A3 is mandatory; Basira must not be presented as a reliable mobility aid until it passes |
| Thermal throttling under continuous inference | Medium without a cooler | Lower FPS, latency | A11; Active Cooler recommended |
| Arabic voice quality/intelligibility | Medium | Unclear alerts | A6 with a native listener |
| `torchvision::nms` returns | Low | Detector cannot start | Four guards (§5); `check_torch.py` names the cause |
| Existing files in `~/basira` from earlier experiments | None (inspection) | — | Preflight lists them; install moves, never deletes |
| Debian torch picked up by the venv | Low | `nms` error | Venv pair shadows it; `check_torch.py` refuses unless both load from the venv and NMS runs |
| apt upgrades a working package | Removed | Camera breakage | Only missing packages, `--no-upgrade`; simulated in §1b first |
| No speaker | Certain today | Silent alerts | USB audio (§1c) before A5–A7 |
| API exposed on Wi-Fi | Low | Unauthorized control | Default host `127.0.0.1`; token required; set `BASIRA_API_HOST=0.0.0.0` only for the phone test |
| Real SOS send | — | Messages to real people | Dry run only in Core; real send needs your explicit decision and a consenting recipient |

## 9. Hardware acceptance tests (Basira Core)

Results must come **from the Pi**. Windows timings (§4) and emulated ARM64 runs (QEMU) are **not** evidence of Pi performance. Record each result as PASS / FAIL / BLOCKED / NOT TESTED with the measured value.

| ID | Test | How | PASS when | FAIL when |
|---|---|---|---|---|
| A1 | CSI video capture | `verify_pi.sh` "Capture frames…" + `camera_check.py --seconds 10` | IMX708 listed; ≥ 10 fps at the configured size for 10 s; saved frame has correct colours (red object looks red) | No camera, < 10 fps, swapped colours, any capture error |
| A2 | YOLO11n NCNN loads and detects | `verify_pi.sh` "Model inference on a real frame" | 416 model loads (not the fallback); a person in front of the camera is detected | Fallback used, or no detection of an obvious person |
| A3 | Detection accuracy (real) | 20 staged scenes (person, chair, door/obstacle, car outdoors), 10 frames each, ~1.5–3 m | ≥ 90 % of frames detect the main object; ≤ 1 false object per 10 frames; record misses | Below either threshold. **Blocks any claim of reliable assistance** |
| A4 | Obstacle warning | Walk toward a chair/person in the centre of view | Spoken warning naming the object and direction within 1.5 s of it entering view; repeats are rate-limited; **no metres are spoken** | No warning, > 1.5 s, spam, or any distance in metres |
| A5 | English offline voice | `python -m basira.speech.voice --say "Basira audio test"` with Wi-Fi off | Audible, intelligible, starts < 1 s (cached) / < 3 s (new phrase) | Silent, garbled, or needs network |
| A6 | Arabic offline voice | Language `ar`, same with Wi-Fi off; native listener rates it | Audible, intelligible to the listener | Unintelligible or English fallback |
| A7 | Camera → voice end to end | Run `python -m basira` with the core profile, present objects | Correct spoken label for 8/10 presentations, median delay ≤ 1.5 s | Below |
| A8 | API | `curl http://127.0.0.1:8765/health`; `/status` with the token; then from the phone with `BASIRA_API_HOST=0.0.0.0` | `/health` 200; `/status` 200 with token and 401 without | Any other code, or `/status` without token succeeds |
| A9 | SOS dry run | Trigger via API `POST /sos` | Alert recorded in the DB; spoken "Emergency alerts are in test mode, nothing was sent"; **no request to Telegram** | Anything sent, or no record |
| A10 | Memory | `free -m` and service RSS after 30 min | Basira RSS < 1.5 GB, flat (growth < 50 MB over 30 min); system available > 4 GB | Above, or growing |
| A11 | Temperature | `vcgencmd measure_temp` / `get_throttled` during a 30 min run | ≤ 80 °C, `throttled=0x0` | > 80 °C or any throttling bit set |
| A12 | Model latency | `run_pi_validation.sh` speed section, 416 px, 3 threads | Median ≤ 250 ms per frame (≥ 4 fps) — target, to be confirmed | > 250 ms median: switch to the 320 model and retest |
| A13 | Service start/stop | `systemctl start/stop/restart basira`; `kill -9` the process; reboot | Starts ≤ 30 s and says "Smart glasses are ready"; restarts within 10 s of a kill; starts after reboot; stops cleanly ≤ 10 s | Any of these fails |
| A14 | Camera failure recovery | Unplug the CSI ribbon **with the Pi powered off** is the only safe way: boot without the camera, then reboot with it | Without the camera, "Warning, camera lost, obstacle warnings have stopped" (or a startup camera error) and no crash loop; with it, normal operation | Crash loop or silence |
| A15 | Network failure | Turn Wi-Fi off while running | Detection and voice continue; API unreachable only; no errors spoken repeatedly | Detection or voice stops |

Do not hot-plug the CSI ribbon cable while powered: it can damage the camera or the Pi.

## 10. Rollback

| Situation | Command (on the Pi) | Result |
|---|---|---|
| Undo the file install | `sudo systemctl stop basira` (if running), then `bash ~/basira/release-tool.sh --rollback` | Previous app and replaced model files restored; the release being removed is kept in `~/basira/backups/<time>-before-rollback/` |
| List backups | `bash ~/basira/release-tool.sh --list-backups` | Stamp, contents, release |
| Specific backup | `bash ~/basira/release-tool.sh --rollback <stamp>` | |
| Environment broke after `--fresh-venv` | `mv ~/basira/venv ~/basira/venv.failed && mv ~/basira/venv.previous-<date> ~/basira/venv` | Old environment back |
| First install (nothing to roll back to) | `sudo systemctl disable --now basira` | Basira stops; your files stay in `~/basira` for you to remove when you decide |
| `.env` | Copy of the old one in `~/basira/backups/<time>/env.backup` (mode 600) | |

`~/basira/data` (SOS database, faces, cache) is never changed by install or rollback. `install_release.sh` never deletes: anything it replaces is moved into `~/basira/backups/`. apt packages installed by `setup_pi.sh` are left in place by rollback; they are standard Raspberry Pi OS packages and do not interfere with other software.

## 11. Startup and troubleshooting

| Symptom | Check | Fix |
|---|---|---|
| `operator torchvision::nms does not exist` | `~/basira/venv/bin/python ~/basira/app/scripts/deploy/check_torch.py --expect-cpu` | `setup_pi.sh --edition core --keep-system-torch --fresh-venv` (the old venv is moved aside, not deleted). Do not remove Debian torch to fix this: the venv pair must be complete |
| `numpy.dtype size changed` | `python3 -c "import numpy; print(numpy.__version__)"` versus the venv | Rerun `setup_pi.sh`; it pins the venv to the system NumPy |
| Camera not found | `rpicam-hello --list-cameras`; ribbon orientation; `camera_auto_detect=1` in `/boot/firmware/config.txt` | Power off, reseat the cable |
| No sound | `aplay -l`; `wpctl status`; volume | Choose the right sink; check `audio` group (log out and in after setup) |
| Service restarts repeatedly | `journalctl -u basira -n 100` | Fix the reported cause; `verify_pi.sh` |
| Setup stopped mid-download | Network | Rerun the same `setup_pi.sh` command |
| `Preflight` FAIL | Read the FAIL line | Each one names its fix; nothing was changed |
