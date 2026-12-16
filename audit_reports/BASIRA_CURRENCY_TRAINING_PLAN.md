# BASIRA: Egyptian Banknote Recognition — Training Plan

Date: 2026-12-16. Status: **PLAN ONLY.** No dataset has been downloaded, no model trained, no
training result exists. Nothing in this document claims a model exists. Dataset choice and
architecture need your approval before any download or training starts.

## 1. Why the current code cannot be extended

`src/basira/perception/currency_detector.py` finds coloured, textured rectangles with an aspect
ratio of 1.5-3.5 and says "Banknote, possibly <colour>". It has no notion of a denomination, and it
fires on book covers, packaging and phone cases. It is a heuristic with no training data behind it,
so no threshold change can turn it into a denomination recogniser. It stays disabled
(`BASIRA_CURRENCY_DETECTION=false`) and will be replaced, not tuned.

## 2. Denominations and designs to support

**Confirm this list against the Central Bank of Egypt (cbe.org.eg, "Banknotes" page) before
collecting data**: the list below is from general knowledge, not checked against the CBE
site today.

| Class | Value | Issue | Notes |
|---|---|---|---|
| `egp_5` | 5 EGP | paper | |
| `egp_10_paper` | 10 EGP | paper | still in circulation alongside the polymer note |
| `egp_10_polymer` | 10 EGP | polymer (2022) | different size, colours and transparent window: a separate class |
| `egp_20_paper` | 20 EGP | paper | |
| `egp_20_polymer` | 20 EGP | polymer (2023) | separate class, as above |
| `egp_50` | 50 EGP | paper | |
| `egp_100` | 100 EGP | paper | |
| `egp_200` | 200 EGP | paper | |
| `egp_small` | 25 pt, 50 pt, 1 EGP notes | paper | only if they are still met in daily use; otherwise left out and covered by rejection |
| `not_a_note` | — | — | rejection class: receipts, cards, packaging, book covers, phones, hands, wallets |
| `other_currency` | — | — | optional: USD, EUR, SAR notes a user may carry |

Front and back of each note are the same class (a blind user cannot choose a side). Paper and
polymer issues of 10 and 20 are separate training classes but **one spoken value** ("ten pounds"),
so confusing the two issues is harmless and is not counted as an error.

Counterfeit detection is **out of scope** and must never be claimed or implied.

## 3. Legal and appropriate data sources

| Source | Use | Conditions |
|---|---|---|
| **A. Own photographs** of notes the team owns | Main source, and the only source for the glasses test set | Photographing banknotes for a non-commercial recognition dataset is ordinary practice; publishing full-resolution images of both sides is not needed and should be avoided. Keep the raw images private to the project |
| **B. Public datasets** (Kaggle, Roboflow Universe, Hugging Face: search "Egyptian currency") | Optional extra training data | Each one checked before use for: an explicit licence permitting this use; which issue (paper or polymer); image source (no scraped images of unclear origin); near-duplicates of our own test set. Record licence and URL in `datasets/egp_notes/SOURCES.md`. **Not downloaded yet** |
| **C. Negatives** | `not_a_note`, `other_currency` | Own photographs of everyday objects; COCO images already on the dev PC (`datasets/coco`, licence already accepted for the project) for generic clutter |

No scraping of search-engine images, no social media images.

## 4. Collection procedure

1. **Notes:** at least **5 different physical notes per class** (different serial numbers, wear
   levels: crisp, worn, folded once, creased). Borrow from family if needed; record each note's
   serial suffix in a private sheet so splits can be made by note.
2. **Devices:** the glasses camera (IMX708, through `scripts/` capture mode with the service
   stopped) **and** one phone. The test set is glasses-only.
3. **Conditions per note** (both sides): held in the hand at 20-40 cm in front of the glasses;
   on a table; rotated 0/90/180/270 degrees and in between; partly covered by fingers (up to
   about 30 %); folded in half; indoor LED, warm indoor bulb, daylight by a window, outdoor shade,
   dim room; plain and cluttered backgrounds.
4. **Sessions:** at least **3 sessions on different days**, different rooms. A session is a
   group: all its frames go to the same split.
5. **Labels:** one class label per image (classifier). For the detector option (§7) also a box,
   labelled in Label Studio or CVAT locally.
6. **Privacy:** no faces in frame where avoidable; delete frames with bystanders.

## 5. Minimum sample requirements, and why

| Item | Minimum | Justification |
|---|---|---|
| Training + validation images per class | **300** across **≥ 5 notes** and **≥ 3 sessions** | Common practice for fine-tuning a pretrained small classifier on few classes; the note and session spread matters more than the image count, because test errors come from unseen notes and lighting, not from unseen frames |
| Glasses test set, per spoken class | **≥ 150 images**, from notes and sessions **not** used for training | To show precision ≥ 98 % with 95 % confidence when **zero** errors are observed, the "rule of three" needs n ≥ 3 / 0.02 = 150 correct claims. Fewer images cannot demonstrate the gate, whatever the result |
| Negatives (`not_a_note`) total | **≥ 1500** train/val, **≥ 300** test | Showing false acceptance ≤ 1 % with zero errors needs ≥ 300 test negatives (3 / 0.01); 1500 for training covers the variety of look-alike objects |
| Other currency (optional) | ≥ 100 per currency | Only for rejection |

## 6. Splitting strategy

* Split by **physical note and session**, never by image: frames of the same note in the same
  session are near-duplicates, and splitting them by image inflates accuracy (the ROD hazard
  dataset leaked 33-35 % between its published splits for this reason; see
  `datasets/basira_hazard/manifest.json`).
* Train 70 % / validation 15 % / test 15 % of note-sessions, plus a **separate glasses test set**
  recorded last, on notes not used anywhere else where possible.
* Perceptual-hash check (as in `scripts/models/prepare_hazard_dataset.py`) between all splits;
  merge any near-duplicate group into one split.
* Public-dataset images (source B) go to **training only**, never to the test set.

## 7. Architecture

**Recommended: on-demand classifier.** The user asks "what note is this?" (button, app or voice);
the system takes **5 frames over about 1 second** from the running stream, crops the centre
region where a held note appears, and classifies each crop.

| Option | Model | Input | Why | Against |
|---|---|---|---|---|
| **1 (recommended)** | YOLO11n-cls (Ultralytics, already a project dependency) or MobileNetV3-Small (ImageNet-pretrained) | 224 × 224 centre crop | Smallest, fastest, simplest to train and export; NCNN export path already proven in this project | Needs the note held roughly in the middle of the view |
| 2 | YOLO11n detector with one class per denomination | 320-416 | Finds a note anywhere in the frame, also on a table | Needs box labels (more effort); larger |

**Rejection (unknown currency, non-banknotes):** three layers, all required before speaking:
1. a `not_a_note` (and optionally `other_currency`) class trained on real negatives;
2. a calibrated confidence threshold (temperature scaling fitted on the validation split) and a
   **margin ≥ 0.2** between the top two classes;
3. **agreement in ≥ 3 of 5 frames** on the same spoken value.
Otherwise: "I am not sure. Hold the note flat, about 30 centimetres in front of you."

## 8. Training on the RTX 5060 (8 GB)

* The RTX 5060 is a Blackwell GPU (compute capability 12.0): it needs a PyTorch build for CUDA
  12.8 or later. Check with `python -c "import torch; print(torch.cuda.get_device_capability())"`
  before starting; the project's `.venv` torch version must be confirmed, not assumed.
* Classifier, 224 px, batch 64, AdamW, cosine schedule, 50-100 epochs with early stopping on
  validation loss; pretrained weights; fits easily in 8 GB.
* Augmentations: rotation 0-360°, perspective, random crop keeping ≥ 50 % of the note, simulated
  fold lines, blur, brightness/contrast, colour temperature (± about 1500 K), JPEG quality 40-95.
  **No strong hue shift** (colour is one of the main cues between notes).
* Log: per-class precision/recall, confusion matrix, calibration (ECE), on validation every epoch.
* Expected wall time (**estimate**): well under an hour per run for a 224 px nano classifier on
  ~3000-4000 images.

## 9. Deployment on the Raspberry Pi 5

* Export with `yolo export format=ncnn imgsz=224` (NCNN is the detector's runtime, already on the
  Pi; the Windows dev PC blocks NCNN DLLs by App Control, so NCNN is tested on the Pi only).
  Fallback: TFLite through LiteRT, already installed for MiDaS.
* Runs **on demand only**, through `Controller._run_exclusive` (one on-demand task at a time),
  never in the continuous detection loop. Danger warnings keep priority (speech at "high" only
  after a decision; alerts pre-empt it).
* Spoken result in Arabic and English: "Fifty pounds" / "خمسون جنيهاً".
* The old heuristic and `BASIRA_CURRENCY_DETECTION` are removed when the new model passes.

## 10. Acceptance criteria (glasses test set, Pi 5)

| Metric | Gate |
|---|---|
| Precision per spoken value | ≥ 98 % (≥ 150 claims per value with ≤ 0 errors to demonstrate it; see §5) |
| Recall per value (spoken correctly / notes shown) | ≥ 90 % |
| False acceptance on `not_a_note` test images | ≤ 1 % |
| Confusion between values that differ by 10× (5/50, 10/100, 20/200) | **0** |
| Per condition (rotation, fold, warm light, dim) | report separately; no condition below 85 % recall |
| Latency on the Pi 5, 5 frames + vote, end to end | ≤ 1.5 s from request to speech start |
| Effect on detector FPS while running | measured; the detector is not paused except for the request itself |

## 11. Steps and approvals

| Step | Needs approval | Effort (estimate) |
|---|---|---|
| Confirm denomination list with CBE | — | 0.5 d |
| Approve sources (§3) and architecture (§7) | **yes, you** | — |
| Collect own photographs (§4) | — | 5-7 d |
| Review/download public datasets | **yes, per dataset** | 1 d |
| Train, calibrate, export | — | 2-3 d |
| Integrate (on-demand action, API, app button, voice intent) | — | 2 d |
| Glasses test set and Pi measurement | — | 2 d |
