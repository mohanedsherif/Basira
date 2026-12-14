# Basira — Test Results

Date: 7 November 2026. Code: branch `pi-migration-baseline`: baseline `aa23ef6` → `0895b15` (preparation) → `c25ccfb` (archive route, inspection). The Core release `basira-core-c25ccfb.tar.gz` was built from `c25ccfb`.

> **No test in this document ran on a Raspberry Pi.** The Pi (Raspberry Pi 5, `mohaned@192.168.100.193`, Python 3.13.5, IMX708) is reachable: you have logged in over SSH, copied files with SCP and captured a still with the camera. Port 22 is also reachable from the agent on this PC, but the Pi accepts only your password, so every Pi command is run by you. Windows results are labelled *Windows*. The emulated run (§3) is labelled *emulated ARM64*: it is a Debian container on QEMU, not a Pi, and has no camera, speaker, GPIO, Pi kernel or realistic speed. Every Pi-hardware row is **NOT TESTED** or **BLOCKED**.

Status words: **PASS**, **FAIL**, **BLOCKED** (cannot run without something missing), **NOT TESTED**.

## 1. Summary

| Level | Environment | Result |
|---|---|---|
| 1 Static: syntax, imports, config, dependencies, file integrity | Windows + package indexes | **PASS**. 4/4 locks check out; both releases build with verified checksums; 5 shell scripts pass `bash -n` |
| 2 Unit | Windows | **PASS**: part of 461 passed / 2 skipped / 0 failed |
| 3 Integration (simulated devices) | Windows | **PASS** for camera adapters with recorded input, detector, voice queue, API with the real mobile client, SOS state machine (dry run), deploy script in a sandbox |
| 3 Integration (install path) | Emulated ARM64 Trixie (QEMU, not a Pi) | **PASS** for the dependency install and the torch/NMS gate; later setup steps not reached (§3) |
| 4 Real hardware | Raspberry Pi 5 | **NOT TESTED**: Pi reachable by you (SSH, SCP, a camera still done by you); Basira not yet installed. Acceptance criteria A1–A15 in `BASIRA_PI_DEPLOYMENT_HANDOFF.md` §9 |
| 5 End to end | Raspberry Pi 5 | **NOT TESTED** |

## 2. Windows test suite

`pytest` in `.venv` (Python 3.13.7, torch 2.12.1+cu130, Ryzen 7 8700F).

| Run | Passed | Skipped | Failed | Time |
|---|---|---|---|---|
| Before preparation (Phase One audit) | 375 | 2 | 0 | 179 s |
| After preparation | 459 | 2 | 0 | 181 s |
| Final run, all preparation changes (committed as `0895b15`) | **461** | 2 | **0** | 184 s |
| After the archive route and inspection update (`c25ccfb`) | **469** | 2 | **0** | 191 s |
| After Debian-torch coexistence and missing-only apt (`01b4d70`) | **475** | 2 | **0** | 190 s |

Skipped in both runs: `test_camera_adapters.py:255` needs Raspberry Pi hardware; `test_app_modes.py:187` needs Unix sockets (the systemd notify path).

### 2.1 New tests (`tests/test_pi_migration.py`, 83)

| ID | Area | What is checked | Result |
|---|---|---|---|
| T-F3-01..05 | torch pairing | Released pairs accepted (2.0↔0.15 … 2.12↔0.27, +cpu, +cu130) | PASS |
| T-F3-06..10 | torch pairing | Refused: torchvision left behind, `+cpu` torch with PyPI torchvision (both directions), cpu/cu mix, unknown major | PASS |
| T-F3-11 | versions | `2.13.0rc1` parsed as 2.13.0 (the test found a real parsing bug, now fixed) | PASS |
| T-F3-12,13 | duplicates | A pip torchvision plus an apt torchvision are both found; different versions are a problem | PASS |
| T-F3-14 | broken import | `operator torchvision::nms does not exist` on import is reported, not raised | PASS |
| T-F3-15 | real NMS | This environment passes; `torchvision.ops.nms` really runs and keeps `[0, 2]` | PASS (Windows) |
| T-F3-16 | CPU build | `--expect-cpu` flags CUDA builds exactly when torch is one | PASS (Windows: correctly flags cu130) |
| T-F3-17 | venv leak | torch loaded from outside the venv is refused | PASS |
| T-F3-18 | CLI | Exit code and JSON report agree | PASS |
| T-F3-19..21 | `setup_pi.sh` in a sandbox | Refuses apt `python3-torch*`; refuses to run without a lock; rejects an unknown edition. In all three, **no `sudo` or `apt-get` call happens** | PASS |
| T-F3-22,23 | scripts | Setup installs only pinned wheels (`--no-deps --only-binary`), gates on `check_torch.py --expect-cpu` and `pip check`, and the unpinned fallback is gone; `verify_pi.sh` runs the torch check | PASS |
| T-F7-01,02 | release | Complete core and full model sets build | PASS |
| T-F7-03..16 | release | For each edition, the build **stops** on: a missing NCNN `.bin` or `metadata.yaml`, a corrupt `.param`, a Git LFS pointer instead of weights, a missing or empty Piper voice, invalid Piper JSON. Nothing is left in the output folder | PASS |
| T-F7-17 | release | full stops without the OCR model | PASS |
| T-F7-18 | release | core neither needs nor ships OCR, face or depth models | PASS |
| T-F7-19 | release | The optional 224 px validation model may be absent (note printed) | PASS |
| T-F7-20 | release | `MODEL_MANIFEST.json` sizes and SHA-256 match the shipped files; `RELEASE` and the model manifest are in the checksum manifests | PASS |
| T-F7-21,22 | release | This repository has every mandatory model for both editions | PASS |
| T-F7-23,24 | release | Unused models are not shipped; the Pi profile never points at an unshipped model | PASS |
| T-L-01..10 | locks | Wheel tag matching (glibc, free-threaded, x86, sdist) | PASS |
| T-L-11..19 | locks | Closed lock passes; unpinned dependency, missing aarch64 wheel, Requires-Python upper bound (the `backports-strenum` case), NumPy conflict, out-of-range pin and unneeded pin are all caught; markers are evaluated for the Pi, not this PC; the core lock is derived from the full one | PASS |
| T-L-20..26 | locks | Committed core locks are subsets of the full locks; every lock pins a matched `+cpu` pair, no NumPy and no CUDA packages; the edition roots cover the requirement files | PASS |
| T-P-01..03 | profiles | Inheritance; inheritance loop is an error; an unknown profile fails validation | PASS |
| T-P-04..07 | profiles | Both editions keep the Pi base (CSI, NCNN 416, API, SOS dry run) with every unreliable feature off; core has OCR and faces off; full has them on | PASS |
| T-P-08 | features kept | Every perception module (currency, emotion, depth, OCR, faces, colour, scene) is still in the code | PASS |
| T-I-01,02 | inspection | Read-only script parses and contains no state-changing commands | PASS |
| T-I-03 | inspection | Never prints `.env`, environment values, history or SSH keys; pip config only through the masking filter | PASS |
| T-R-01 | release | `--archive` refuses uncommitted code | PASS |
| T-R-02 | release | Archive name, full commit, core-only pins, `.sha256` and contents agree | PASS |
| T-R-03 | `install_release.sh` in a sandbox | `--check` changes nothing; `--install`; upgrade with a changed model moves the old app, the changed model and a copy of `.env` into a backup and leaves `data/` alone; `--rollback` restores app and model | PASS |
| T-R-04,05 | `install_release.sh` | Refuses while the service runs, and refuses a tampered model file; in both cases `~/basira` is not created | PASS |
| T-S-01 | safety | basira-core resolves `BASIRA_DISTANCE_MODE=off` (never speaks metres) | PASS |
| T-S-02 | setup | `setup_pi.sh` ignores pip config files (Raspberry Pi OS piwheels index) | PASS |
| T-C-01 | coexistence | Debian torch 2.6 / torchvision 0.21 shadowed by a venv 2.12.1+cpu / 0.27.1+cpu pair: duplicates are warnings, the import-location check still runs | PASS |
| T-C-02 | coexistence | Venv torch + Debian-only torchvision (the nms mix) is still a problem | PASS |
| T-C-03 | coexistence | Two copies inside the venv are still a problem | PASS |
| T-C-04 | `setup_pi.sh --keep-system-torch` in a sandbox | Keeps Debian torch; apt is asked only for the missing package, with `--no-upgrade`; no remove/purge | PASS |
| T-C-05 | setup | Without the flag it names both choices; no `apt remove` or `--break-system-packages` anywhere | PASS |
| T-C-06 | `pi_preinstall_checks.sh` | Parses; no sudo; apt only with `-s`; no file writes; bytecode writing off | PASS |

### 2.2 Final run

After every change in this document (including `--fresh-venv`, the read-only inspection script and the `$USER` fix found in §3), in a run with nothing else competing for the CPU: **461 passed, 2 skipped (same two as above), 0 failed, 183 s.** The only warnings are EasyOCR's use of a deprecated PyTorch quantization API (F8 in the audit).

## 3. Emulated ARM64 install (not a Raspberry Pi)

**What:** `docker run --platform linux/arm64 debian:trixie` on this PC: QEMU emulation of aarch64, Debian 13, glibc 2.41, Python 3.13.5. The official Raspberry Pi apt repository was added through its `raspberrypi-archive-keyring` package, and the core release (checksums verified) was copied into `~/basira`. Then the **real, unmodified `setup_pi.sh --edition core`** ran.

**What it is not:** a Raspberry Pi. No camera, speaker, GPIO, Pi kernel or device tree, and the speed means nothing. It tests the install path only.

| ID | Step | Result | Evidence |
|---|---|---|---|
| E-01 | Release checksums after copying | PASS | `sha256sum -c` on app and models |
| E-02 | Edition and lock selection | PASS | `requirements-pi-trixie-core.lock` chosen |
| E-03 | Apt PyTorch guard | PASS | "None installed." |
| E-04 | apt packages incl. `python3-picamera2` from the Raspberry Pi repo | PASS | installed |
| E-05 | Install the 47 core pins with `--no-deps --only-binary=:all:` | **PASS**: every package installed from a wheel, with no dependency resolution | `Successfully installed …` |
| E-06 | `pip check` restricted to Basira's packages | **PASS** | "no problems in Basira's packages". This shows the generated core lock is complete in practice, not only on paper |
| E-07 | `check_torch.py --expect-cpu` | **PASS**: torch 2.12.1+cpu and torchvision 0.27.1+cpu, both from `/root/basira/venv/lib/python3.13/site-packages`, CPU only, **`torchvision.ops.nms` kept `[0, 2]` on aarch64** | log |
| E-08 | `.env` created with a fresh API token | PASS | |
| E-09 | Group membership step | **FAIL → fixed**: `$USER` is unset in the container's root shell, and `set -u` stopped the script. A real Pi login or SSH session sets `$USER`, but some sudo and cron contexts do not, so the script now falls back to `id -un` | `setup_pi.sh` line 26 |
| E-10 | Voice pre-render, NCNN model load and detection in the container, `import easyocr` refused in core | **NOT TESTED** (reruns incomplete) | Two re-runs after the E-09 fix: the first lost DNS mid-download (run 2), the second fell to ~28 kB/s (about an hour for torch) and I stopped it. `docs/deployment.md` reports an earlier emulated run in which these steps passed, with the previous install method; I have not seen that run's logs |

Logs and the container script: `benchmarks/results/emulated_arm64_trixie/` (`setup_core_run1.log` covers E-01..E-09; `setup_core_run2_network_drop.log`; `emu_test.sh`). The run also confirmed the lock checker's assumption that Trixie's system NumPy is 2.2.4.

## 3a. Release models, functional check (Windows CPU)

The models were loaded **from `dist/release/models` of the built Core release**, not from the repository copies. YOLO11n NCNN 416 px and 320 px each found bus + 3 persons on Ultralytics' `bus.jpg` (19 ms and 14 ms). The Piper voices synthesized English (1.7 s of audio) and Arabic (2.4 s of audio). These times are Windows times and **say nothing about the Pi**. All 10 Core model files match the SHA-256 values in `BASIRA_RELEASE_MANIFEST.md`, and all 115 files in the archive match its manifest.

## 4. Static checks run outside pytest

| ID | Check | Result | Evidence |
|---|---|---|---|
| S-01 | `pi_locks.py check`: all 4 locks, exact aarch64 wheel metadata | **PASS** after one fix: `nvidia-ml-py`, a dependency of ultralytics on every platform, was missing from the locks | `requirements-pi-bookworm(-core).lock`: 70/47 pins, cp311, NumPy 1.24.2: OK. `requirements-pi-trixie(-core).lock`: 70/47 pins, cp313, NumPy 2.2.4: OK |
| S-02 | torch/torchvision `+cpu` aarch64 wheels exist on the PyTorch index | PASS | cp310–cp314 |
| S-03 | `bash -n` on `deploy_pi.sh`, `setup_pi.sh`, `verify_pi.sh`, `run_pi_validation.sh`, `pi_readonly_inspect.sh` | PASS | |
| S-04 | No CRLF in shell scripts, profiles, locks or the service file | PASS | |
| S-05 | Secret scan of the 226 files in the baseline commit | PASS | no tokens, keys or credentials |
| S-06 | Release builds | PASS | core: 103 app files (incl. `RELEASE`) + 10 model files (141 MB); full: 103 + 18 (536 MB). See `BASIRA_RELEASE_MANIFEST.md` |

## 5. Raspberry Pi acceptance tests (all pending)

| ID | Test | Expected | Status | Blocker |
|---|---|---|---|---|
| P-01 | Read-only inspection | OS, Python, camera, audio, conflicts recorded | **PASS** (2026-11-07): Pi 5 Rev 1.1, 7.9 GiB, Debian 13.7 Trixie, Python 3.13.5, IMX708 listed, 43 GB free; found Debian torch 2.6/0.21, HDMI-only audio (Dummy Output), no mic | `pi_inspection.txt` (local) |
| P-01b | Pre-install checks (HTTPS, apt simulation, ~/yolo venvs) | All indexes HTTP 200/206; apt adds only missing packages, 0 upgrades/removals | NOT TESTED | You run `pi_preinstall_checks.sh` |
| P-02 | `setup_pi.sh --edition core` | Completes; `check_torch.py --expect-cpu` PASS on the Pi | NOT TESTED | After GO |
| P-03 | `verify_pi.sh` | All PASS | NOT TESTED | After P-02 |
| P-04 | CSI camera detection and capture, colour order | Frames BGR, configured size and FPS | NOT TESTED | Pi + camera |
| P-05 | Camera → YOLO on live frames | Detections, latency measured | NOT TESTED | Pi + camera |
| P-06 | Spoken alert from a real obstacle | Audible warning, end-to-end delay measured | NOT TESTED | Pi + camera + speaker |
| P-07 | Arabic and English speech on the speaker | Audible, correct language | NOT TESTED | Pi + speaker |
| P-08 | Service start, watchdog, restart after a kill, reboot | Comes back on its own | NOT TESTED | Pi |
| P-09 | Camera unplugged and replugged | Spoken warning, recovers without restart | NOT TESTED | Pi + camera |
| P-10 | Mobile app ↔ Pi over Wi-Fi | Status, controls, SOS shown | NOT TESTED | Pi + phone |
| P-11 | SOS, dry run | Recorded, spoken "not configured", nothing sent | NOT TESTED | Pi |
| P-12 | SOS, real Telegram send | Accepted by Telegram, received | NOT TESTED | Your authorization and a consenting recipient |
| P-13 | GPIO buttons | Read / describe / mute / SOS hold | NOT TESTED | Pi + wired buttons |
| P-14 | 30–60 min soak: temperature, throttling, memory | No throttling, flat memory | NOT TESTED | Pi |
| P-15 | Performance: CPU, RAM, latency, FPS, startup | Measured → `BASIRA_PI_PERFORMANCE.md` | NOT TESTED | Pi |
| P-16 | basira-full: OCR on real signs (time, memory) | Readable text, time measured | NOT TESTED | Pi (after core) |
| P-17 | basira-full: faces on enrolled people | Correct names, no false names | NOT TESTED | Pi + consenting people |
| P-18 | Depth on head-mounted footage | Validated before switching on | NOT TESTED | Pi + labelled footage |
| P-19 | ESP32 / glasses ↔ Pi | — | NOT TESTED | Hardware; XIAO link not implemented |
