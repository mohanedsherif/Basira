# BASIRA — Mobile OCR API Contract (cloud reading, three photographs)

Updated 2026-12-14 for `BASIRA_OCR_PROVIDER=mobile_cloud`. The phone fetches all photographs of a
job and sends them to the BASIRA cloud OCR backend (`cloud/ocr_backend/README.md`).

Server: `src/basira/api/server.py` (Raspberry Pi, port 8765, plain HTTP on the private network).
Every route below requires `Authorization: Bearer <BASIRA_API_TOKEN>` (the token the phone gets by
pairing) and is served only to private, loopback or link-local clients. Picture and result calls
also require the **claim token** issued to one worker per claim.

Errors: `{"error": "<plain text>", "code": "<stable code>"}` with the HTTP status below.

## Routes

| Method & path | Body / headers | Success | Errors |
|---|---|---|---|
| `GET /ocr/capabilities` | — | `{mode, allow_cloud, worker_online, worker_presence: ready\|disabled\|none, workers[], languages_online[], job_timeout_s, claim_seconds, max_image_bytes, capture_count}` | 401 |
| `POST /ocr/request` | `{"english": bool = false, "language": "en"\|"ar"\|null}` | `{accepted, mode, job, result}`; `result` is the spoken refusal when not accepted | 400 bad field, 401 |
| `POST /ocr/cancel` | — | `{cancelled: bool}` | 401 |
| `GET /ocr/jobs` | — | `{active: [job], recent: [job]}` (text only, never images) | 401 |
| `GET /ocr/jobs/<id>` | — | `job` (active, or finished record) | 404 `not_found`, 401 |
| `POST /ocr/jobs/<id>/cancel` | — | `{cancelled, job}` | 404, 401 |
| `POST /ocr/jobs/<id>/speak` | — | `{speaking: true}`: repeat a finished reading (explicit user request) | 409 `not_repeatable`, 401 |
| `POST /ocr/worker/poll` | `{"worker_id", "providers": [{id, languages, offline, available}], "platform", "app_version", "wait_s": 0..20}` | `{jobs: [job], mode, allow_cloud}` after at most `wait_s` (long poll) | 400 bad worker_id, 401 |
| `POST /ocr/jobs/<id>/claim` | `{"worker_id"}` | `{claim_token, claim_expires_in, job}` | 409 `not_claimable` (taken, not pending, no attempts), 404, 400, 401 |
| `GET /ocr/jobs/<id>/images` | header `X-Basira-Claim: <claim_token>` | `{images: [{index, bytes, width, height, captured_at, sensor_timestamp, content_type}]}` | 409 `stale_claim` / `not_claimed`, 410 `finished`, 404, 401 |
| `GET /ocr/jobs/<id>/images/<n>` | header `X-Basira-Claim: <claim_token>` | **raw `image/jpeg`** of photograph n (0-based), `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`; the first download moves the job to `processing` | 404 bad index, 409 `stale_claim` / `not_claimed`, 410 `finished`, 401 |
| `GET /ocr/jobs/<id>/image` | as above | photograph 0 (older apps) | as above |
| `POST /ocr/jobs/<id>/result` | `{"claim_token", "status", "provider", "lines", "uncertain", "processing_ms", "timings_ms", "error_code", "error"}` | `{accepted, duplicate, job}` | 400 malformed, 409 `stale_claim` / `conflicting_result`, 413 > 64 KiB, 401 |

`<id>` is 16 lowercase hex characters; anything else is 404 before any lookup (no path is ever
built from it). There is no filesystem access: the JPEG is a byte string in memory.

## Job object

```json
{
  "id": "4f30efe63962d4ee",
  "state": "completed",
  "origin": "voice",
  "provider": "mlkit_latin",
  "created_at": 1765685000.1,
  "captured_at": 1765685001.0,
  "expires_in": 0.0,
  "attempts": 1,
  "max_attempts": 2,
  "language_hint": "en",
  "cloud_allowed": false,
  "image": null,
  "lines": [{"text": "Welcome to Basira", "language": "en", "confidence": null}],
  "text": "Welcome to Basira",
  "error_code": null,
  "error": null,
  "timings_ms": {"capture": 640, "queue": 35, "processing": 850, "phone_total": 1120, "total": 1810},
  "quality": {"brightness": 142.3, "contrast": 51.0, "sharpness": 233.8, "hints": [], "thresholds": "provisional"},
  "worker": "android-k3j9x0qa"
}
```

`state` ∈ `capturing, pending, claimed, processing, completed, no_text, failed, cancelled,
expired`. While the job is claimable, `image` is `{bytes, width, height, content_type}`; it is
`null` once the job ends (the picture is deleted). `capture` (autofocus outcome, lens position,
exposure, mode-switch pause) is included for the app, but not in worker views.

## Result body (phone → glasses)

```json
{
  "claim_token": "…",
  "status": "completed",
  "provider": "mlkit_latin",
  "processing_ms": 850,
  "lines": [{"text": "Welcome to Basira", "language": "en", "confidence": null}]
}
```

Validation (`perception/ocr_jobs.py::parse_result`):
* `status`: `completed`, `no_text` or `failed`. `completed` with no usable line becomes `no_text`.
* `provider` and `error_code`: `[a-z][a-z0-9_]{0,39}`. `failed` requires an `error_code`.
* `confidence`: `null` or a number in 0..1 (booleans are refused). **It is never invented**: a
  provider that gives no confidence sends `null`.
* At most 200 lines, 1000 characters per line, 8000 in total. Text is NFC-normalised;
  control characters, surrogates, private-use and bidi override/isolate characters are removed
  (ZWJ/ZWNJ are kept for Arabic). Each line's `language` is recomputed from its script (more
  Arabic letters than Latin → `ar`), and that decides the voice it is read with.

Phone failure codes the glasses understand: `unsupported_language`, `provider_unavailable`,
`provider_error`, `timeout`, `network`, `image_decode_failed`, `malformed_response`. Any other
valid code is accepted and spoken as a generic failure.

## Rules

* **One job at a time.** A second request while one is active is refused ("Text reading is
  already in progress"). At most `BASIRA_OCR_MAX_REQUESTS_PER_MINUTE` (6) per minute.
* **One claimer.** Claiming is atomic: of 20 simultaneous claims exactly one wins
  (`test_concurrent_claims_have_exactly_one_winner`).
* **Claim lapse.** After `BASIRA_OCR_CLAIM_SECONDS` (15) without a result, the job returns to
  `pending` for another attempt (up to `BASIRA_OCR_MAX_ATTEMPTS` = 2), then fails `worker_timeout`.
  A lapsed token can no longer fetch the picture or post a result.
* **Idempotent result.** The identical body with the same claim token returns
  `{"duplicate": true}` and changes nothing; a different body is refused with 409
  `conflicting_result`. The glasses speak a job exactly once.
* **Deadline.** `BASIRA_OCR_JOB_TIMEOUT` (25 s) from request to result; then `expired`, and the
  user hears "The phone did not finish reading in time".
* **Worker presence.** A phone counts as online if it polled within
  `BASIRA_OCR_WORKER_STALE_SECONDS` (20) and announced at least one available provider. Without one,
  a request is refused at once with a spoken reason.
* **Recognised text is data.** It is spoken through Piper (fed on stdin) and shown in the app.
  It is never parsed as a command and cannot trigger SOS, settings, API calls or shell commands
  (`test_recognised_text_never_triggers_sos_or_settings`).
* **Restart.** Jobs and pictures live in memory only; a restart forgets them (404 afterwards).
  A phone holding a claim gets 404/409 and drops the job.

## Result statuses (phone → glasses)

| `status` sent | Job ends as | Spoken |
|---|---|---|
| `completed` | `completed` (`no_text` if no usable line) | the lines, each in its script's Piper voice |
| `partial` | `completed`, `uncertain: true` | "Some text could not be read clearly", then the lines; `[?]` is read as "unclear word" |
| `no_text` | `no_text` | "No readable text found" (+ a quality hint shared by all photographs) |
| `unreadable` | `failed`, code `unreadable` | "The photographs are unclear. Please try again" |
| `inconsistent_images` | `failed`, code `inconsistent_images` | "The photographs did not show the same text…" |
| `failed` + `error_code` | `failed` | `no_internet`, `cloud_unavailable`, `backend_timeout`, `rate_limited`, `cloud_disabled` have their own phrase; so do the connectivity codes `glasses_unreachable` and `wifi_lost` ("The phone lost its connection to the glasses…") and `cloud_upload_failed` ("Sending the photographs to the reading service failed…"); anything else "I could not read the text. Please try again" |
| `timings_ms` | stage measures | `claim`, `list`, `download`, `image_max`, `image_retries` (a count), `upload`, `cloud`, `model`, `probe`; others are ignored. The glasses add `send_max`, `send_failures` and `phone_gap_max` themselves |

`timings_ms` may carry `download`, `upload`, `cloud`, `model` (integers, 0..600000 ms); unknown keys
are ignored. `uncertain` must be a boolean. A job also records `capture` (Pi burst), `queue`,
`phone_total` and `total`.

## Cloud service contract

See `cloud/ocr_backend/README.md` (`POST /api/v1/ocr`, multipart, phone bearer token).
