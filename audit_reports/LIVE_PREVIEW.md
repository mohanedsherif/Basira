# Live camera preview (demonstration view)

Branch `basira-mobile-ocr`. Status: implemented and tested on the development PC (unit, component,
concurrency and contract tests). **Not yet run on the Raspberry Pi, on an Android phone, or with a
real cloud OCR reading.** The corrective audit is in `LIVE_PREVIEW_FINAL_AUDIT.md`.

## What it does

The diagnostics (demonstration) view in the app has a **Live camera preview** switch. When it is
on, the app shows the picture from the glasses' camera with the detector's boxes, labels,
confidence and track ids drawn over it, and a **LIVE / PAUSED / NOT LIVE** badge. When it is off
(the default), the view draws the boxes on a dark background and the glasses send no camera image.

- **Opt-in twice.**
  - The glasses serve `/preview` only when they are started with `BASIRA_PREVIEW_ENABLED=true`.
    The default is off.
  - The app switch starts off on every launch, every new connection and every time the
    diagnostics view opens. While it is off the app sends no `/preview` request.
- **Only the preview route.** Turning the preview off does **not** turn off the OCR routes.
  `/ocr/jobs/<id>/images` still sends the three reading photographs to the phone when the user
  asks for a reading.
- **Pauses on its own**:
  - while the app is not in the foreground (any state other than `active`);
  - while the glasses read text;
  - when the glasses stop answering;
  - when the camera or the detector stops producing fresh frames.
- **5 or 10 FPS** can be chosen in the app (default 5). The glasses limit the encoding rate to
  `BASIRA_PREVIEW_MAX_FPS` (default 10) for all phones together.
- Works with Android Expo Go, iPhone Expo Go and Expo Web. It uses only core React Native
  components and one plain JSON request. Expo Web needs the development CORS origin
  (`BASIRA_API_DEV_CORS_ORIGINS`), exactly like the rest of the API.

## Turning it on for a demonstration (Pi)

```bash
nano ~/basira/.env                # add the line: BASIRA_PREVIEW_ENABLED=true
sudo systemctl restart basira.service
```

In the app, open the diagnostics view and switch **Live camera preview** on. To turn it off for
good, remove the line, or set `BASIRA_PREVIEW_ENABLED=false`, and restart the service.

## How it works

```
camera adapter ──publishes (read-only, owned)──▶ latest-frame slot ──▶ DetectorThread._process_frame
                                                                          │ keeps a reference to
                                                                          ▼ (frame, frame_id, boxes, info)
phone ── GET /preview?after=<id>&session=<s> (Bearer token) ──▶ PreviewService.snapshot
        ◀── {session, frame_id, width, height, image (JPEG base64), objects, age_s, paused}
```

- **No second camera and no extra capture.** The preview uses the frame the detector has already
  processed. It never calls the camera, so it never competes for the camera's device lock that
  the OCR still-mode burst holds.
- **Nothing can overwrite a frame while it is being encoded.** `FrameBuffer._publish`:
  - copies any frame that does not own its memory;
  - marks every published frame read-only.
  See "Frame ownership" in the final audit.
- **Boxes stay in sync with the picture.**
  - One reply carries one frame and the boxes computed on that frame.
  - In the app, a new frame is decoded in a hidden image first. The picture and its boxes are
    switched together, and only after the picture has decoded.
  - The frame id the app sends back as `after` is the frame actually on screen.
- **The preview rate is capped by the detector rate.** A new picture exists only when the detector
  processes a new frame.
- **Detection and speech come first.**
  - The JPEG is encoded in the API request's own thread, never on the detection thread and
    without holding the detector's lock. On Linux that thread runs at nice +10.
  - One encode runs at a time, and at most `BASIRA_PREVIEW_MAX_FPS` encodes per second for all
    phones together. Requests that arrive faster get the cached encoding.
  - When there is no cache yet, at most 4 requests wait (for up to 0.5 s). Any other request is
    answered `"paused": "busy"` straight away.
- **OCR comes first.**
  - While the photographs of a reading are taken and fetched by the phone, `/preview` returns
    `"paused": "ocr"` with no image. Once the phone has fetched every photograph, the preview runs
    again while the cloud is working. A reading done on the glasses (`pi_easyocr`) pauses it to the
    end. If the job state cannot be read, it returns `"ocr_unknown"` (fail closed).
  - The OCR state is checked when a request is admitted, before the encode, after the encode and
    before the reply. An encode that overlapped the start of a reading is thrown away.
  - The cached picture is dropped, so a pre-OCR picture never returns after OCR.
- **Never an old picture as live.**
  - A processed frame older than `BASIRA_PREVIEW_STALE_S` (default 2 s) is not served:
    `"paused": "stale"`, or `"camera"` when the camera reports it is disconnected.
  - The app calls a picture LIVE only while the glasses keep answering (last answer under 2.5 s
    ago) and the shown frame is under 2 s old. Otherwise the picture is dimmed and labelled
    NOT LIVE, or it is removed.

## Security and privacy

- `/preview` needs the same bearer token as every other route (401 without it). It also has the
  same private-network client filter and the same CORS allowlist, and the reply has
  `Cache-Control: no-store`.
- The glasses keep the last JPEG in memory only. Nothing about the picture is logged, apart from
  `[Preview] A phone is viewing the live camera preview` when viewing starts.
- The app keeps pictures in JavaScript memory as `data:` URIs and never writes them to its files.
  What the operating system's image pipeline keeps is outside the app's control. Android (Fresco)
  and browsers can keep decoded images in an in-memory cache while the app runs. Fresco's disk
  cache is used for network URLs and is not expected to store `data:` URIs, but this has **not**
  been inspected on a phone (see hardware validation).
- The transport is plain HTTP on the private network, like the rest of the API, so the same rule
  applies: home or phone-hotspot networks only. Never expose the Pi API through a public tunnel.

## Settings (`~/basira/.env`)

| Setting | Default | Range |
|---|---|---|
| `BASIRA_PREVIEW_ENABLED` | `false` | `true` for demonstrations; the app switch still starts off |
| `BASIRA_PREVIEW_MAX_FPS` | `10` | 1–10 |
| `BASIRA_PREVIEW_WIDTH` | `480` | 160–1280 (never upscaled) |
| `BASIRA_PREVIEW_JPEG_QUALITY` | `60` | 30–90 |
| `BASIRA_PREVIEW_STALE_S` | `2.0` | 0.5–10 |

## API

`GET /preview[?after=<frame_id>&session=<session>]` → 200:

```json
{"enabled": true, "session": "9f2c41aa", "stale_after_s": 2.0, "paused": null,
 "frame_id": 1286, "width": 640, "height": 480, "image_width": 480, "image_height": 360,
 "image": "<base64 JPEG>", "bytes": 8773,
 "objects": [{"label": "car", "confidence": 0.81, "bbox": [x1, y1, x2, y2], "track_id": 7,
              "confirmed": true, "direction": "ahead", "priority": "high",
              "source": "coco", "status": "supported"}],
 "frame": {"frame_id": 1286, "inference_ms": 30.0, "processed_at": 1797291578.1},
 "age_s": 0.08, "unchanged": false, "max_fps": 10, "encode_ms": 2.1, "server_time": 1797291578.2}
```

- The box coordinates are in full-frame pixels (`width` x `height`).
- `paused` takes one of these values; with each of them `image` is null:

  | `paused` | Meaning |
  |---|---|
  | `ocr` | reading photographs are being taken or fetched, or the glasses themselves are reading |
  | `ocr_unknown` | the OCR state could not be read (fail closed) |
  | `no_frame` | the detector has not processed a frame yet |
  | `stale` | the last processed frame is older than `BASIRA_PREVIEW_STALE_S` |
  | `camera` | the camera is disconnected, or open but no longer delivering frames |
  | `busy` | another phone's first encode is running; ask again |
  | `invalidated` | the picture was dropped during this encode; ask again |

- `session` changes on every start of the glasses' software. `"unchanged": true` (no image) is
  returned only when both `after` and `session` match the current frame.
- Errors:
  - 401: missing or wrong token;
  - 403 `preview_disabled`;
  - 400: bad `after` or `session`.

## Measurements

Measurements, both of them development-PC results, are in `LIVE_PREVIEW_FINAL_AUDIT.md`:
- the original PC run;
- a re-run with the corrected script, made on loopback, which does not exercise the Wi-Fi.

## Benchmark on the Pi (installed release)

The release is installed in `~/basira/app` with its virtual environment in `~/basira/venv`:

```bash
export BASIRA_API_TOKEN=$(sed -n 's/^BASIRA_API_TOKEN=//p' ~/basira/.env)
cd ~/basira/app
~/basira/venv/bin/python scripts/benchmarks/benchmark_preview.py \
    --base http://127.0.0.1:8765 --seconds 60 --warmup 10 --fps 5 10 --reverse \
    --out ~/basira/data/preview_bench_loopback.json
```

Over the real Wi-Fi, run the same script on a laptop on the glasses' network, with
`--base http://<pi-lan-ip>:8765`. The script needs only `requests`. The complete procedure and the
acceptance criteria are in `LIVE_PREVIEW_FINAL_AUDIT.md`.
