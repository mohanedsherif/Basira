# OCR benchmark corpus

`manifest.example.json` lists the categories the benchmark expects (printed English/Arabic,
mixed, handwriting in both scripts, documents, rotated, low light, uneven light, blurred,
wrinkled paper, no text). Copy it to `manifest.json` next to your own photographs.

Do NOT commit the photographs: they can show people, rooms and documents. Keep the corpus on the
capture machine or in an ignored folder, and commit only the result JSON/markdown that
`scripts/evaluation/ocr_benchmark.py` writes.

Capture the photographs with the glasses themselves (the IMX708 still mode) so every provider is
scored on what it would really receive; `GET /ocr/jobs/<id>/image` cannot be used for this after
a job ends (the picture is deleted by design), so take them with
`python scripts/deploy/camera_check.py` or `rpicam-still` while the BASIRA service is stopped.
