"""
Computer vision on the camera frames.

  detector  DetectorThread — YOLO objects, danger zone, colour / emotion / currency alerts
  faces     FaceEngine + FaceWatcher — offline face recognition (YuNet + SFace)
  geometry  direction and distance of a box, in words
  color, currency, emotion   per-box heuristics used by the detector
"""
