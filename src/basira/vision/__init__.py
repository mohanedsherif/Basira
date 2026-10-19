"""
Computer vision on the camera frames.

  detector  DetectorThread — YOLO objects, danger zone, colour / emotion / currency alerts
  faces     FaceEngine + FaceWatcher — offline face recognition (YuNet + SFace)
  obstacles DepthEstimator + ObstacleMonitor — MiDaS depth → "Stop! Obstacle ahead"
  geometry  direction and distance of a box / depth-map zone, in words
  ocr_service, ocr_engines, text_preprocessing, text_layout
            offline text reading: capture → quality → preprocessing → Tesseract → reading order
  color, currency, emotion   per-box heuristics used by the detector
"""
