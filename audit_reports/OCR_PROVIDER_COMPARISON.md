# BASIRA — OCR Provider Comparison

> **Superseded (2026-12-14):** the native on-device OCR described here (ML Kit / Apple Vision) was replaced by
> cloud reading through the phone. See `CLOUD_OCR_ARCHITECTURE.md`, `CLOUD_OCR_DEPLOYMENT_GUIDE.md` and
> `CLOUD_OCR_TEST_RESULTS.md`. Kept for the record; the job system it describes is still the base.

Date: 2026-12-14. Facts are taken from the official documentation pages listed at the end,
read on this date. Accuracy and latency columns are **not measured on the target phone** unless
stated; "pending" means exactly that.

## Candidates

| | A. Apple Vision | B. Google ML Kit Text Recognition v2 | C. Google Cloud Vision | D. Offline alternatives (Tesseract, PaddleOCR) | Current: EasyOCR on the Pi |
|---|---|---|---|---|---|
| Runs | iPhone, on device | Android + iOS, on device | Google servers | Phone, on device | Raspberry Pi |
| English | Yes | Yes (Latin script) | Yes | Yes | Yes |
| Arabic | **Runtime-dependent.** Apple's reference pages give no language list; `supportedRecognitionLanguages()` must be queried on the device. The module only reports Arabic when the OS returns it. | **No.** v2 covers Latin, Chinese, Devanagari, Japanese, Korean; Arabic is absent from every tier (supported/experimental/mapped). | **Yes, "Supported" tier** (`ar`, Arab script) for printed text | Tesseract has an Arabic model (`ara`); PaddleOCR has Arabic recognition models — **mobile integration not evaluated on the target phone** | Yes (CRAFT + `arabic.pth`) |
| Handwriting | Yes (Vision recognizes handwriting; quality pending) | Not designed for it (pending) | Yes via `DOCUMENT_TEXT_DETECTION`; the handwriting script table lists Latin/Japanese/Korean as supported and **does not list Arabic script** | Weak (pending) | Measured weak: "play good" → `plag`, `٥٥` |
| Offline | Yes | Yes with the **bundled** model (`com.google.mlkit:text-recognition`); the unbundled variant downloads through Play services | **No** | Yes | Yes |
| Latency | pending (phone) | pending (phone) | network + server, pending | pending | **8.35–48.73 s** per still on Pi 5 (user-measured), 7.7–8.1 s model load |
| Size / memory | OS component | a few MB added to the APK (bundled model; exact size pending the build) | none on device | tens of MB of models/runtime (unverified) | ≈1.33 GB extra RSS (measured on x86) |
| React Native / Expo | Local Expo module (Swift); **development build** required | Local Expo module (Kotlin); **development build** required | Plain HTTPS, but credentials must stay server-side | Native module + model files; largest integration effort | Python, already integrated |
| Privacy | Image stays on the phone | Image stays on the phone | Image leaves the device; Google processes it | Stays on the phone | Stays on the Pi |
| Cost | Free | Free | First 1000 units/month free, then $1.50 per 1000 (up to 5 M units) | Free | Free |
| Maintainability | Apple-maintained | Google-maintained | Google-maintained + our proxy | Community; self-managed models | Pinned torch/torchvision pain on the Pi |

## Decision

1. **Primary (Android, the user's phone): ML Kit Text Recognition v2, Latin, bundled model.**
   Offline from the first run, small, maintained, and supported by a standard Expo local module.
   It reads **English only**. That is a hard limit: nothing in ML Kit reads Arabic.
2. **iOS: Apple Vision (accurate level).** Arabic is offered only if
   `supportedRecognitionLanguages()` returns it on that device. Nothing is assumed.
3. **Cloud (optional, off by default): an owner-run HTTPS service**, for example one that calls Cloud
   Vision `DOCUMENT_TEXT_DETECTION`. It's used only when the glasses set `BASIRA_OCR_ALLOW_CLOUD=true`
   **and** the user switches on "Allow cloud reading" in the app. The phone holds only that service's
   address and a revocable token, never a Google credential. **The service itself is not
   implemented** in this work: it needs a GCP project and billing, which is the project owner's
   decision. The client and the consent gating are implemented and tested.
4. **EasyOCR on the Pi stays**, unchanged and available, as `BASIRA_OCR_PROVIDER=pi_easyocr`
   (still the default, so the deployed behaviour does not change). It is **never** used
   automatically as a fallback: it takes 8–49 s and competes with obstacle detection for the CPU.
5. **Candidate D is not implemented.** Tesseract or PaddleOCR could give offline Arabic on
   Android. That should only be added after a measured trial on the target phone (model size,
   latency, accuracy on the corpus). The brief explicitly rules out adding a large experimental
   model without such evidence.

### Consequence: offline bilingual reading is NOT achieved on Android

With the chosen stack, an Android phone reads English offline. Arabic on Android needs one of:
the opt-in cloud service, the experimental Pi EasyOCR mode, or a future offline engine (D) after
evaluation. This is recorded as a blocker in `MOBILE_OCR_READINESS_MATRIX.md`.

## Provider abstraction

`mobile/src/ocrProviders.js` defines a provider as
`{ id, offline, languages, available, handwriting, recognize(base64Jpeg, languages) }`.
`chooseProvider` (`mobile/src/ocr.js`) picks an offline provider first, then cloud only if it is
permitted on both sides. Adding Tesseract later means adding one provider object; the glasses,
the API and the UI do not change.

## Sources

- ML Kit v2 languages: https://developers.google.com/ml-kit/vision/text-recognition/v2/languages
- Cloud Vision OCR languages (incl. handwriting scripts): https://docs.cloud.google.com/vision/docs/languages
- Cloud Vision handwriting / DOCUMENT_TEXT_DETECTION: https://docs.cloud.google.com/vision/docs/handwriting
- Cloud Vision pricing: https://cloud.google.com/vision/pricing
- Apple `RecognizeTextRequest.supportedRecognitionLanguages`: https://developer.apple.com/documentation/vision/recognizetextrequest/supportedrecognitionlanguages
- Apple `RecognizeTextRequest`: https://developer.apple.com/documentation/vision/recognizetextrequest
