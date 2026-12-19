# Cloud OCR connectivity: investigation and diagnostics

Branch `basira-ocr-connectivity` (from 6ae4e76). Release 1408d1b is unchanged and not rebuilt.
All measurements are from a PC simulation (fake CSI camera, real BASIRA glasses code, the real phone
app modules under Node, a mock OCR service, a TCP link shaper). No paid reading was used, and nothing
here has run on the Raspberry Pi or a real phone.

## Reported symptoms (1408d1b + APK 1408d1b)

- One reading with three images succeeded; later readings failed with `images_unusable` or
  `no_internet` after about 38 s.
- During those readings the app lost the glasses and showed "Searching the network".
- Railway health and status return 200 from PC and phone; the Pi keeps detecting at 7.3 FPS, the
  camera recovers in about 1.3 s, no throttling.

## Root cause

**No code regression between 5c3664a/bde2700 and 1408d1b was found or reproduced.** On the same
simulated links both versions behave identically (W1–W3, P1 below). The failures appear exactly when
the phone's network path breaks during a reading:

- `images_unusable` on the phone path did **not** mean unclear photographs. It was the code the phone
  sent whenever it could not *download* the photographs from the glasses, and the glasses then said
  "The photographs are unclear". With a silent link each photograph is tried 3 times with a 10 s
  deadline, so claim + list + 3 attempts ≈ 31–38 s: the reported 38 s.
- `no_internet` meant only that the request to the service got no answer twice. It said nothing about
  which link failed.
- "Searching the network" starts after three failed status rounds (about 6 s without the glasses).
  It is a symptom of the same link loss, not a cause: discovery traffic is bounded and was measured.

So the 38 s failures, together with "Searching the network", mean the **phone ↔ Pi Wi-Fi link went
silent for about 30 s or more during the reading**. The simulation reproduces that pattern exactly
(O5-old). What silenced the link on the real hardware is not known yet. Likely candidates, none
confirmed:

- Pi Wi-Fi power saving, or a Wi-Fi dropout during still capture;
- the phone's Wi-Fi switching networks or power saving;
- router or hotspot behaviour.

The hardware checks below are designed to tell these apart.

A second, real weakness was found: after a link drop the old phone tried to deliver its result
only 3 times in about 1 s. The result was lost, the job stayed open until it timed out, and the next
reading was refused as busy (O1-old, O2-old).

## What changed (proposed fix, uncommitted)

### Phone app (mobile/src)

**api.js**
- Every failed request now carries `kind`: `timeout`, `network`, `cancelled`, `malformed` or `http`.
- A picture whose body stops part-way is a `network` failure.

**ocr.js**
- A photograph download that failed because the glasses could not be reached is reported as
  **`glasses_unreachable`**. `images_unusable` is kept for pictures the glasses answered but that
  cannot be used.
- After a cloud request with no answer, the phone checks the glasses (`/health`) and the service's
  free status page at the same time (about 4 s at most), then names the failure:

  | Glasses | Service status page | Reported code |
  |---|---|---|
  | unreachable | unreachable | **`wifi_lost`**: the phone's own network went away |
  | reachable | unreachable | `no_internet`: real internet outage |
  | any | reachable | **`cloud_upload_failed`**, or `backend_timeout` when the service was just slow |

  A service that answered with an error (5xx, 429, …) is passed on unchanged and not probed.
- The result is retried for up to 12 s, with pauses of up to 2 s, so a short Wi-Fi gap no longer
  loses a finished reading.
- Stage timings are sent: `claim`, `list`, `download`, `image_max`, `image_retries` (a count),
  `cloud`, `probe`.
- Device log lines (`adb logcat ReactNativeJS`, tag `[basira ocr]`) record each image's bytes, time,
  attempt and failure kind, and each probe result. They never contain images, tokens or text.
- The new codes have English and Arabic messages.

**cloudOcr.js**
- A request with no answer records its phase, number of attempts, elapsed time and upload size.
- New `probeService()` reads only `GET /api/v1/status`, which never calls OpenAI.
- New `classifyCloudFailure()`.

### Glasses (src/basira)

- **New spoken phrases:**
  - `glasses_unreachable` and `wifi_lost`: "The phone lost its connection to the glasses. Check the
    Wi-Fi and try again".
  - `cloud_upload_failed`: "Sending the photographs to the reading service failed. Please try again".
- The new phone timings are accepted. Unknown keys are still ignored.
- Each photograph written to the phone is recorded (time, bytes, ok) as `send_max` and
  `send_failures`. Images and text are not kept.
- `phone_gap_max` is the longest silence from the phone between the photographs being ready and the
  job ending. It is measured on the Pi, so a Wi-Fi drop shows up even if the phone never manages to
  report it.
- The `[OCR] Job` log line now lists the stages, for example
  `[OCR] Job … failed (glasses_unreachable), … [capture=3114 claim=90 download=3004 phone_gap_max=12110]`.

### Not changed

- Camera code and still-capture recovery.
- Detector and face recognition.
- Pairing, tokens and discovery.
- Polling intervals and timeouts.
- Privacy: photographs are still held in memory only and dropped when the reading ends.
- The OCR backend on Railway.

## Evidence

### No regression: old vs new releases on the same links (earlier runs)

About 2 MB of photographs per reading, 3 readings each, comparing Pi 5c3664a + app bde2700 with
Pi 1408d1b + app 1408d1b.

| Link | Old | 1408d1b |
|---|---|---|
| W1: 700 KB/s, 25 ms | 3/3 completed, about 15 s | identical |
| W2: 250 KB/s, 40 ms | 3/3 completed, about 20 s | identical |
| W3: 1.5 MB/s, 4 s stall every 20 s | 3/3 completed, 2 poll failures, no search | identical |
| P1: W1 with the live preview open | 3/3 completed | identical |

### Outage at a chosen reading stage: 1408d1b vs this branch

Links: 700 KB/s; 25 ms to the glasses and 40 ms to the cloud; the mock service answers in 3 s.
2 readings per run.

| Scenario | 1408d1b result | New result |
|---|---|---|
| O1: phone ↔ glasses link refused for 8 s while downloading | phone's result lost; job hangs; next reading refused as busy; "Searching the network" | `glasses_unreachable` delivered after the gap; next reading completed |
| O2: phone loses both links for 8 s while sending | result lost; next reading refused | **`wifi_lost`** delivered after the gap; next reading completed |
| O3: upload connection reset, status page fine | `no_internet` (wrong) | **`cloud_upload_failed`** |
| O4: internet down for 20 s, glasses fine | `no_internet` | `no_internet` (glasses ok, service unreachable) |
| O5: glasses link silent for 12 s while downloading | `images_unusable`, spoken "photographs are unclear", plus "Searching the network": **the reported symptom** | `glasses_unreachable`, `phone_gap_max=12110` |

- **Detection:** 6.2–6.7 FPS in every run, old and new, with no inference failures and camera at
  30 FPS.
- **Face recognition:** the enrolled face stayed named; no names were missed.

### Tests

- **Python:** test_mobile_ocr.py 80 passed, including:
  - every connectivity code mapped to its phrase;
  - both languages for the new phrases;
  - timings accepted and unknown keys ignored;
  - send and silence measures;
  - no silence figure for local jobs;
  - the stage-timing log line through the real API.

  The full suite: 1351 passed, 5 skipped, 0 failed. Mobile: 200 of 200.
- **Mobile:** 196 tests, including:
  - failure kinds;
  - classification table;
  - one probe per reading without an answer, and none after an error answer;
  - stage timings are numbers only;
  - result retried through a Wi-Fi gap, then given up within a bounded time;
  - the probe uses only the status URL;
  - Arabic texts.

  Tests never touch the real internet.

## Safety checks before commit

**Result retries can't cause duplicate speech**
- The phone resends a byte-identical body with the same claim token.
- The glasses accept it once and answer the retries from history as duplicates.
- A job ends, and is spoken, exactly once (`OcrJobManager._finish`).
- Tests: `test_a_retried_result_is_spoken_once…`, and the mobile test "byte-identical".

**Result retries can't cause duplicate paid requests**
- Result retries go only to the glasses, never to the reading service. Test: "the paid cloud request
  is made once".
- The service's own retry happens once, only when no answer arrived at all, and carries the job id.
  The backend (`JobGuard`) reads each job id at most once in 10 minutes. This covers a phone that
  claims the same job again after its claim lapsed.
- The probes use only `GET /api/v1/status`, which never calls OpenAI.

**No stuck jobs**
- The result window is 12 s. The glasses' claim (40 s) and job deadline (45 s) still apply.
- A claim that lapses during the window ends the job once as `worker_timeout`, and the next reading
  can start.
- A late result is refused (409), not spoken. Test: `test_a_claim_that_lapses…`.

**Image release on cancellation and timeouts**
- On the glasses, cancel, expiry, lapse and every result all go through `_finish`, which drops the
  photographs. Only times and sizes are recorded about each photograph sent, and that record goes
  with the job. Test: `test_cancelled_and_expired_jobs_keep_no_photograph_or_send_record`.
- On the phone, the photographs are dropped before the probes run and again in `finally`. The
  probes carry no photographs (test).
- The upload body is a local buffer, gone when the request ends. The failure details keep only its
  size.

**Privacy of the diagnostics**
- The phone's log lines and failure bodies hold only:
  - job id;
  - codes;
  - fixed messages;
  - bytes, milliseconds and attempt counts.

  They never hold the phone token, claim token, photograph bytes or recognised text (tests).
- The glasses' `[OCR] Job` line holds the same kinds of values, with no text or token (test).
- Tokens travel only in headers, never in URLs.

## Limitations

- `send_max` measures how long the Pi's socket took to accept a photograph. The kernel buffers part
  of it, so on a fast link it reads 0 ms. A silent link shows up in `phone_gap_max` and the phone's
  `image_max`, not here.
- The probe runs after the failure, so a link that came back in those few seconds is classified by
  its state at probe time. A flapping link may be reported as `cloud_upload_failed` rather than
  `wifi_lost`.
- `wifi_lost` and `glasses_unreachable` reach the glasses only if the link comes back within the
  12 s result window. Otherwise the glasses still end with their own timeout (`worker_timeout`), and
  `phone_gap_max` in the log shows why.
- The cause of the link silence on the real hardware is not found yet. This branch makes it visible;
  it does not prevent it.
- The simulated link is a TCP proxy, not radio. Wi-Fi roaming, power saving and ARP behaviour are
  not modelled.

## Hardware checks (user-run, after validating 1408d1b)

1. On the Pi during a reading: `journalctl -u basira -f | grep -E "\[OCR\]|between processed"`. Note
   `phone_gap_max`, `image_max` and the failure code.
2. **Pi Wi-Fi power saving:** run `iw dev wlan0 get power_save`. If it is on, test once with
   `sudo iw dev wlan0 set power_save off`; this is temporary and lost on reboot.
3. **Pi Wi-Fi drops:** run `dmesg -T | grep -iE "brcmf|wlan0"` after a failure.
4. **Pi side of the link:** from the PC, run `ping -t <pi>` during three readings and look for gaps.
5. **Phone side of the link:**
   - `adb logcat -s ReactNativeJS | grep "basira ocr"` for image attempts and probe results;
   - in Android Wi-Fi settings, check that the phone stays on one network (no "switch to mobile data"
     or auto-switch).
6. Readings near the router and readings with the phone on mobile data plus a hotspot should give
   different codes (`glasses_unreachable` versus `no_internet`), and that tells which link is weak.
