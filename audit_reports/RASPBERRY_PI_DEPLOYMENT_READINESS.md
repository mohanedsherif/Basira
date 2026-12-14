# BASIRA — Raspberry Pi Deployment Readiness

Audit date: 2026-11-21 · Commit `c2db1a4`. Nothing was deployed or installed in this audit. Pi facts come from the read-only outputs `pi_inspection.txt` and `pi_preinstall.txt` (2026-11-07, run by the user). They may be out of date.

## 1. Target as last inspected

| Item | Value |
|---|---|
| Board | Raspberry Pi 5 Model B Rev 1.1, 7.9 GiB RAM, 4 cores |
| OS | Debian 13.7 Trixie (Raspberry Pi reference 2026-10-06), kernel 6.18.50, aarch64, glibc 2.41 |
| Python | 3.13.5 (system, externally managed) |
| Camera | IMX708 detected by libcamera (modes 1536×864@120, 2304×1296@56, 4608×2592@14) |
| Audio | **No usable output**: HDMI only, both disconnected; PipeWire sink "Dummy Output". No capture device |
| Thermal/power | 46 °C idle, fan 0 rpm, `throttled=0x0`, 5.15 V |
| Storage | 43 GB free on a 57 GB SD card; 2 GB zram swap |
| Existing software to preserve | Debian `python3-torch 2.6.0+dfsg-7`, `python3-torchvision 0.21.0-3` (installed by hand on 2026-11-06/07; NMS works); `~/yolo/venv` (**torch 2.15.0+cpu with torchvision 0.29.2: NMS broken**), `~/yolo/venv-fixed` (uses Debian torch; NMS OK) |
| Network | PyPI, PyTorch CPU index and apt mirrors reachable over IPv4; IPv6 has no route |
| apt simulation of setup | Missing: `espeak-ng`, `sqlite3` → 6 new packages, **0 upgrades, 0 removals** |
| Time zone | Asia/Dushanbe (should be Africa/Cairo) |

## 2. Requirements from the brief

| # | Requirement | Verdict | Evidence |
|---|---|---|---|
| 1 | Preserves existing environments | **YES, with the flag.** Without `--keep-system-torch`, setup **stops** (does not remove) when Debian torch is present (`setup_pi.sh:80-90`). With the flag, Debian torch is kept and the venv's pinned `2.12.1+cpu` pair shadows it; `check_torch.py` accepts this only when exactly one copy is inside the venv (`check_torch.py:119-138`). `~/yolo/*` is never touched (no script refers to it except the read-only check) | code |
| 2 | Separate BASIRA venv | YES: `~/basira/venv`, `--system-site-packages` for Picamera2 (`setup_pi.sh:116-125`). `--fresh-venv` moves, never deletes | code |
| 3 | No unexpected system upgrades or removals | **NOT GUARANTEED** (BUG-006): `apt-get install -y --no-upgrade` without a simulation gate or `--no-remove`. Current simulation is clean | `setup_pi.sh:109-113` |
| 4 | Verifies release checksums | YES: `install_release.sh:133-136, 220-221`, `deploy_pi.sh:131-139`, `verify_pi.sh:38-39` | code |
| 5 | Verifies torch/torchvision NMS | YES: `check_torch.py` (pair rule, build tag, location, real `torchvision.ops.nms`), run by `setup_pi.sh:171-172` and `verify_pi.sh:42`. Proven in emulated ARM64 (E-07), **not on the Pi** | code + emulation log |
| 6 | Safe rollback | **PARTIAL.** `install_release.sh --rollback` restores app + models + edition and keeps the release being left (`:53-96`). It does **not** restore the venv (prints advice), `.env` (copied to the backup but not restored), or service state. `deploy_pi.sh` keeps `app.previous` plus a tar backup but has no automatic rollback on failed start (BUG-015) | code; sandbox test T-R-03 passes on Windows |
| 7 | Avoids unnecessary downloads | YES for pip (exact lock, wheels only, `--no-deps`, pip config ignored). Core lock: 47 packages including torch +cpu (large). `pip install --upgrade pip` is an unpinned extra (`setup_pi.sh:132`) | code |
| 8 | Handles incomplete installs and failed startups | Install: `set -euo pipefail`, re-runnable, pip resume settings (`setup_pi.sh:128`). Startup: `Restart=on-failure`, `RestartSec=5`, `StartLimitBurst=10` per 300 s, watchdog 30 s fed only while the detector lives, invalid config exits 2 | code |

## 3. Validation scripts that can report a false PASS

| Script:line | Construct | Effect |
|---|---|---|
| `run_pi_validation.sh:31` | `pytest … \| tee … \|\| true` | test failures hidden; exit 0 (BUG-007) |
| `run_pi_validation.sh:56` | `vcgencmd … \|\| true` | acceptable (diagnostic only) |
| `setup_pi.sh:150` | `pip check … \|\| true` | **acceptable**: output is filtered and the script fails on Basira-package problems (lines 153-164) |
| `setup_pi.sh:197` | prewarm `\|\| echo WARNING` | visible warning; acceptable |
| `verify_pi.sh:78` | speaker test always exits 0 | false PASS (BUG-005); the Pi currently has only "Dummy Output" |
| `verify_pi.sh:56` | `grep -q ":"` on merged stdout/stderr | possible false PASS (BUG-008) |
| `verify_pi.sh:74-76, 102-104` | Arabic voice / SOS mode checks cannot fail | (BUG-025) |
| `verify_pi.sh:109` | API checked on 127.0.0.1 only | passes while the phone cannot connect (BUG-009) |
| `install_release.sh:192` | integrity result not acted on | (BUG-026) |

## 4. Compatibility checks

| Item | Status |
|---|---|
| Lock files | `requirements-pi-trixie(-core).lock` match Python 3.13 and system NumPy 2.2.4 (`pi_locks.py` TARGETS); `pi_locks.py check` reported PASS (per `BASIRA_TEST_RESULTS.md` S-01; not re-run here because it needs network access) |
| Ultralytics 8.4.84 NCNN backend | `model_manager._apply_threads` replaces `backend.net`; the attribute exists in 8.4.84 (`ultralytics/nn/backends/ncnn.py:34`) |
| torch needed on the NCNN path | Yes: `model_manager.py:456` imports torch, and Ultralytics needs it. The lock supplies `torch 2.12.1+cpu` |
| Picamera2 0.3.38 `capture_array(wait=2.0)` as a timeout | **NOT TESTED**. Only exercised against the fake; verify on the Pi (`sources.py:274`) |
| Venv `pillow 13`, `opencv-python 4.13` shadowing Debian copies used by Picamera2 | **NOT TESTED**. The emulated install imported Picamera2 (E-04/E-05) but never captured |
| pygame → PipeWire under systemd with lingering | **NOT TESTED**; no speaker exists |
| `XDG_RUNTIME_DIR=/run/user/<uid>` in the unit | needs linger (`setup_pi.sh:201`) |

## 5. Remaining prerequisites before installing

1. **Connect an audio output** (USB speaker / USB DAC / Bluetooth) and confirm a non-dummy default sink with `wpctl status`.
2. Decide the API bind address (Wi-Fi IP) and write it to `~/basira/.env` (BUG-009).
3. Fix or knowingly accept BUG-006 (apt guard). At minimum, re-run `pi_preinstall_checks.sh` on the same day and confirm 0 upgrades and 0 removals.
4. Set the time zone (`timedatectl set-timezone Africa/Cairo`, which is the user's decision).
5. Make sure the official 5 V / 5 A supply and the active cooler are fitted (fan showed 0 rpm at idle, which is normal at 46 °C).

## 6. Recommended install sequence (for when approved; not executed)

```
# PC
python scripts/deploy/build_release.py --edition core --archive      # clean tree only
# copy dist/basira-core-<rev>.tar.gz + .sha256 to the Pi with scp
# Pi
sha256sum -c basira-core-<rev>.tar.gz.sha256
tar -xzf … -C ~/basira-staging
bash ~/basira-staging/<name>/app/scripts/deploy/install_release.sh --check
bash ~/basira-staging/<name>/app/scripts/deploy/install_release.sh --install
cd ~/basira/app && bash scripts/deploy/setup_pi.sh --edition core --keep-system-torch
bash scripts/deploy/verify_pi.sh            # read every line; see §3 for checks that cannot fail
# then, separately: --service, PERFORMANCE_AUDIT.md §5 validation
```

## 7. Verdict

**The deployment tooling is well-built, but not yet ready for an unattended install.** Integrity checks, pinning, torch-pair verification and backups are strong. The blockers are:
- the missing apt removal guard;
- verification checks that cannot fail, especially the speaker check;
- the API binding;
- the absence of any audio device on the Pi.

Rollback covers files but not the venv or `.env`. **Readiness: install-ready with supervision after items 1-3 of §5. Not production-ready.**
