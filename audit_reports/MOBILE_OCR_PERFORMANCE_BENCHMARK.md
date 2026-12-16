# BASIRA — Mobile OCR Performance Benchmark

> **Superseded (2026-12-14):** the native on-device OCR described here (ML Kit / Apple Vision) was replaced by
> cloud reading through the phone. See `CLOUD_OCR_ARCHITECTURE.md`, `CLOUD_OCR_DEPLOYMENT_GUIDE.md` and
> `CLOUD_OCR_TEST_RESULTS.md`. Kept for the record; the job system it describes is still the base.

Rule for this page: only measured values appear as numbers. Every number names the machine it
was measured on. "pending" means not yet measured. These are a few samples, not a statistically
representative accuracy benchmark.

## 1. Measured: EasyOCR on the Raspberry Pi 5 (user-run, before this change)

| Test | Expected | Actual | Inference |
|---|---|---|---|
| Synthetic image | WELCOME TO BASIRA | WELCOME T0 BASIRA | 8.35 s |
| Handwriting capture 1 | play good | plag | 48.73 s |
| Handwriting capture 2 | play good | plag | 32.67 s |
| Capture without text | (no text) | No readable text | 32.06 s |
| Focused handwriting (file misnamed `printed_test.jpg`) | play good | ٥٥ | 36.29 s |

Model initialisation: 7.7–8.1 s. Scored with the new tool's normalisation: the synthetic
sample has CER 1/17 = 5.9 % (`0` read for `O`); the handwriting samples are word-level failures.

## 2. Measured: EasyOCR on the development PC (this work)

`python scripts/evaluation/ocr_benchmark.py --provider pi_easyocr` on the six rendered
samples in `benchmarks/ocr_samples` (3 English, 3 Arabic, rendered by Windows: clean, sharp,
correctly shaped). Machine: **NOT A RASPBERRY PI**: Windows 11, AMD64, 16 logical CPUs,
31.6 GB RAM, torch 2.12.1 (CPU inference). Raw results:
`benchmarks/results/mobile_ocr/easyocr_x86_rendered.json`.

| category | images | CER | WER | exact | detected | median ms | p95 ms |
|---|---|---|---|---|---|---|---|
| rendered printed Arabic | 3 | 0.0 | 0.0 | 1.0 | 1.0 | 472.8 | 506.7 |
| rendered printed English | 3 | 0.0 | 0.0 | 1.0 | 1.0 | 571.7 | 682.1 |
| all | 6 | 0.0 | 0.0 | 1.0 | 1.0 | 537.3 | 663.7 |

Cold model load 4286 ms; process RSS 40.6 MB → 1373.5 MB (≈1.33 GB for EasyOCR + torch).
The same engine took 8–49 s per still on the Pi. Together with the Pi results above, this says
the Pi's CPU is the latency problem, and that clean rendered text says nothing about handwriting.

## 3. Pending (needs the hardware)

| Measurement | How to get it | Status |
|---|---|---|
| Phone OCR inference (ML Kit / Vision), cold and warm | `timings_ms.processing` of each job, or the native `ms` field | pending |
| Camera capture time incl. autofocus | `timings_ms.capture`, `capture.autofocus_ms` | pending |
| Live-video pause per OCR still (mode switch) | `GET /diagnostics` → `ocr.still_capture_pauses_ms` | pending |
| Image transfer time | `timings_ms.phone_total − processing` (claim → result, minus OCR) | pending |
| End-to-end request → result, median / p95 | `ocr_benchmark.py --provider live:http://<pi>:8765` | pending |
| Time until speech begins | needs an audio probe; not observable from the API | pending |
| Pi CPU / memory in mobile mode | `top`/`ps` while reading; EasyOCR is not loaded in this mode | pending |
| Phone CPU / memory | Android Studio profiler / Xcode Instruments | pending |
| Object-detection rate and hazard-alert latency during OCR | `/diagnostics` performance block while reading | pending |
| CER/WER by category (printed EN/AR, mixed, handwriting EN/AR, low light, blurred, rotated, wrinkled, no-text FP) | corpus from `benchmarks/ocr_corpus/manifest.example.json`, all providers | pending |
| Resolution comparison 1280×720 / 1920×1080 / 2304×1296 | set `BASIRA_CAMERA_STILL_WIDTH/HEIGHT`, rerun the live benchmark | pending |

## 4. How to reproduce

```
# On the Pi (Pi numbers for EasyOCR):
python scripts/evaluation/ocr_benchmark.py --corpus ~/ocr_corpus --provider pi_easyocr --out ~/bench/easyocr_pi

# Phone end to end (glasses in BASIRA_OCR_PROVIDER=mobile, app open on the phone), from the PC:
set BASIRA_API_TOKEN=<token>
python scripts\evaluation\ocr_benchmark.py --corpus D:\ocr_corpus --provider live:http://192.168.100.203:8765 --out benchmarks\results\mobile_ocr\phone_live
```

Same corpus and same scoring for every provider: NFKC, case-folded, Arabic diacritics/tatweel
removed, alef/yeh/teh-marbuta variants and Arabic-Indic digits folded, punctuation ignored.
Images without text are scored only for false positives.

## 5. Targets (engineering targets, not achievements)

Printed CER ≤ 5 %, warm inference < 3 s, end-to-end < 5 s median, zero duplicate speech, zero
unauthorized image access, zero suppressed safety warnings. Handwriting targets will be set
after the first phone measurement. None of these has been demonstrated on hardware.
