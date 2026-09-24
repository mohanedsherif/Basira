"""
Export the YOLO model to NCNN for the Raspberry Pi 5 (much faster than PyTorch on CPU).

    python scripts/export_ncnn.py
Then set Config.MODEL_PATH to models/yolo11n_ncnn_model.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ultralytics import YOLO          # noqa: E402
from basira.config import Config      # noqa: E402

pt = Path(Config.PROJECT_ROOT) / "models" / "yolo11n.pt"
out = YOLO(str(pt)).export(format="ncnn", imgsz=Config.INPUT_SIZE)
print(f"Exported to {out} — set MODEL_PATH to this folder in src/basira/config.py")
