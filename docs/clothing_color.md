# Clothing colour of people — prototype

**Status: implemented and unit-tested on synthetic images. NOT validated on real Raspberry Pi
camera frames. Off by default (`BASIRA_CLOTHING_COLOR_ENABLED=false`) in every profile.**
Do not describe it as working until the on-device procedure below has passed.

What it says, once per person, after the person has been announced:

> "Someone is ahead of you" … "Person ahead, wearing blue on top and black below"

Arabic: «شخص أمامك، ملابسه العلوية لونها أزرق، والسفلية أسود» (wording to be checked by a native
speaker before a demo).

It names **colours only, never garments**: from a box crop a shirt cannot be told from a jacket,
or trousers from a skirt, so "a blue shirt and black trousers" would be invented detail.

## Audit of what existed before (release 519e731)

| Piece | Finding |
|---|---|
| `Config.COLOR_DETECTION` | Off on the Pi (`LOW_LATENCY` default and both profiles set it false). |
| `perception/color_detector.py` | Dominant colour of the **whole** box at 20×20 px: background, skin and hair are counted for a person. Overlapping HSV ranges (brown overlaps orange/red; gray overlaps black) and first-best counting. No confidence, lighting or overlap check; can return "unknown", spoken as "It's unknown". |
| `COLOR_DESCRIBE_OBJECTS` | Includes `person`, so a person got "It's gray" for a gray wall behind them. |
| Detector | Colour computed synchronously on every frame for every listed object, spoken (low priority) with every announcement of the object. |
| Pose / segmentation | **No model installed** (`models/` holds YOLO detection, MiDaS, YuNet/SFace, EasyOCR, Piper). Nothing is downloaded, so regions come from box geometry. |
| Speech | `low` items are drained by any more urgent `say()`, interrupted while playing, synthesised on the bulk lane (danger/high have their own lane), and dropped after `SPEECH_TTL` (2 s). Clothing sentences therefore cannot delay a warning. |
| Scene summary | Names and counts only; no per-person detail. |

## How it works

`src/basira/perception/clothing_color.py` (pure OpenCV/NumPy, ~1 ms per person measured on the
dev PC; Pi time is reported by the check script) and `DetectorThread._update_clothing`.

1. **Regions from the person box** (no model):
   * upper body: centre half of the box width; 20–45 % of the box height when the whole body is
     in view; when the box runs off the bottom of the frame (person close, legs out of view) the
     band is placed from the box *width* (0.7–1.5 widths below the top), because the box height
     no longer says where the chest is;
   * lower body (hips/upper thighs, 58–75 % of the height): only when the box is not cut off at the
     bottom and is at least 1.8× taller than wide (a standing person in full view).
2. **Refusals** (colour = none, with the reason in the diagnostics):
   scene median brightness < 50/255 ("too dark"); person box < 25 % of the frame height ("too
   small"); box touching the left/right edge ("cut off at the side") or the top ("head cut off");
   other detections covering > 40 % of a region ("overlapped") — their pixels are removed in any
   case; > 30 % of the region clipped white ("overexposed"); winning colour < 55 % of the pixels
   or < 25 points ahead of the second ("mixed or patterned"); a lower region that is orange /
   brown / pink and mostly skin-toned ("looks like skin": bare legs); an upper colour that is
   unclear makes the lower one unclear too.
3. **Pixels, not averages**: regions are sampled at 32×32 with nearest-pixel resizing, so red and
   white stripes stay red and white (and are then refused as mixed) instead of averaging to pink.
   Each pixel is classified into the 11 colours in HSV (dark → black, unsaturated → white / gray
   by brightness, hue bands for the rest; dark orange/yellow → brown, light red → pink).
4. **Temporal confirmation**: per tracked person at most one sample every 0.3 s, at most 2 people
   per frame (most urgent first). A colour counts only when it won 3 of the last 4 samples.
5. **When it is spoken** (`low` priority, once per tracked person): the person is confirmed and
   has already been announced, the frame is fresh, no danger alert in the last 3 s and no danger
   or approach warning for this person in the last 3 s. The same description is not repeated
   within 60 s even if the tracker loses and re-finds the person. Clothing runs after every
   COCO and hazard alert of the frame has been queued.
6. **Scene summary**: confirmed clothing of up to two people is appended,
   e.g. "I can detect a person and a chair. Person ahead, wearing blue on top."
7. With the flag on, people no longer get the whole-box "It's <colour>" from `COLOR_DETECTION`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `BASIRA_CLOTHING_COLOR_ENABLED` | `false` | Master switch. `false` = code path not run at all. |
| `BASIRA_CLOTHING_MIN_BOX_HEIGHT` | `0.25` | Person box must be at least this share of the frame height. |
| `BASIRA_CLOTHING_MIN_BRIGHTNESS` | `50` | Scene median brightness (HSV V, 0–255) below which nothing is said. |
| `BASIRA_CLOTHING_MIN_SHARE` | `0.55` | Winning colour's share of the region (0.5–1; validated at start-up). |
| `BASIRA_CLOTHING_REPEAT_SECONDS` | `60` | Same description is not repeated within this time. |

Fixed in `config.py` (provisional, tune with recorded Pi frames): lead over the second colour
0.25, sample interval 0.3 s, 3 of 4 samples, 2 people per frame, 3 s quiet after danger.
Pixel thresholds and region fractions are constants at the top of `clothing_color.py`.

To try it on the Pi, add one line to `~/basira/.env` (nothing else in `.env` changes):

```
BASIRA_CLOTHING_COLOR_ENABLED=true
```

then `sudo systemctl restart basira`. Remove the line (or set `false`) to turn it off.

## Known accuracy limitations

* **Not validated on the IMX708.** All tests use synthetic images; colour rendering, auto white
  balance and noise of the real camera are untested.
* **Geometry, not segmentation.** Arms crossed over the chest, bags, scarves, open jackets over a
  differently coloured shirt, a person turned sideways or bending, sitting people, and children
  (different proportions) put the wrong pixels in the regions. A seated person's box is rarely
  ≥ 1.8× taller than wide, so the lower colour is simply not given.
* **Close range**: a person filling the frame usually has the head cut off at the top → refused.
  Lower body is only judged at a distance where the whole body fits (roughly ≥ 3–4 m with the
  current crop), but the box must also be ≥ 25 % of the frame height, so the working range for
  "below" is narrow.
* **Colour boundaries**: navy can be called black, beige/khaki can be called brown, gray or white,
  maroon is called red, olive may be called brown or green, light pink may be called white.
  Coloured light (sunset, sodium street lamps, shop lighting) shifts hues; no white-balance
  correction is applied.
* **Backlit people** (in front of a window or bright sky) are dark against a bright scene and may
  be called black. The scene-brightness gate does not catch this.
* **Brown/orange/pink trousers** above bare skin tones may be refused by the skin guard; brown
  shirts are not guarded (bare skin across the chest is rare).
* **White shirts in direct sun** can be refused as overexposed.
* **Two people dressed alike within 60 s**: the second description is not spoken (repeat guard).
* **Overlap**: masking uses detector boxes, so an occluder the model did not detect (pole, door)
  is counted as clothing.
* Patterned clothing gives no colour at all (by design, not "multicoloured").

## On-device validation procedure

Run on the Pi with release + flag under test. The check script never speaks and never writes
to `.env`, the databases or `models/`; it stops if the camera is busy.

```bash
sudo systemctl stop basira            # the service holds the camera
cd ~/basira/app
~/basira/venv/bin/python scripts/evaluation/clothing_color_check.py \
    --expect-upper blue --expect-lower black --condition indoor-bright-3m --seconds 20 \
    --out ~/clothing_runs
sudo systemctl start basira
```

`--expect-upper none` when the correct answer is "no colour" (stripes, dark room). Omit
`--expect-lower` when the legs are not in view. Each run writes `samples.jsonl`, `summary.json`,
raw frames (re-scorable on the PC with `--images`) and annotated frames showing the regions.
Look at a few annotated frames per run: the cyan rectangles must sit on the clothing. Exit code 1
means a **confirmed** (would-be spoken) colour was wrong.

Test matrix (one subject, glasses at eye height, subject facing the camera; 20 s per cell):

| # | Upper / lower | Conditions |
|---|---|---|
| 1–11 | each of red, orange, yellow, green, blue, purple, pink, brown, black, white, gray on top (plain) | indoor bright, 3 m |
| 12 | blue / black, then white / blue (jeans) | indoor bright at 2 m, 3 m, 5 m |
| 13 | red / black, blue / black, white / gray | outdoor shade, outdoor direct sun |
| 14 | blue / black | dim room (lights off, curtains half): expect `none` or blue, never another colour |
| 15 | blue / black | backlit in front of a window |
| 16 | striped or checked shirt | indoor bright: expect `none` |
| 17 | two people side by side, then one partly in front of the other | expect no colour swapped between them |
| 18 | shorts / bare legs | expect lower `none` |
| 19 | sitting on a chair | expect lower `none` |
| 20 | live app with flag on: person stands still 60 s | colour said once; a car/danger test object in view first: no clothing within 3 s of a danger alert |

Acceptance before calling it working (record every `summary.json`):

* confirmed colours: **0 wrong** in the plain-colour cells 1–13, and wrong-rate ≤ 5 % over all
  cells; any wrong confirmed colour in cells 14–19 is a failure of the refusal rules;
* per-sample wrong-rate ≤ 10 % (the 3-of-4 rule hides the rest);
* every colour of the 11 confirmed correctly at least once (abstaining forever is not success);
* `clothing_ms_median` ≤ 3 ms on the Pi; live detector FPS with the flag on within 5 % of off
  (status log);
* cell 20 heard as described, and danger alerts unchanged.

If a colour fails, re-score the saved frames on the PC with changed thresholds before changing
code: `python scripts/evaluation/clothing_color_check.py --images <run>/frames ...`.

## Deployment plan (rollback to 519e731 preserved)

1. On the PC: run `pytest` (all but the 4–5 Windows App Control failures pass), commit, and
   build: `python scripts/deploy/build_release.py --edition core --archive`. No model files change,
   so the model manifest is identical to 519e731's.
2. Copy and install with the usual `install_release.sh`. It moves the running 519e731 app into
   `~/basira/backups/<stamp>/` and leaves `.env`, `~/basira/models`, the SOS database and faces
   where they are. `BASIRA_SOS_DRY_RUN=true` and `BASIRA_CAMERA_ROTATION` (180 default) are not
   touched. The new profile sets `BASIRA_CLOTHING_COLOR_ENABLED=false`.
3. With the flag **off**, check that nothing changed: health gate passes, `pytest` on the Pi,
   startup log shows `Clothing color (prototype)=off`, a walking test gives the same alerts.
4. Only then run the on-device procedure (service stopped), and if it passes, the live test
   (cell 20) with the one `.env` line added. Remove the line again after the session unless the
   acceptance criteria were met.
5. Rollback at any point:
   * feature only: remove `BASIRA_CLOTHING_COLOR_ENABLED=true` from `~/basira/.env`,
     `sudo systemctl restart basira`;
   * whole release: `bash ~/basira/release-tool.sh --rollback <stamp>` (the stamp printed by the
     install) puts 519e731 back; the archive `dist/basira-core-519e731.tar.gz` stays on the PC
     as a second copy.
