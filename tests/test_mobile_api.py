import base64
import json
import urllib.error
import urllib.request

import cv2
import numpy as np
import pytest

from basira.api.mobile import MobileApi, MobileApiServer, decode_image


class FakeFaces:
    def __init__(self, results=("ok",)):
        self.results = list(results)
        self.saved, self.shapes = [], []

    def enroll(self, frame, name):
        self.shapes.append(frame.shape)
        result = self.results.pop(0) if self.results else "ok"
        if result == "ok":
            self.saved.append(name)
        return result

    def names(self):
        return sorted(set(self.saved))

    def people(self):
        return [(n, self.saved.count(n), 1.0) for n in self.names()]

    def thumbnail(self, name):
        return b"\xff\xd8jpeg" if name in self.saved else None

    def forget(self, name):
        n = self.saved.count(name)
        self.saved = [s for s in self.saved if s != name]
        return n


def jpeg_b64(w=2000, h=1500):
    img = np.full((h, w, 3), 128, np.uint8)
    return base64.b64encode(cv2.imencode(".jpg", img)[1].tobytes()).decode()


@pytest.fixture
def api():
    return MobileApi(FakeFaces(), code="ABCD2345")


def body(resp):
    return json.loads(resp[2])


def test_pairing_code_check(api):
    assert api.authorized("Bearer ABCD2345")
    assert api.authorized("Bearer abcd2345")          # typed in lower case on the phone
    assert not api.authorized("Bearer WRONG")
    assert not api.authorized(None)


def test_add_list_photo_delete(api):
    status, _, data = api.handle("POST", "/api/faces", {}, {"name": "  Ahmed  Ali ", "image": jpeg_b64()})
    assert status == 200 and json.loads(data)["result"] == "ok"
    assert max(api.faces.shapes[0][:2]) == 1280                # big phone photo downscaled
    assert body(api.handle("GET", "/api/faces", {}, {}))["people"][0]["name"] == "Ahmed Ali"
    assert api.handle("GET", "/api/faces/photo", {"name": "Ahmed Ali"}, {})[1] == "image/jpeg"
    assert body(api.handle("DELETE", "/api/faces", {"name": "Ahmed Ali"}, {})) == {"removed": 1}
    assert api.handle("GET", "/api/faces/photo", {"name": "Ahmed Ali"}, {})[0] == 404


def test_sideways_photo_is_retried_rotated():
    api = MobileApi(FakeFaces(results=["no_face", "ok"]), code="X")
    status, _, _ = api.handle("POST", "/api/faces", {}, {"name": "Mona", "image": jpeg_b64(300, 200)})
    assert status == 200
    assert api.faces.shapes == [(200, 300, 3), (300, 200, 3)]


def test_enroll_problem_is_explained():
    api = MobileApi(FakeFaces(results=["many"]), code="X")
    status, _, data = api.handle("POST", "/api/faces", {}, {"name": "Mona", "image": jpeg_b64(300, 200)})
    assert status == 422 and "only this person" in json.loads(data)["message"]


def test_bad_input(api):
    with pytest.raises(ValueError):
        api.handle("POST", "/api/faces", {}, {"name": "", "image": jpeg_b64()})
    with pytest.raises(ValueError):
        decode_image(base64.b64encode(b"not an image").decode())


def test_capture_needs_glasses(api):
    assert api.handle("POST", "/api/faces/capture", {}, {"name": "Ahmed"})[0] == 503


def test_http_roundtrip_requires_code(api):
    server = MobileApiServer(api, host="127.0.0.1", port=0)
    server.start()
    base = f"http://127.0.0.1:{server.server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"{base}/api/info")
        assert e.value.code == 401
        req = urllib.request.Request(
            f"{base}/api/faces", method="POST",
            data=json.dumps({"name": "Sara", "image": jpeg_b64(400, 300)}).encode(),
            headers={"Authorization": "Bearer ABCD2345", "Content-Type": "application/json"})
        assert json.load(urllib.request.urlopen(req))["result"] == "ok"
        req = urllib.request.Request(f"{base}/api/info", headers={"Authorization": "Bearer ABCD2345"})
        assert json.load(urllib.request.urlopen(req)) == {"name": "Basira", "faces": 1, "camera": False}
    finally:
        server.stop()


def test_negative_content_length_is_rejected(api):
    import socket
    server = MobileApiServer(api, host="127.0.0.1", port=0)
    server.start()
    try:
        with socket.create_connection(("127.0.0.1", server.server.server_address[1]), timeout=5) as s:
            s.sendall(b"POST /api/faces HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer ABCD2345\r\n"
                      b"Content-Length: -1\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.0 400")   # answered, not stuck reading
    finally:
        server.stop()
