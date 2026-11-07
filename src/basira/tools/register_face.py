"""Enroll a consenting person from the configured camera.

Usage: python -m basira.tools.register_face "Ahmed" "أحمد"
"""

import argparse
import time

from ..camera.sources import create_camera
from ..perception.face_recognizer import FaceRecognizer


def main():
    parser = argparse.ArgumentParser(description="Enroll a face locally using YuNet + SFace.")
    parser.add_argument("name_en", help="Name to announce in English")
    parser.add_argument("name_ar", help="Name to announce in Arabic")
    parser.add_argument("--frames", type=int, default=15, help="Usable face frames to average (default: 15)")
    args = parser.parse_args()
    if not 10 <= args.frames <= 20:
        parser.error("--frames must be between 10 and 20")

    recognizer = FaceRecognizer()
    if not recognizer.available:
        parser.error(recognizer.unavailable_reason)

    stream = create_camera()
    samples, last_id = [], -1
    deadline = time.monotonic() + 90
    print("Look at the camera and slowly turn your head. Capturing valid face frames...")
    stream.start()
    try:
        while len(samples) < args.frames and time.monotonic() < deadline:
            frame, frame_id = stream.get_frame_with_id()
            if frame is None or frame_id == last_id:
                time.sleep(0.03)
                continue
            last_id = frame_id
            embedding = recognizer.embedding(frame)
            if embedding is not None:
                samples.append(embedding)
                print(f"[Face] Captured {len(samples)}/{args.frames}")
            time.sleep(0.05)
    finally:
        stream.stop()

    if len(samples) < 10:
        raise SystemExit("Enrollment failed: fewer than 10 usable face frames were captured.")
    path = recognizer.save_enrollment(args.name_en, args.name_ar, samples)
    print(f"Saved {len(samples)} averaged local embeddings to {path}")


if __name__ == "__main__":
    main()
