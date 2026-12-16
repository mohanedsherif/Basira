# BASIRA: first real Cloud OCR test (10 readings, at most $0.10)

Prepared 2026-12-16. **Nothing in this guide has been run.** Every step that costs money is
yours to start. This guide adds a budget and a cost measurement to the existing
`CLOUD_OCR_LOCAL_TEST_GUIDE.md`, which has the full one-time setup: network, TLS certificate,
phone token, trusting the certificate on the iPhone, and Expo Go.

Architecture (unchanged): three photographs on the glasses → Raspberry Pi → phone app →
authenticated HTTPS backend on the PC → OpenAI → result back to the Pi → Piper speech.

## 1. Model check against the official OpenAI documentation (read 2026-12-16)

| Question | Answer | Source |
|---|---|---|
| Model id, availability | `gpt-6-luna`, marked "Latest", no deprecation notice; only snapshot `gpt-6-luna` | developers.openai.com/api/docs/models/gpt-6-luna |
| Image input | Yes (text and image in, text out) | same page |
| Endpoint | `v1/responses` supported (the backend uses it) | same page |
| Structured output | `structured_outputs` listed as supported. The backend sends `text.format = {type: json_schema, strict: true}` as in the guide | same page; guides/structured-outputs |
| Price per 1M tokens (Standard, prompt < 272K) | input **$0.10**, cached input $0.01, output **$0.50** | api/docs/pricing |
| Images | Billed as input tokens: `ceil(w/32) × ceil(h/32)` patches × the model's multiplier. **The multiplier and the `high`-detail budget for gpt-6-luna are not listed.** The nearest listed model (gpt-5.6-luna) has 1.2 and a 2,500-patch budget, so the estimate below assumes them | guides/images-vision |
| Reasoning | Default effort is `medium`, and reasoning tokens are billed as output. **The backend sends `reasoning.effort = none` explicitly** (`OPENAI_REASONING_EFFORT`, default `none`), so the default does not apply | model page; guides/reasoning |
| Retention | `store=false` is sent. Abuse-monitoring logs may still be kept for up to 30 days. Use only non-sensitive test sheets | guides/your-data |

## 2. Cost before running

One reading = 3 photographs at 2304 × 1296 = 72 × 41 = 2,952 patches each, more than the
2,500-patch budget, so each is reduced to at most 2,500 patches.

* Input: 3 × 2,500 × 1.2 (assumed) = 9,000 image tokens + about 1,000 instruction tokens
  ≈ **10,000 tokens → $0.0010**.
* Output: a typical page is 100–600 tokens; the cap is `OPENAI_MAX_OUTPUT_TOKENS` = 1,500
  → **$0.00005–0.00075**.
* **Per reading: about $0.0011–0.0018.**
* **10 readings: about $0.011–0.018**, worst case with every answer at the output cap. That
  leaves more than 5× headroom under your $0.10 limit.

If the real multiplier were 2× the assumption, 10 readings would still cost under $0.04.
The first reading's measured `usage` replaces this estimate (§6).

## 3. Spending limits (set before the first paid reading)

1. **OpenAI dashboard:** create a separate project (for example `basira-ocr-test`) and a key that
   belongs only to it. Set a project budget of $0.10, then check the project's limits page to see
   whether that budget is a hard stop or only an alert notification.
2. **Backend hard cap:** `OCR_RATE_PER_DAY=10` (below). After 10 readings with the phone token,
   the backend refuses further readings with HTTP 429 and nothing more goes to OpenAI. This counter is
   kept in memory: **restarting the backend resets it**, so do not restart during the test.
3. `OPENAI_MAX_RETRIES=0` (the default): a failed call is never retried automatically.

## 4. Windows CMD commands

### 4.1 Check the backend environment (free)
```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
.venv\Scripts\python --version
.venv\Scripts\python -m pip show openai fastapi uvicorn | findstr /B "Name Version"
.venv\Scripts\python -m pytest -q tests
ipconfig | findstr /C:"IPv4"
dir "%USERPROFILE%\basira-local-tls"
```
Expect `84 passed`, the PC's Wi-Fi address, and the two `.pem` files from guide step 3. If
the PC's address has changed, re-create the certificate (guide step 3).

### 4.2 The API key: never in a file, never in the history
Do **not** use `set OPENAI_API_KEY=...`, `setx`, or any `.env` file. `run_local.py` asks for the
key with hidden input and keeps it only in the backend process's memory. It is never written to
disk, never printed, and never logged. The key is never given to the phone: the phone only holds
the separate phone token, and the key stays on the PC.

### 4.3 Start the HTTPS backend with the 10-reading cap and a usage log
New CMD window, keep it open (replace `<PC-IP>`; the digest comes from guide step 4):
```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
set BASIRA_OCR_CLIENT_TOKEN_SHA256=<server digest from make_token.py>
set OCR_RATE_PER_DAY=10
set OCR_RATE_PER_MINUTE=3
.venv\Scripts\python run_local.py --host <PC-IP> --cert "%USERPROFILE%\basira-local-tls\basira-ocr.pem" --key "%USERPROFILE%\basira-local-tls\basira-ocr-key.pem" --log-file "%USERPROFILE%\basira-ocr-usage.log"
```
Paste the key at the hidden prompt. Expect `OpenAI key accepted; model gpt-6-luna available.`
(one free call), then `Serving https://<PC-IP>:8443  model=gpt-6-luna detail=high phones=1 openai=on`.
The log file receives token counts and timings only, never images, text or the key.

### 4.4 Verify backend health (free, second CMD window)
```bat
curl.exe --ssl-no-revoke -sS https://<PC-IP>:8443/healthz
curl.exe --ssl-no-revoke -sS -o NUL -w "%%{http_code}\n" -X POST -H "Authorization: Bearer wrong-token-000000" https://<PC-IP>:8443/api/v1/ocr
```
Expect a healthy JSON answer, then `401`. Inside a `.bat` file write `%%{http_code}`; typed
directly at the prompt, use `%{http_code}`.

### 4.5 Configure the mobile app
Guide steps 7, 8 and 10: trust the local CA on the phone, then connect to the glasses (pairing
code from `bash ~/basira/app/scripts/deploy/pair_phone.sh`). Then Reading → Reading settings:
service address `https://<PC-IP>:8443`, service token = the phone token, Language Auto, switch
Cloud reading on. On the Pi, `~/basira/.env` must contain `BASIRA_OCR_PROVIDER=mobile_cloud`
and `BASIRA_OCR_ALLOW_CLOUD=true`. Make that change yourself. Nothing here edits the Pi.

### 4.6 First real reading (PAID: one reading, about $0.0015)
**Option A, end to end:** with the `printed_en` sheet 25–40 cm in front of the glasses, press Read
in the app. Expect the glasses to say "PHARMACY …", the text in the app, and one `ocr ok` line in
the backend window with `tokens_in` and `tokens_out`.

**Option B, from the PC with the corpus photos (guide step 11):**
```bat
set /p PHONE_TOKEN=Phone token: 
set C=%USERPROFILE%\basira-ocr-corpus
curl.exe --ssl-no-revoke -sS -H "Authorization: Bearer %PHONE_TOKEN%" -F "language=auto" -F "images=@%C%\printed_en_b1_1.jpg;type=image/jpeg" -F "images=@%C%\printed_en_b1_2.jpg;type=image/jpeg" -F "images=@%C%\printed_en_b1_3.jpg;type=image/jpeg" https://<PC-IP>:8443/api/v1/ocr
```
`set /p` echoes the phone token on screen. It is a local test token, not the OpenAI key.

### 4.7 Measure tokens and actual cost (free)
```bat
cd /d "C:\Users\Mohanad sherif\dev\basira-mobile-ocr\cloud\ocr_backend"
.venv\Scripts\python scripts\usage_cost.py "%USERPROFILE%\basira-ocr-usage.log"
```
It prints readings, input and output tokens, total cost and cost per reading, at $0.10 / $0.50
per 1M tokens (override with `--input-price` / `--output-price` if the pricing page changes).
Compare the total with platform.openai.com/usage for the test project. The dashboard is the
authority: a call that OpenAI answered but the backend rejected is billed but is not in the log
with token counts.

**Stop after reading 1 if** its cost is above $0.005 (3× the estimate), and send the
`usage_cost.py` output before continuing.

## 5. Physical test corpus (non-sensitive sheets)

Print `benchmarks/ocr_corpus/local_test/test_sheets.html` (6 pages, A4). Ground truth is in
`manifest.json`.

| # | Category | Sheet | Expected |
|---|---|---|---|
| 1 | English printed | page 1 `printed_en` | exact text |
| 2 | Arabic printed | page 2 `printed_ar` | exact text, Arabic voice |
| 3 | English handwriting | `hand_en` (written from page 3) | text, or `[?]` + uncertain for unclear words |
| 4 | Arabic handwriting | `hand_ar` (written from page 3) | as above |
| 5 | Mixed Arabic/English | page 4 `mixed` | both scripts, each heard in its own voice, in order |
| 6 | Numbers and prices | page 5 `numbers` | digits, decimal points, currency and date unchanged |
| 7 | Blank paper | a blank sheet (`no_text`) | "no text", nothing invented |
| 8 | Unreadable | page 6 `unreadable` (tiny, faint line) | "no text" or uncertain, never invented words |
| 9 | Repeat of 5 | mixed sheet again | same result (consistency) |
| 10 | Repeat of 6 | numbers sheet again | same result |

All sheets are invented shop/sign text: no names of real people, no documents, no faces, no
screens in view. Take readings 1–10 with Option A (end to end), so the Pi's Piper speech is
tested too. Listen for: the Arabic voice reading the Arabic spans, the English voice reading the
English spans, the "text continues" notice only when the text is long, and how the Arabic voice
says ASCII digits inside Arabic.

Record for each reading: what was spoken, what the app shows, `tokens_in`/`tokens_out` (backend
window), and the end-to-end time from pressing Read to the first word.

## 6. After the test
* Close the backend (Ctrl+C). The key disappears with the process.
* Revoke the test key in the OpenAI dashboard if it is no longer needed.
* Run `usage_cost.py` once more and keep its output for the Phase 2 report.
* Undo `BASIRA_OCR_PROVIDER=mobile_cloud` on the Pi if the glasses should go back to EasyOCR.
