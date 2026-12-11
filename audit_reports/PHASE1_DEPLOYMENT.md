# BASIRA Phase 1 — Deployment and supervised hardware validation

**Status: NOT deployed.** Nothing on the Raspberry Pi was changed. Deploy only with your explicit
go-ahead, with a person supervising the wearer. Real SOS stays off (`BASIRA_SOS_DRY_RUN` defaults
to `true` in code; do not set it to `false`). BASIRA is a student prototype, not a certified
mobility or collision-avoidance device.

Candidate: `dist/basira-core-519e731.tar.gz`
SHA-256 `d5ce8b8bc39b33379adc0fe5624ad256008171c2a93acd54f952714a2f6c1290`
Built by `build_release.py --archive` from clean commit `519e731` (no `+dirty`). Contains
`75e6230` (test fix, offline OCR, camera 180° in code) and `519e731` (Phase 1).

**Update scope:** a full Core release install is needed, because `src/` changed (camera,
distance, detector, OCR, phrases), not only tests or evaluation files. Model weights are
byte-identical to `112ff6b`, so the installer replaces no weight file (only `MODEL_MANIFEST.json`
metadata differs). `~/basira/.env`, `~/basira/data/` (settings, faces, SOS database,
`camera_calibration.json`) and `~/basira/venv` are not touched by the installer.

## Behaviour changes the wearer will notice

1. No spoken metres ("Someone is ahead of you" instead of "... 3 meters ahead of you") until
   `python -m basira.tools.calibrate` passes on this device. Direction, "very close" and
   "approaching" warnings are unchanged.
2. A scene summary asked for while the camera or detection is not working is answered at once:
   "I can't see right now: the camera or obstacle detection is not working".
3. Camera rotation is now in the code (default 180°, `Transform(hflip=1, vflip=1)` on video and
   OCR stills); it replaces the Pi's local edit with the same effect.

## Step 1 — read-only inspection on the Pi (changes nothing)

```bash
cd ~/basira/app
cat RELEASE                                             # expect source_revision=112ff6b
sha256sum -c MANIFEST.sha256 2>/dev/null | grep -v ': OK$'   # files edited locally since install
grep -n "Transform" src/basira/camera/sources.py        # the local 180° fix
systemctl cat basira.service >/dev/null 2>&1 && echo "service installed" || echo "service NOT installed"
systemctl is-active basira
ls -ld ~/basira/.env ~/basira/app/.env ~/basira/data ~/basira/app/.runtime ~/basira/app/models 2>&1
ls ~/basira/data ~/basira/app/.runtime 2>&1                # names only
grep -c '^BASIRA_SOS_DRY_RUN=false' ~/basira/.env ~/basira/app/.env 2>/dev/null   # every count must be 0
```

Where things live decides what the install keeps in use. The installer keeps `~/basira/.env`,
`~/basira/data` and `~/basira/models` in place and MOVES the whole `~/basira/app` (including any
`app/.env` or `app/.runtime`) into `~/basira/backups/<stamp>/app`. Nothing is deleted, but
whatever lives only inside `app/` is no longer used by the new release. So, before installing:

* `.env` only at `~/basira/app/.env` (none at `~/basira/.env`): copy it out first, keeping it private:
  `install -m 600 ~/basira/app/.env ~/basira/.env`
* Runtime data only in `~/basira/app/.runtime` (settings, `camera_calibration.json`, audio cache)
  and no `~/basira/data`: copy it first, the original stays:
  `cp -a ~/basira/app/.runtime ~/basira/data && chmod 700 ~/basira/data`
* Both `~/basira/data` and `~/basira/app/.runtime` hold files: stop and send me the two listings;
  do not merge them by hand.

Send me the output of the second and third commands. **Proceed only if** the only locally edited
file is `src/basira/camera/sources.py` and its edit is the `Transform(hflip=1, vflip=1)` on the
video and still configuration. Any other locally edited file would be replaced by the install:
stop and tell me first.

Optional extra backup of local edits (the installer also keeps the whole old app):

```bash
mkdir -p ~/basira/manual-backup-20261211
cp -a ~/basira/app/src/basira/camera/sources.py ~/basira/manual-backup-20261211/
```

## Step 2 — copy and verify (from the PC, then on the Pi)

```powershell
scp "dist\basira-core-519e731.tar.gz" "dist\basira-core-519e731.tar.gz.sha256" mohaned@<pi-address>:~/
```

```bash
cd ~ && sha256sum -c basira-core-519e731.tar.gz.sha256        # must print OK
mkdir -p ~/releases && tar -xzf basira-core-519e731.tar.gz -C ~/releases
bash ~/releases/basira-core-519e731/app/scripts/deploy/install_release.sh --check
```

`--check` changes nothing; it verifies both manifests and prints what would be replaced.

## Step 3 — install (moves the old app to ~/basira/backups/<stamp>/, never deletes)

Stop whatever runs BASIRA now (the service, or a foreground `python -m basira` with Ctrl+C), then:

```bash
sudo systemctl stop basira 2>/dev/null || true   # the installer refuses while the service runs
bash ~/releases/basira-core-519e731/app/scripts/deploy/install_release.sh --install
```

The install does not touch the venv, apt packages or `.env`. Do NOT run `setup_pi.sh` for this
update: it re-installs the pinned Python packages into the working venv, which is not needed here
(the lock files did not change since `112ff6b`).

### 3a — if `basira.service` IS installed

```bash
bash ~/basira/release-tool.sh --start       # starts the service; rolls back if the health gate fails
journalctl -u basira -n 60 --no-pager
```

### 3b — if `basira.service` is NOT installed: run in the foreground (changes nothing in the system)

Same environment the service would use (from `deployment/basira.service`). Without
`BASIRA_ENV_FILE`, `BASIRA_RUNTIME_DIR` and `BASIRA_MODELS_DIR` the app would read `app/.env`,
`app/.runtime` and `app/models` instead.

```bash
cd ~/basira/app
BASIRA_PROFILE=basira-core BASIRA_ENV_FILE=$HOME/basira/.env BASIRA_RUNTIME_DIR=$HOME/basira/data BASIRA_MODELS_DIR=$HOME/basira/models PYTHONPATH=$HOME/basira/app/src PYTHONUNBUFFERED=1 XDG_RUNTIME_DIR=/run/user/$(id -u)   ~/basira/venv/bin/python -m basira
```

Stop with Ctrl+C. There is no automatic health-gate rollback in this mode: if it does not come up
healthy, use Step 4 by hand. `BASIRA_SOS_DRY_RUN` stays `true` unless `.env` says otherwise
(Step 1 checked that it does not).

### 3c — optional: install only the systemd unit (no packages, no venv changes)

This is the service part of `setup_pi.sh --service`, without its apt/pip steps. It needs sudo,
starts the app at boot, and keeps the audio session alive without a login:

```bash
sudo loginctl enable-linger "$USER"
sed -e "s|__USER__|$USER|g" -e "s|__UID__|$(id -u)|g" -e "s|__HOME__|$HOME|g"     -e "s|__PROFILE__|basira-core|g" ~/basira/app/deployment/basira.service   | sudo tee /etc/systemd/system/basira.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable basira.service
bash ~/basira/release-tool.sh --start       # health-gated start, as in 3a
```

Undo 3c: `sudo systemctl disable --now basira; sudo rm /etc/systemd/system/basira.service;
sudo systemctl daemon-reload` (and `sudo loginctl disable-linger "$USER"` if it was not enabled before).

In the log, expect: `[Camera] CSI sensor: imx708…`, the YOLO model line, no `[Summary]`/`[Distance]`
errors. `GET /diagnostics` → `distance.metres` should read
`none: no validated on-device distance check …` (or `… check failed …`).

## Step 4 — rollback (any time)

```bash
bash ~/basira/release-tool.sh --list-backups
bash ~/basira/release-tool.sh --rollback            # newest backup: the 112ff6b app with its local camera edit
sudo systemctl restart basira      # with the service; otherwise run the 3b command again
```

Rollback does not need the service; it refuses only while the service is running. Files you
copied out of `app/` in Step 1 (`~/basira/.env`, `~/basira/data`) stay where they are; the
originals come back with the old app.

The rollback puts back the previous app folder exactly (including the local camera edit) and the
model files the install replaced (none expected). `.env` and `data/` were never changed.

## Step 5 — supervised hardware tests (none of these has been run)

Record every result in the table; a test not run stays "not run", never "passed".

| # | Setup (supervisor present) | Expected | Result |
|---|---|---|---|
| H0 | Stop BASIRA; `cd ~/basira/app; BASIRA_ENV_FILE=~/basira/.env BASIRA_MODELS_DIR=~/basira/models PYTHONPATH=src ~/basira/venv/bin/python scripts/deploy/camera_check.py --seconds 5 --out ~/` and open `~/camera_check.jpg`; then start BASIRA again | upright image (sky up); hold a red object: it looks red | |
| H1 | Person stands still, close and ahead, 60 s | "Danger! Person is very close…" **once**; then silence | |
| H2 | Same person, still, 3–4 m ahead, 60 s | one "Someone is ahead of you", then silence | |
| H3 | Person walks slowly from 5 m towards the wearer | one approach or very-close warning as they close in; no repetition while standing | |
| H4 | Person steps from ahead to the left, stays 3 s; then to the right | one update per settled side | |
| H5 | Second person enters while the first stands still | the second is announced; the first is not repeated | |
| H6 | Wearer turns the head slowly left and right for 20 s with one person in view | at most one update per person per ~4 s | |
| H7 | Person leaves the view for 1 s and returns; then leaves for 10 s and returns | 1 s: silence; 10 s: announced again | |
| H8 | Danger alert while a long text is being read aloud (press Read on a page, then a person steps in close) | the danger interrupts the reading at once; reading resumes | |
| H9 | Turn the JBL headset off for 10 s, then on | log reports the audio device problem; speech returns after reconnecting; no crash | |
| H10 | Press "summary" with the lens covered and a person in front | covered lens is NOT a camera failure: answer from what is seen (usually "I don't detect any objects I know…") — record it | |
| H11 | Performance: `sudo systemctl stop basira; bash ~/basira/app/scripts/deploy/run_pi_validation.sh` (about 1 h; results in `~/basira/data/validation/`) | compare with 7.3 FPS, 45 ms median inference, 61 ms end-to-end, 604 MB | |

Camera-disconnect and detector-failure summaries (`I can't see right now…`) are tested only in
simulation; do not unplug the camera ribbon while the Pi is powered.

## Step 6 — known-distance check at 1, 2, 3, 4, 5 m (optional, enables metres only if it passes)

Flat floor, tape from the lens to the person's toes, person standing still, whole body in view:

```bash
sudo systemctl stop basira
cd ~/basira/app
BASIRA_RUNTIME_DIR=~/basira/data BASIRA_MODELS_DIR=~/basira/models PYTHONPATH=src \
  ~/basira/venv/bin/python -m basira.tools.calibrate --spec --person-height <metres> --distances 1 2 3 4 5
sudo systemctl start basira
```

`BASIRA_RUNTIME_DIR` matters: without it the result is saved in `app/.runtime/`, which the service
never reads. For each distance the tool prints the box share and "lens data says X m"; copy those
lines here and compute the error (|X − tape| / tape). Expect no usable box at 1–2 m when the
feet are out of view (calculated: feet enter the frame from about 4.2 m on the standard lens, 2.4 m
on the wide lens, for a level camera 1.6 m high). Metres are enabled only if the mean error is at
most 15 %; otherwise the glasses keep speaking direction only.

| Tape (m) | Box share | Lens says (m) | Error | Note |
|---|---|---|---|---|
| 1 | | | | |
| 2 | | | | |
| 3 | | | | |
| 4 | | | | |
| 5 | | | | |
