"""Serve the REAL backend app with OpenAI replaced by a scripted stand-in, for the end-to-end
contract test (tests/test_mobile_ocr_contract.py in the repository root):

    python tests/serve_with_fake_openai.py <port> <phone token>

The stand-in answers "Platform 3 / رصيف ٣" only if the request holds exactly three different
images, so the test also proves that the three photographs arrived in one call. For tests only:
nothing here can reach OpenAI.
"""

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from basira_cloud_ocr.app import create_app          # noqa: E402
from basira_cloud_ocr.settings import Settings       # noqa: E402


class CountingFakeOpenAI:
    def __init__(self):
        self.responses = SimpleNamespace(create=self.create)

    def create(self, **kwargs):
        images = [c["image_url"] for c in kwargs["input"][0]["content"] if c["type"] == "input_image"]
        if len(images) == 3 and len(set(images)) == 3 and kwargs.get("store") is False:
            answer = {"status": "completed", "uncertain": False,
                      "lines": [{"text": "Platform 3", "language": "en"}, {"text": "رصيف ٣", "language": "ar"}]}
        else:
            answer = {"status": "inconsistent_images", "uncertain": True, "lines": []}
        text = json.dumps(answer, ensure_ascii=False)
        return SimpleNamespace(status="completed", output=[], output_text=text, model="fake-for-tests",
                               usage=SimpleNamespace(input_tokens=0, output_tokens=0))


if __name__ == "__main__":
    port, token = int(sys.argv[1]), sys.argv[2]
    settings = Settings(openai_api_key="not-used-by-the-stand-in",
                        client_token_digests=frozenset({hashlib.sha256(token.encode()).hexdigest()}))
    app = create_app(settings, client_factory=CountingFakeOpenAI)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
