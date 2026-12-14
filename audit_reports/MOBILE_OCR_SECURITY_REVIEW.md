# BASIRA — Mobile OCR Security and Privacy Review

> **Superseded (2026-12-14):** the native on-device OCR described here (ML Kit / Apple Vision) was replaced by
> cloud reading through the phone. See `CLOUD_OCR_ARCHITECTURE.md`, `CLOUD_OCR_DEPLOYMENT_GUIDE.md` and
> `CLOUD_OCR_TEST_RESULTS.md`. Kept for the record; the job system it describes is still the base.

Scope: the OCR job system on the glasses, the `/ocr/*` API routes, the mobile worker, the native
module and the optional cloud path (branch `basira-mobile-ocr`). Reviewed by reading the code
and by the automated tests named below. No penetration test against a real network was done.

## Threat model

Assets: camera pictures (may show documents, faces, homes), recognised text, the API token,
the cloud-service token, and the integrity of what is spoken to a visually impaired user.
Actors: other devices on the same Wi-Fi; a second paired phone; a malicious or buggy OCR
provider/service; text in the scene crafted to look like a command.

## Controls

| Requirement | Implementation | Evidence |
|---|---|---|
| Existing pairing and API auth preserved | All `/ocr/*` routes go through the same `_authorised()` bearer check and private-network filter; nothing was relaxed. The CORS header allow-list is unchanged (the web build runs no worker). | `test_every_ocr_route_needs_the_api_token` (10 routes × 2 bad tokens), existing `test_api.py` suite |
| Only the claim holder sees the picture | `GET /ocr/jobs/<id>/image` needs the claim token (24 random bytes, `secrets.token_urlsafe`, constant-time compare). One claim at a time; a lapsed claim's token stops working. | `test_only_the_claim_holder_gets_the_image_or_posts_a_result`, `test_ids_and_claims_are_validated` |
| No path traversal / arbitrary files | Job ids must match `^[a-f0-9]{16}$` before lookup; the picture is a byte string in memory. No route touches the filesystem. | `test_ids_and_claims_are_validated` (`..%2F..%2Fetc`) |
| Replay / duplicate / stale results | Results bound to the current claim token; identical retry = no-op duplicate; different body = 409; results after cancel, expiry or claim lapse = 409. | `test_repeated_result_is_idempotent_and_spoken_once`, `test_lapsed_claim_is_retried_then_fails`, `test_cancel_…_refuses_a_late_result` |
| Payload validation, size limits | 64 KiB request bodies (existing); result schema checked field by field; ≤ 200 lines, ≤ 1000 chars/line, ≤ 8000 chars; image ≤ `BASIRA_OCR_MAX_IMAGE_BYTES` (3 MiB) on the glasses and ≤ 8 MiB accepted by the phone; content type must be `image/jpeg`. | `test_malformed_results_are_rejected…` (12 cases), 413 test, mobile `image that is not a JPEG, or too large, is refused` |
| Rate limiting | One active job; ≤ 6 requests/min; long poll ≤ 20 s; ≤ 8 remembered workers. | `test_one_job_at_a_time_and_rate_limit` |
| Safe Unicode | NFC; control, surrogate, private-use and bidi override/isolate characters stripped (prevents text that displays differently from what is spoken). | `test_arabic_mixed_and_hostile_unicode` |
| Text is never a command | Recognised text only reaches `voice.read_aloud` (Piper via stdin) and the app display. The intent classifier is never run on it. | `test_recognised_text_never_triggers_sos_or_settings` |
| No default image retention | JPEG in RAM only, deleted on every terminal state and on restart; served with `Cache-Control: no-store`; the phone keeps it in a local variable only and drops it after the provider returns. **No temporary files exist**, so there is nothing to clean up. | `test_full_lifecycle_and_image_is_dropped_at_the_end`, OCR contract (`job.image === null`, 409/410 after end) |
| No sensitive logging | Logs carry job id, state, line count and timings; never the text, the picture, or either token. The `/ocr` routes reuse the server's silent `log_message`. | code review (`controller._on_ocr_finished`, `server.py`) |
| Cloud only with explicit consent | Requires **both** `BASIRA_OCR_ALLOW_CLOUD=true` on the glasses (default false) **and** the app's "Allow cloud reading" (default off; only possible with mode ≠ offline-only and a configured HTTPS service). The worker does not even announce a cloud provider to glasses that disallow it. | mobile: `cloud is never called without consent…`, `cloud is not announced…`, `cloud consent only counts…`; Pi: `test_cloud_is_off_unless_the_glasses_allow_it` |
| No cloud secrets in the app | No Google credential, service-account JSON or API key exists anywhere. The app holds a user-entered service address (HTTPS only) and a per-user token in the Android Keystore / iOS Keychain (`expo-secure-store`), stored apart from the settings. | `cloud provider exists only with an HTTPS address and a token`, settings round-trip test |
| No hardcoded tokens, no committed secrets | None added; the release builder's secret scan still runs on staged files. | code review, `test_deployment.py` |

## Remaining risks (accepted or open)

1. **Plain HTTP on the LAN.** Unchanged from before: anyone who can sniff the Wi-Fi can read the
   bearer token, and now also OCR pictures and recognised text. Mitigation stays as documented:
   use a home network or the phone's own hotspot, never public Wi-Fi, never port-forward.
   TLS on the Pi API is the proper fix and is out of scope here.
2. **One shared API token.** Every paired phone has the same token, so a second paired phone
   can claim jobs. The claim token limits each job to one phone, but cannot tell the user's
   phone from another paired one. Per-device tokens would fix this and need a pairing redesign.
3. **Android cleartext.** The app already sets `usesCleartextTraffic: true` for the LAN API;
   the cloud provider refuses non-HTTPS addresses in code.
4. **Cloud service not implemented.** Its authentication, logging and retention are the
   operator's responsibility and are unreviewed. Keep cloud off until such a service exists and
   has been reviewed.
5. **Phone memory.** The JPEG and its base64 copy sit in JavaScript memory until garbage
   collection. They are never persisted, but the exact moment of release is not observable.
6. **Quality hints.** Their thresholds are provisional. They only add advice after a no-text
   result and never block a reading, so they have no security impact.
