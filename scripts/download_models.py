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
    # Obstacle warning: MiDaS v2.1 small depth model (MIT), run with OpenCV DNN
    "midas_v21_small_256.onnx":
        "https://github.com/isl-org/MiDaS/releases/download/v2_1/model-small.onnx",
    # Piper offline voices. Each ONNX file requires its paired JSON config.
    "piper/en_US-lessac-medium.onnx":
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx",
    "piper/en_US-lessac-medium.onnx.json":
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
    "piper/ar_JO-kareem-medium.onnx":
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/ar/ar_JO/kareem/medium/ar_JO-kareem-medium.onnx",
    "piper/ar_JO-kareem-medium.onnx.json":
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/ar/ar_JO/kareem/medium/ar_JO-kareem-medium.onnx.json",
}


def main():
    MODELS.mkdir(exist_ok=True)
    ok = True
    for name, url in FILES.items():
        path = MODELS / name
        minimum = 10 if name.endswith(".json") else 10_000
        if path.exists() and path.stat().st_size > minimum:
            print(f"  have  {name}")
            continue
        print(f"  get   {name} ...", flush=True)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".part")
            urllib.request.urlretrieve(url, tmp)
            if tmp.stat().st_size <= minimum:
                raise OSError(f"download too small ({tmp.stat().st_size} bytes)")
            tmp.replace(path)
        except Exception as e:
            print(f"  FAILED {name}: {e}")
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
