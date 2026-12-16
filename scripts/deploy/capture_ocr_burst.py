"""
Take OCR bursts with the glasses' own capture code (the same Picamera2Camera.capture_burst the
reading uses) and MEASURE them: capture time, autofocus time, mode-switch time, how long live
video was interrupted, and whether every photograph is fresh. Saves the JPEGs for the cloud
benchmark (cloud/ocr_backend/benchmark.py).

Run it on the Pi with BASIRA STOPPED (Picamera2 can be opened by one process only):

    python scripts/deploy/capture_ocr_burst.py --name printed_en_sign_01 --out ~/ocr_corpus --bursts 1

Each burst writes <out>/<name>_b<k>_<i>.jpg (i = 1..count) and one line of <out>/bursts.jsonl.
The photographs can show people, rooms and documents: keep them off git (see benchmarks/ocr_corpus).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


def rss_mb():
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        return None
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True, help="file name stem, e.g. printed_en_sign_01")
    ap.add_argument("--out", default=".")
    ap.add_argument("--bursts", type=int, default=1)
    ap.add_argument("--count", type=int, default=None, help="photographs per burst (default BASIRA_OCR_CAPTURE_COUNT)")
    ap.add_argument("--interval-ms", type=int, default=None, help="default BASIRA_OCR_CAPTURE_INTERVAL_MS")
    args = ap.parse_args()

    from basira.camera.sources import create_camera
    from basira.config import Config
    from basira.perception.ocr_capture import assess_burst, encode_jpeg

    count = args.count or Config.OCR_CAPTURE_COUNT
    interval = (Config.OCR_CAPTURE_INTERVAL_MS if args.interval_ms is None else args.interval_ms) / 1000.0
    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    camera = create_camera()
    camera.start()
    try:
        deadline = time.monotonic() + 20
        while camera.get_latest(copy=False)[0] is None:
            if time.monotonic() > deadline or getattr(camera, "fatal", False):
                raise SystemExit(f"No frame from the camera: {camera.last_error}")
            time.sleep(0.05)
        time.sleep(1.0)                                  # let exposure and continuous AF settle
        for k in range(1, args.bursts + 1):
            _, before_id, before_time = camera.get_latest(copy=False)
            started = time.monotonic()
            shots = camera.capture_burst(count, interval)
            capture_ms = int((time.monotonic() - started) * 1000)
            # Live video: the first frame published after the burst, and the gap since the last one before.
            resumed = None
            wait_until = time.monotonic() + 5
            while time.monotonic() < wait_until:
                _, frame_id, published = camera.get_latest(copy=False)
                if frame_id > before_id and published > started:
                    resumed = int((published - before_time) * 1000)
                    break
                time.sleep(0.005)
            per_frame, summary = assess_burst([frame for frame, _ in shots])
            files = []
            for i, (frame, _) in enumerate(shots, 1):
                jpeg, width, height, _ = encode_jpeg(frame, Config.OCR_JPEG_QUALITY, Config.OCR_MAX_IMAGE_BYTES)
                path = out / f"{args.name}_b{k}_{i}.jpg"
                path.write_bytes(jpeg)
                files.append({"file": path.name, "bytes": len(jpeg), "width": width, "height": height})
            info = shots[0][1] if shots else {}
            stamps = [s[1].get("SensorTimestamp") for s in shots]
            record = {
                "name": args.name, "burst": k, "count": len(shots), "interval_ms": int(interval * 1000),
                "capture_ms": capture_ms, "autofocus": info.get("autofocus"), "autofocus_ms": info.get("autofocus_ms"),
                "switch_ms": info.get("switch_ms"), "interruption_ms": info.get("interruption_ms"),
                "live_video_gap_ms": resumed,
                "fresh": all(s[1].get("fresh") for s in shots),
                "timestamps_increasing": all(a < b for a, b in zip(stamps, stamps[1:])) if None not in stamps else None,
                "quality": summary, "frames": per_frame, "files": files, "rss_mb": rss_mb(),
                "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            with (out / "bursts.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"burst {k}: {len(shots)} photographs in {capture_ms} ms | autofocus {record['autofocus']} "
                  f"{record['autofocus_ms']} ms | live video paused {record['interruption_ms']} ms "
                  f"(gap between live frames {resumed} ms) | duplicates {summary['duplicates']} | "
                  f"timestamps increasing {record['timestamps_increasing']}")
            time.sleep(1.0)
    finally:
        camera.stop()


if __name__ == "__main__":
    main()
