# BASIRA cloud OCR: test results

Branch `basira-mobile-ocr`, 2026-12-14. Machine: Windows 11 development PC (repository venv, Python
3.13.7; backend venv `cloud/ocr_backend/.venv`; Node 22.19.0).

**Nothing in this file ran on the Raspberry Pi, on a phone, or against the real OpenAI API.** Every
OpenAI answer below came from a stand-in (`FakeOpenAI` / `CountingFakeOpenAI`). These numbers show
that the code does what it is written to do; they say nothing about real reading accuracy, latency
or cost.

## Summary

```
 Python regression (pytest, repo venv)   1048 pass / 4 fail / 4 skip   (368 s)
 Cloud backend (pytest, backend venv)      53 / 53
 Pi OCR tests (test_mobile_ocr + test_cloud_ocr)   103 / 103 (part of the regression above)
 Pi <-> phone worker <-> backend contract   2 / 2   (part of the regression above)
 Mobile (node:test, npm test)               81 / 81
 Android JS bundle (expo export)            OK, 604 modules
 Web bundle                                 OK
 Raspberry Pi hardware                      NOT RUN
 Real phone / Expo Go                       NOT RUN
 Real OpenAI request                        NOT RUN (no approved key or images)
```

The 4 Python failures are the known NCNN tests that Windows App Control blocks on this PC
(`test_exported_model_matches_pytorch[224/320/416]`, `test_thread_settings_survive_ultralytics_reset`).
They were failing before this work, for the same reason, and run on the Pi. No other test failed.

## What the tests cover

| File | Tests | Covers |
|------|------:|--------|
| `cloud/ocr_backend/tests/test_service.py` | 53 | Request shape sent to OpenAI (one request, all images, `store=False`, strict JSON schema, no tools, the prompt verbatim), schema strictness, every recognition status, malformed / refused / incomplete model output, OpenAI error mapping (timeout, unreachable, auth, rate limit, rejected), bearer auth, image count / type / size / dimensions / corrupt JPEG, body size, rate limits (minute and day), duplicate job ids, no text or token in logs, health check, uploads kept in memory |
| `tests/test_cloud_ocr.py` | 36 | Three distinct fresh photos, count and interval config, generic and CSI bursts (one switch to still mode and one back, lens held, 180° rotation, `queue=False`), repeated-frame refusal, failed restore forcing a camera reopen, bounded capture time, quality checks (all unusable → nothing sent), multi-image routes with claim tokens and index checks, duplicate and late results, cancel cleanup, every failure phrase in English and Arabic, per-line voice by language, uncertain notice, hostile text never triggering SOS or commands, cloud off / phone missing / timeout, repeat, EasyOCR never run in the cloud flow, timing validation, token never in responses |
| `tests/test_mobile_ocr.py` | 67 | The job system from the earlier work, updated for `mobile_cloud` |
| `tests/test_mobile_ocr_contract.py` | 2 | (1) the real JS worker against a real in-process Pi API and a Node stand-in service; (2) end to end: real Pi API → real JS worker → **real backend app** (with OpenAI replaced by a stand-in) → result spoken |
| `mobile/tests/ocr.test.mjs` | 23 | Endpoint rules (https only, except emulator / localhost), multipart body bytes, result validation, error-code mapping, worker loop (claim, parallel downloads, one recognise call, submit, cloud off → `cloud_disabled`), settings sanitising |

## Not tested, and why

| Item | Why not | Where it gets tested |
|------|---------|----------------------|
| Burst on the real CSI camera (autofocus, still-mode switch, live-video pause length) | No Pi access from here | `scripts/deploy/capture_ocr_burst.py`, deployment guide checklist |
| `expo/fetch` binary download/upload inside Expo Go on Android | Bundle builds, but not run on a device or emulator | Deployment guide, phone steps |
| Real OpenAI reading accuracy, latency, token use and cost | No authorised key or approved image set | `cloud/ocr_backend/benchmark.py --yes` (a `--dry-run` was checked only to prove the script works; its numbers are not results) |
| Backend on a real host (TLS, cold start) | Not deployed: needs your approval | Deployment guide, backend section |
| Arabic voice on the Core edition | Core has no Arabic Piper voice installed | Full edition is the target |

## Remaining limitations

- The live-video pause during a burst is measured and reported, but its real length is unknown until it runs on the Pi.
- The phone cannot separate upload time from model time; it reports `cloud` (round trip) and the backend's `model` time.
- The backend rate limiter and duplicate guard are in memory: correct only with one instance.
- Reading works only while the app is open on the phone; there is no background execution.
- OpenAI keeps abuse-monitoring logs for up to 30 days even with `store=False`; deleting photos locally does not delete them there.

## Local-test preparation (2026-12-14, later the same day)

Still **no Pi, no iPhone and no real OpenAI request**: these are PC-side checks.

| Check | Result |
|---|---|
| OpenAI docs (developers.openai.com, read 2026-12-14) | `gpt-6-luna`: image input, Responses API and Structured Outputs listed; `reasoning.effort: none` allowed; $0.10 / $0.50 per 1M tokens; up to 1,500 images per request; `detail` low/high/original/auto |
| Request parameters against the installed SDK (openai 3.68.0) | `instructions`, `input`, `text.format`, `store`, `max_output_tokens`, `reasoning` all present. `store` defaults to **true** when omitted, so the explicit `store=False` matters |
| Expo | Project moved from SDK 57 to **SDK 58** (expo 58.1.3, React Native 0.88.2, React 19.3.0): the App Store Expo Go runs only the latest SDK. `expo-doctor` 20/20; iOS bundle 621 modules and Android bundle 619 modules export; mobile tests 81/81 |
| npm audit | 7 findings in build tools (cross-spawn, shell-quote, ws, terser, minimatch), none in the app bundle; left alone, because `--force` would break the SDK pin |
| Provider faults through the real OpenAI SDK and HTTP (`tests/test_provider_faults.py`, local fake server) | Timeout → 504 after 2 s, no retry; refused connection → 503; 500 → 502; 429 → 503; 401 → 502; non-JSON body → 502; non-JSON or wrong-shape model output → 502 `malformed_model_output`; no provider message reaches the phone; a bad phone token never reaches the provider |
| Backend tests | **63 / 63** (53 + 10 new) |
| `run_local.py` | Refuses a public address, 0.0.0.0, and plain HTTP on a Wi-Fi address. With `--no-openai`: health 200; authorised reading 503 `not_configured`; wrong token 401 |
| TLS, with a scratch CA (deleted afterwards) | CA trusted → 200. CA not trusted → refused (`SEC_E_UNTRUSTED_ROOT`; Python: URLError). Plain HTTP to the TLS port → no answer. Windows curl needs `--ssl-no-revoke` with a local CA |
| `share_ca_once.py` | Refuses key files; 404 for any other path; serves the certificate once (DER, `application/x-x509-ca-cert`) and stops; its printed SHA-256 equals OpenSSL's |
| Retention review | Pi: photos dropped when a job ends; last 10 results in memory only; logs carry counts and timings. **Fixed:** a speech-synthesis failure printed the first 40 characters of the text, which could put read text into the Pi log; one-off text is now logged as its length only (new test in `tests/test_voice_pipeline.py`). Backend: uploads in memory, no content logged. App: results in memory, secure store holds endpoint, token and switch only |
| Benchmark | Per-category summary added (printed/handwritten × en/ar, no_text) with token means and total cost; `--dry-run` on stand-in images exercised the plumbing only |
| Python regression after these changes | **1049 pass / 4 fail / 4 skip** (371 s); the 4 are the same NCNN tests blocked by Windows App Control |
