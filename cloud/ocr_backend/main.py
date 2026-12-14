"""Entry point: uvicorn main:app --host 0.0.0.0 --port 8080 (settings from the environment)."""

import logging

from basira_cloud_ocr.app import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
app = create_app()
