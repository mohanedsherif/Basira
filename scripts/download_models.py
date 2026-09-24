"""
Download model files that are too big or third-party to keep in git.

    python scripts/download_models.py
"""

import sys
import urllib.request
from pathlib import Path

MODELS = Path(__file__).resolve().parents[1] / "models"
ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models"
FILES = {
    # Face recognition (OpenCV YuNet + SFace)
    "face_detection_yunet_2023mar.onnx":
        f"{ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx":
        f"{ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
    # Speaker identification: the WeSpeaker ResNet34-LM model Omi's diarizer uses,
    # exported to ONNX by sherpa-onnx (runs on the Pi without PyTorch)
    "wespeaker_en_voxceleb_resnet34_LM.onnx":
        f"{SHERPA}/wespeaker_en_voxceleb_resnet34_LM.onnx",
}


def main():
    MODELS.mkdir(exist_ok=True)
    ok = True
    for name, url in FILES.items():
        path = MODELS / name
        if path.exists() and path.stat().st_size > 10_000:
            print(f"  have  {name}")
            continue
        print(f"  get   {name} ...", flush=True)
        try:
            tmp = path.with_suffix(".part")
            urllib.request.urlretrieve(url, tmp)
            tmp.replace(path)
        except Exception as e:
            print(f"  FAILED {name}: {e}")
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
