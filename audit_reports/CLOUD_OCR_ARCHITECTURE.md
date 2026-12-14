# BASIRA: cloud text reading (three photographs → phone → OpenAI) — architecture and security

Date: 2026-12-14 · Branch `basira-mobile-ocr` (worktree `C:\Users\Mohanad sherif\dev\basira-mobile-ocr`).
This replaces the native on-device OCR design of commits `54c8b16`–`2732c68`, which remain in git
history. **Nothing here has run on the Raspberry Pi, a physical phone, or the real OpenAI API.**

## 1. What changed, and what was kept

Audit of the previous branch:

| Previous component | Decision | Why |
|---|---|---|
| `perception/ocr_jobs.py`: job state machine, claim tokens, lapse, deadline, idempotent result, `on_finished` exactly once | **Kept**, extended to N images | It already did what the brief asks: claim, timeouts, cancellation, duplicate and expired results refused, image deleted on every end |
| Controller → speech path (`_on_ocr_finished`, `read_aloud` priority 2.5, spoken budget, repeat) | **Kept** | Hazard warnings already preempt it (`test_danger_interrupts_ocr_narration_which_then_resumes`) |
| Voice assistant integration (wait = job deadline + 5 s, cancel cancels the job) | **Kept**; only the mode name changed | |
| Picamera2 autofocus scan (bounded), still mode, rotation transform | **Kept**; one-still capture → one burst | |
| Pi API routes, bearer token, private-network rule, claim header, `no-store` JPEG | **Kept**, plus `/images` and `/images/<n>` | |
| App worker (long poll, claim, submit retry rules, busy-loop guard), Read Text flow, panel | **Kept**, provider part replaced | |
| Native module `mobile/modules/basira-ocr` (Kotlin ML Kit, Swift Vision), `ocrProviders.js` | **Removed** from the tree (in git history) | Needed a development build, Android NDK, no Arabic on Android ML Kit |
| On-device provider choice / benchmarking UI | **Removed** from the active interface | |
| EasyOCR on the Pi (`pi_easyocr`) | **Kept as a separate legacy provider** | It never runs in `mobile_cloud` mode, not even as a fallback (`NeverOcr` in every cloud test) |

Unrelated native configuration was left as is: `app.json` bundle id and package, `expo-secure-store`,
and the cleartext setting the Pi connection needs.

## 2. Flow

```mermaid
sequenceDiagram
    participant U as User
    participant VA as Vosk voice assistant
    participant C as Controller (Pi)
    participant Cam as IMX708 (Picamera2)
    participant J as OcrJobManager (Pi, memory)
    participant Ph as Phone app worker (foreground)
    participant B as Cloud OCR backend (HTTPS)
    participant O as OpenAI Responses API
    participant V as Piper
    U->>VA: "Read this text"
    VA->>C: request_read(english=True, origin=voice)
    alt no phone polling / cloud reading off in app
        C->>V: "The phone is not connected…" / "Cloud reading is turned off…"
    else phone ready
        C->>J: create job (capturing)
        C->>V: "Reading"
        C->>Cam: capture_burst(3, 0.5 s): AF scan, ONE switch to still mode, 3 requests, ONE switch back
        C->>J: attach 3 JPEGs (pending) + per-photo quality
        Ph->>J: long poll → claim (claim token)
        Ph->>J: GET /images, GET /images/0..2 (raw JPEG, claim token)
        Ph->>B: POST /api/v1/ocr multipart (3 JPEGs, phone token)
        B->>O: ONE responses.create: instruction + 3 input_image, strict JSON schema, store=false, no tools
        O-->>B: {status, lines, uncertain}
        B-->>Ph: validated result + measured ms + tokens
        Ph->>J: POST /result (claim token) → job ends, photos deleted
        J->>C: on_finished (exactly once)
        C->>V: each line in its script's voice (Arabic/English); "Some text could not be read clearly" if uncertain
    end
```

Job states: `capturing → pending → claimed → processing → completed | no_text | failed | cancelled | expired`.
How the model's statuses land: `partial` becomes completed with `uncertain` set; `unreadable` and
`inconsistent_images` become failed, with that status as the error code.

## 3. Capture: three fresh photographs

`Picamera2Camera.capture_burst(count, interval)` (`camera/sources.py`):

1. Runs one autofocus scan in video mode (`AfMode=1`, `AfTrigger`), bounded by
   `BASIRA_OCR_AUTOFOCUS_TIMEOUT` (1.5 s). Live video keeps flowing during the scan.
2. Switches **once** to a still configuration: 2304×1296 RGB888, the same 180° `Transform`,
   `queue=False`, `buffer_count=2`, and the found `LensPosition` held with `AfMode=0`, so all
   three photographs share one focus.
3. Takes `count` `capture_request()` calls, `interval` apart. With `queue=False` Picamera2 returns
   only frames completed after the call, and `SensorTimestamp` must strictly increase; a repeated
   frame raises.
4. Switches **once** back to the stored video configuration and restores `AfMode=2`, in a
   `finally`. If that switch fails, `_reopen_needed` makes the reader thread reopen the camera
   rather than run detection on still-mode frames.

**Hazard coverage is interrupted** from step 2 to the end of step 4: the reader thread waits on
`_device_lock`. The pause is measured on every burst (`still_interruptions_ms`, shown in
`GET /diagnostics` under `ocr.still_capture_pauses_ms`). It is bounded:

- the burst stops taking photographs past `BASIRA_OCR_CAPTURE_TIMEOUT`;
- the configuration check rejects `(count − 1) × interval > 2 s`;
- the default is 3 × 500 ms ≈ 1 s plus two mode switches.

Whether it stays under `BASIRA_CAMERA_STALL_SECONDS` (3 s, the "camera lost" warning) is
**unmeasured**; `scripts/deploy/capture_ocr_burst.py` measures it on the Pi. No stale frame
produces an alert: frames older than `BASIRA_MAX_FRAME_AGE` are already ignored.

Uninterrupted stills (a second high-resolution stream in the video configuration) were considered
and **not** done: that would change the validated live-detection configuration (ISP load, frame
rate) for an on-demand feature.

Quality (`ocr_capture.assess_burst`) is diagnostic only:

- It records brightness, contrast, clipping and Laplacian sharpness for each photograph,
  duplicate detection (64-px thumbnails), and the hints shared by all three.
- No photograph is dropped for being less sharp than another; the model compares them.
- Only if **all** photographs are nearly black, white or blank does the job fail at once
  (`images_unusable` → "The photographs are unclear. Please try again"), without contacting the cloud.

## 4. Security and privacy

| Requirement | How |
|---|---|
| Authenticated local API | Unchanged bearer token, private-network clients only. `/images` and `/images/<n>` also need the current **claim token** (`X-Basira-Claim`), constant-time compared |
| Authorised job access | One claimer at a time; a lapsed or replaced claim gets 409; finished jobs 410; ids are `^[a-f0-9]{16}$`, the image index is `^[0-9]$` |
| Authenticated HTTPS backend | A per-phone bearer token; the server stores only its SHA-256 (revocable). The app refuses non-HTTPS addresses except loopback |
| Server-side OpenAI credentials | `OPENAI_API_KEY` exists only in the backend's environment. Not in the app, not on the Pi, not in `EXPO_PUBLIC_*`, not in git (`.env` is ignored; `build_release.py` scans for secrets) |
| No permanent image storage | Pi: bytes in memory, dropped at every job end, and a restart forgets them. Phone: `Uint8Array` in memory, released after the request. Backend: multipart kept in memory (no spool file), references cleared in `finally` |
| Limited size and frequency | Pi: one job at a time, 6 per minute, 3 MiB per image. Backend: 3 images, 4 MiB each, 4096 px, `Content-Length` checked before the body is read, 6 per minute and 300 per day per token |
| Bounded retries | OpenAI SDK `max_retries=0`. The phone does not retry the cloud call, and retries the result post to the glasses at most 3 times with the same body (idempotent). Deadlines: OpenAI 25 s < phone 30 s < claim 40 s < job 45 s < voice 50 s |
| Duplicate request protection | Glasses: one claim, and an identical result is answered as duplicate (a different one gets 409). Backend: one reading per `job_id` per token for 10 minutes; a failed attempt may be retried |
| Expired-result rejection | A result after cancel or deadline → 409, never spoken (`test_a_result_after_the_deadline_is_refused_and_not_spoken`) |
| No logging of content | Backend logs status, counts, ms and tokens only (`test_nothing_sensitive_is_logged`). The Pi logs the job id, state and line count, not the text |
| OCR text never executes | Text is NFC-normalised, with control, bidi-override and private-use characters removed, and only spoken (Piper via stdin) and shown. It never reaches the Vosk intent parser, SOS or settings (`test_hostile_text_is_cleaned_and_never_obeyed`). The model is told that text in the photographs is data, and has no tools |
| Explicit consent | Off by default. The phone's "Cloud reading" switch needs an address and a token, and the settings of the older app version load as **off**. The privacy notice is shown with the switch. The glasses side opts in with `BASIRA_OCR_PROVIDER=mobile_cloud` |
| Only on request | The burst is taken only by `request_read` (button, app, voice); no frame is uploaded otherwise. No phone ready → no photograph is taken (`test_unavailable_phone_is_announced_and_nothing_is_captured`) |

OpenAI's data handling (developers.openai.com, read 2026-12-14):

- `store=False` keeps no Responses application state.
- Abuse-monitoring logs are kept for up to 30 days anyway.
- Images flagged by the CSAM scan are kept for review.
- API data is not used for training by default.
- Zero Data Retention needs OpenAI's approval; it is not in place.

**Deleting local photographs does not delete provider-side data.** The app's privacy text says this.

## 5. Safety

- Hazard warnings keep priority. OCR lines use the `reading` priority (2.5), so danger (0) and
  high (1) interrupt them and the line resumes afterwards. The status phrases use `medium`. No new
  speech path was added.
- The inference loop never waits on the phone or the cloud. Capture runs on the single on-demand
  worker, and everything after `attach_images` is asynchronous; the controller returns at once.
  The only effect on detection is the measured burst pause (section 3).
- There is no EasyOCR fallback, and failures are spoken plainly:

  | Condition | Code | What the user hears |
  |---|---|---|
  | phone not polling | — | "The phone is not connected. Open the Basira app on your phone" |
  | cloud reading off in the app | — | "Cloud reading is turned off in the Basira app" |
  | no internet on the phone | `no_internet` | "Internet connection is unavailable. Cloud reading is unavailable" |
  | backend or OpenAI down, OpenAI key invalid | `cloud_unavailable` | "Cloud reading is unavailable right now…" |
  | any timeout | `backend_timeout`, `timeout`, `worker_timeout` | "The reading request timed out" |
  | blurred photographs | `unreadable` | "The photographs are unclear. Please try again" |
  | photographs of different things | `inconsistent_images` | "The photographs did not show the same text…" |
  | anything else | — | "I could not read the text. Please try again" |

  Arabic versions exist for every phrase.
- Unchanged: metric distance stays disabled, SOS stays in dry run in all tests, and unvalidated
  features stay off. The Full profile still defaults to `pi_easyocr`, and `mobile_cloud` is opt-in.

## 6. Background execution

Not supported, and the app does not claim it. The worker runs while the app is in the foreground
(`AppState` active) and connected. Locked phone or app in the background:

- no polls → after 20 s the glasses say "The phone is not connected…" at once;
- mid-job → the claim lapses (40 s) or the job deadline (45 s) ends it with "The reading request timed out".
