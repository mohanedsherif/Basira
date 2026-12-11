"""On-demand Arabic/English scene OCR using EasyOCR."""

from __future__ import annotations

from dataclasses import dataclass
import re

import cv2
import numpy as np

from ..config import Config

# EasyOCR weights for ["ar", "en"]: the CRAFT text detector and the Arabic(+English) recogniser.
OCR_MODEL_FILES = ("craft_mlt_25k.pth", "arabic.pth")

_ARABIC_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff]")


@dataclass(frozen=True)
class OcrLine:
    text: str
    language: str  # "ar" or "en"


class OcrReader:
    """Lazy EasyOCR wrapper: importing Basira does not import PyTorch or OCR models."""

    def __init__(self):
        self._reader = None

    def _load(self):
        if self._reader is not None:
            return
        try:
            import easyocr
        except ImportError as exc:
            raise RuntimeError("EasyOCR is not installed. Run: python -m pip install --no-deps easyocr") from exc
        model_dir = Config.MODELS_DIR / "easyocr"     # deployed with the other models, for offline use
        # Offline-first: the weights must already be deployed. EasyOCR would otherwise fetch them
        # from the internet on first use (slow, unavailable outdoors, and unverified).
        missing = [name for name in OCR_MODEL_FILES if not (model_dir / name).is_file()]
        if missing:
            raise RuntimeError(f"OCR models missing in {model_dir}: {', '.join(missing)}. Deploy the full "
                               "edition models (scripts/deploy/build_release.py); BASIRA never downloads them.")
        try:
            # cpu=True is more predictable on Raspberry Pi and avoids a CUDA setup.
            self._reader = easyocr.Reader(
                ["ar", "en"], gpu=False, verbose=False, model_storage_directory=str(model_dir),
                download_enabled=False,
            )
        except FileNotFoundError as exc:      # present but rejected by EasyOCR (e.g. checksum mismatch)
            raise RuntimeError(f"OCR models in {model_dir} are unusable: {exc}") from exc

    @staticmethod
    def _prepare(image):
        """Improve uneven small print without changing the original capture."""
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        contrast = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
        # Correct modest document skew. Large angles are left to EasyOCR's scene
        # detector because a sign seen at perspective can otherwise be over-rotated.
        binary = cv2.threshold(contrast, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
        points = cv2.findNonZero(binary)
        if points is None or len(points) < 50:
            return contrast
        angle = cv2.minAreaRect(points)[-1]
        angle = 90 + angle if angle < -45 else angle
        if abs(angle) > 15:
            return contrast
        h, w = contrast.shape
        matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        return cv2.warpAffine(contrast, matrix, (w, h), flags=cv2.INTER_CUBIC,
                              borderMode=cv2.BORDER_REPLICATE)

    @staticmethod
    def _language(text):
        return "ar" if _ARABIC_RE.search(text) else "en"

    @staticmethod
    def _lines(words):
        """Group EasyOCR word boxes into visual lines, respecting Arabic RTL order."""
        if not words:
            return []
        heights = [max(1.0, max(p[1] for p in box) - min(p[1] for p in box)) for box, _, _ in words]
        tolerance = max(12.0, float(np.median(heights)) * 0.65)
        ordered = sorted(words, key=lambda item: sum(p[1] for p in item[0]) / 4)
        rows = []
        for item in ordered:
            center_y = sum(p[1] for p in item[0]) / 4
            if rows and abs(center_y - rows[-1][0]) <= tolerance:
                rows[-1][1].append(item)
                rows[-1] = ((rows[-1][0] * (len(rows[-1][1]) - 1) + center_y) / len(rows[-1][1]), rows[-1][1])
            else:
                rows.append((center_y, [item]))

        lines = []
        for _, row in rows:
            raw_text = " ".join(text for _, text, _ in row).strip()
            language = OcrReader._language(raw_text)
            row.sort(key=lambda item: sum(p[0] for p in item[0]) / 4, reverse=(language == "ar"))
            text = " ".join(word for _, word, _ in row).strip()
            if text:
                lines.append(OcrLine(text, language))
        return lines

    def read(self, image):
        self._load()
        results = self._reader.readtext(self._prepare(image), detail=1, paragraph=False)
        words = [(box, text.strip(), float(confidence)) for box, text, confidence in results
                 if text.strip() and confidence >= Config.OCR_MIN_CONFIDENCE]
        return self._lines(words)
