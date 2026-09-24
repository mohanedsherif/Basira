"""
Manage the people Basira recognises (for a caregiver setting up the glasses).

    python -m basira.tools.faces list
    python -m basira.tools.faces add "Ahmed" photo1.jpg photo2.jpg   # 2-3 clear photos work best
    python -m basira.tools.faces remove "Ahmed"
    python -m basira.tools.faces test group_photo.jpg                # who does Basira see here?

Faces are stored only on this device (Config.FACES_DB_PATH).
"""

import argparse
import sys

import cv2

from ..config import Config
from ..vision.faces import ENROLL_OK, FaceEngine

REASONS = {
    "no_face":   "no face found",
    "too_small": f"face smaller than {Config.FACE_MIN_SIZE}px — use a closer photo",
    "many":      "several faces of similar size — crop the photo to one person",
}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m basira.tools.faces",
                                 description="Manage faces Basira recognises.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    add = sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("images", nargs="+")
    rm = sub.add_parser("remove")
    rm.add_argument("name")
    test = sub.add_parser("test")
    test.add_argument("image")
    args = ap.parse_args(argv)

    if not FaceEngine.available():
        print("Face models missing. Run: python scripts/download_models.py")
        return 1
    engine = FaceEngine()
    try:
        if args.cmd == "list":
            names = engine.names()
            print("\n".join(names) if names else "No faces saved yet.")
        elif args.cmd == "add":
            saved = 0
            for path in args.images:
                img = cv2.imread(path)
                if img is None:
                    print(f"  {path}: cannot read image")
                    continue
                result = engine.enroll(img, args.name)
                print(f"  {path}: {'saved' if result == ENROLL_OK else REASONS[result]}")
                saved += result == ENROLL_OK
            print(f"{saved} photo(s) saved for {args.name}")
            return 0 if saved else 1
        elif args.cmd == "remove":
            n = engine.forget(args.name)
            print(f"Removed {n} photo(s) of {args.name}" if n else f"No one called {args.name}")
        elif args.cmd == "test":
            img = cv2.imread(args.image)
            if img is None:
                print("Cannot read image")
                return 1
            matches = engine.identify(img)
            if not matches:
                print("No faces found.")
            for m in matches:
                who = m.name or "unknown"
                print(f"  {who:<16} {m.dir_en:<14} similarity {m.score:.2f}  box {m.box}")
    finally:
        engine.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
