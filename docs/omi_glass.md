# Omi Glass as Basira's camera

Omi is used in Basira with the permission of Omi (accepted by Omi's CEO, 2026-12-05).

## What it does

`BASIRA_CAMERA_BACKEND=omi` makes Omi Glass (XIAO ESP32-S3 Sense, stock Omi firmware) the
camera. The glasses send JPEG photos over Bluetooth LE to the Raspberry Pi; detection, alerts,
voice, SOS and the API are unchanged. Code: `src/basira/camera/omi.py`.

The protocol comes from the open-source firmware (`omiGlass/firmware/src`, version 2.3.2):

| Item | Value |
|---|---|
| Service | `19B10000-E8F2-537E-4F6C-D104768A1214` |
| Photo data (notify) | `19B10005-…`: `[0,0,orientation,≤199 B]`, then `[index lo, index hi, ≤200 B]`, end `FF FF` |
| Photo control (write) | `19B10006-…`: `-1` one photo, `0` stop, `5…300` interval (stock firmware: fixed 30 s) |
| Battery | `0x180F` / `0x2A19`, percent |
| Camera | 640x480 JPEG, quality 25, mounted upside down (orientation byte 2, undone by Basira) |

Because the stock interval mode is fixed at 30 s, Basira asks for **one photo at a time** and
asks again as soon as the last piece arrives.

## Honest limits (read before the demo)

* **Frame rate is set by Bluetooth, not by the camera.** One photo is ~100+ pieces of 200 bytes.
  Expect roughly 1 photo/s or less, against ~7/s from the CSI camera. **Not measured yet.**
* **Every frame is old by its transfer time.** Basira stamps a frame with the arrival time of its
  first piece, so the stale-frame rule sees the delay. With the default
  `BASIRA_MAX_FRAME_AGE=1.0`, photos that take longer than 1 s give **no alerts** (by design:
  a warning about where someone *was* is unsafe). Raising the limit is a deliberate safety
  trade-off: write down the value and why.
* **One Bluetooth central at a time:** unpair the glasses from the Omi phone app.
* **Pi radio is shared** with the Bluetooth headset (A2DP audio). Listen for audio drop-outs
  while photos stream.
* Battery: the glasses report it; drain while streaming continuously is unmeasured.
* Not built yet: Omi microphone for voice commands (Opus over BLE), Omi button.

## First test on the Pi (user-run)

```bash
# 1. Bluetooth library (NOT in the pinned lock files: a manual change to the venv; note the version.
#    Installed 2026-12-05: bleak 3.1.0, dbus-fast 5.2.0)
~/basira/venv/bin/pip install bleak
~/basira/venv/bin/pip show bleak | head -2

# 2. Free the glasses: close/unpair the Omi phone app. Stop Basira if it is running.
sudo systemctl stop basira

# 3. Find the glasses (needs a release that contains camera/omi.py)
cd ~/basira/app
export BASIRA_PROFILE=pi BASIRA_RUNTIME_DIR=~/basira/data BASIRA_MODELS_DIR=~/basira/models PYTHONPATH=src
~/basira/venv/bin/python -m basira.tools.omi_check --scan

# 4. Receive 10 photos, measure, save the last one (check it is upright)
~/basira/venv/bin/python -m basira.tools.omi_check --photos 10 --save /tmp/omi_last.jpg
```

Paste the output: it gives transfer time per photo, photos per second, battery, and how many
photos were too old for alerts.

## Switching the service to Omi (after the check passes)

```bash
cp -p ~/basira/.env ~/basira/.env.bak_before_omi
cat >> ~/basira/.env <<'END'
BASIRA_CAMERA_BACKEND=omi
BASIRA_OMI_ADDRESS=<address from --scan>
END
sudo systemctl restart basira
curl -s http://127.0.0.1:8000/status   # camera.link: device, battery, photos_per_second, last_transfer_ms
```

Rollback: `cp -p ~/basira/.env.bak_before_omi ~/basira/.env && sudo systemctl restart basira`.

If the service cannot reach Bluetooth (D-Bus "not authorized"), the service user may need the
`bluetooth` group: `sudo usermod -aG bluetooth <service user>`, then restart. Not yet seen; check first.

Distance in metres is computed from the IMX708 lens data. With Omi frames that lens data does not
apply, so metres are not available from Omi photos (direction alerts only).
