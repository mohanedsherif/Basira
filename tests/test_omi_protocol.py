import struct

import cv2
import numpy as np
import pytest

from basira.omi import protocol as P
from basira.omi.photo import decode_photo


def _chunks(jpeg, orientation=0):
    """Split a JPEG exactly like omiGlass firmware app.cpp does."""
    out = [bytes([0, 0, orientation]) + jpeg[:199]]
    pos, idx = 199, 1
    while pos < len(jpeg):
        out.append(struct.pack("<H", idx) + jpeg[pos:pos + 200])
        pos += 200
        idx += 1
    out.append(b"\xff\xff")
    return out


def _jpeg(w=64, h=32):
    img = np.zeros((h, w, 3), np.uint8)
    img[:, : w // 2] = (0, 0, 255)
    return cv2.imencode(".jpg", img)[1].tobytes()


def test_photo_reassembly_roundtrip():
    jpeg = _jpeg()
    a = P.PhotoAssembler()
    results = [a.feed(c) for c in _chunks(jpeg, orientation=2)]
    assert results[:-1] == [None] * (len(results) - 1)
    assert results[-1] == (jpeg, 2)


def test_photo_out_of_order_is_dropped_then_recovers():
    jpeg = _jpeg(200, 200)
    chunks = _chunks(jpeg)
    assert len(chunks) > 3
    a = P.PhotoAssembler()
    bad = [chunks[0], chunks[2]] + chunks[3:]
    assert all(a.feed(c) is None for c in bad)       # corrupt image never emitted
    assert [a.feed(c) for c in chunks][-1] == (jpeg, 0)


def test_photo_ignores_data_before_first_chunk():
    a = P.PhotoAssembler()
    assert a.feed(struct.pack("<H", 5) + b"junk") is None
    assert a.feed(b"\xff\xff") is None


def test_decode_photo_applies_orientation():
    frame = decode_photo(_jpeg(64, 32), orientation=1)   # 90° clockwise
    assert frame.shape[:2] == (64, 32)


def test_audio_pcm_strips_header():
    d = P.AudioDecoder(P.CODEC_PCM16)
    assert d.decode(b"\x01\x00\x00" + b"\x10\x20\x30\x40") == b"\x10\x20\x30\x40"
    assert d.decode(b"\x01\x00\x00") == b""


def test_audio_rejects_unknown_codec():
    with pytest.raises(ValueError):
        P.AudioDecoder(10)


def test_audio_opus_roundtrip():
    opuslib = pytest.importorskip("opuslib")
    try:
        enc = opuslib.Encoder(16000, 1, opuslib.APPLICATION_VOIP)
    except Exception as e:                      # libopus missing on this machine
        pytest.skip(str(e))
    tone = (np.sin(np.arange(320) / 5) * 8000).astype("<i2").tobytes()   # 20 ms
    packet = b"\x00\x00\x00" + enc.encode(tone, 320)
    pcm = P.AudioDecoder(P.CODEC_OPUS_FS320).decode(packet)
    assert len(pcm) == 320 * 2


def test_parse_button():
    assert P.parse_button(struct.pack("<I", 2)) == P.BUTTON_DOUBLE_TAP
    assert P.parse_button(b"\x01") is None
