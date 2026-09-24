"""
omi/protocol.py — Omi BLE protocol: UUIDs and packet parsing (no BLE code here,
so it can be unit-tested without hardware).

Adapted from Omi by Based Hardware (MIT), commit 29b3c32:
  UUIDs            app/lib/services/devices/models.dart
  audio framing    sdks/device/PROTOCOL.md, sdks/python/omi/decoder.py
  photo framing    omiGlass/firmware/src/app.cpp,
                   app/lib/services/devices/connectors/omi_connection.dart (performGetImageListener)
  button states    app/lib/services/capture/capture_controller.dart (streamButton)
"""

import struct

OMI_SERVICE      = "19b10000-e8f2-537e-4f6c-d104768a1214"
AUDIO_DATA       = "19b10001-e8f2-537e-4f6c-d104768a1214"   # notify
AUDIO_CODEC      = "19b10002-e8f2-537e-4f6c-d104768a1214"   # read
IMAGE_DATA       = "19b10005-e8f2-537e-4f6c-d104768a1214"   # notify (Omi Glass)
IMAGE_CONTROL    = "19b10006-e8f2-537e-4f6c-d104768a1214"   # write (Omi Glass)
BUTTON_SERVICE   = "23ba7924-0000-1000-7450-346eac492e92"
BUTTON_TRIGGER   = "23ba7925-0000-1000-7450-346eac492e92"   # notify (pendant / DevKit)
BATTERY_SERVICE  = "0000180f-0000-1000-8000-00805f9b34fb"
BATTERY_LEVEL    = "00002a19-0000-1000-8000-00805f9b34fb"

# Audio codec IDs (first byte of AUDIO_CODEC)
CODEC_PCM16      = 0
CODEC_PCM8       = 1
CODEC_OPUS       = 20    # 10 ms frames (DevKit)
CODEC_OPUS_FS320 = 21    # 20 ms frames (Omi CV1, Omi Glass)

AUDIO_HEADER_BYTES = 3   # 2-byte packet number + 1-byte index
SAMPLE_RATE        = 16000
OPUS_MAX_SAMPLES   = 960  # decode buffer bound, not the wire frame size

# IMAGE_CONTROL commands (signed byte)
PHOTO_SINGLE = b"\xff"   # -1: take one photo now
PHOTO_STOP   = b"\x00"

IMAGE_END_MARKER = 0xFFFF
IMAGE_MAX_BYTES  = 200 * 1024

# Button states (uint32 little-endian)
BUTTON_SINGLE_TAP  = 1
BUTTON_DOUBLE_TAP  = 2
BUTTON_LONG_START  = 3
BUTTON_RELEASE     = 5


class AudioDecoder:
    """Omi audio notification → PCM16 LE mono 16 kHz bytes."""

    def __init__(self, codec):
        self.codec = codec
        self._opus = None
        if codec in (CODEC_OPUS, CODEC_OPUS_FS320):
            from opuslib import Decoder   # pip install opuslib + system libopus
            self._opus = Decoder(SAMPLE_RATE, 1)
        elif codec != CODEC_PCM16:
            raise ValueError(f"unsupported Omi audio codec {codec} (need PCM16 or Opus)")

    def decode(self, packet):
        if len(packet) <= AUDIO_HEADER_BYTES:
            return b""
        payload = bytes(packet[AUDIO_HEADER_BYTES:])
        if self._opus is None:
            return payload
        try:
            return self._opus.decode(payload, OPUS_MAX_SAMPLES, decode_fec=False)
        except Exception:
            return b""


class PhotoAssembler:
    """
    Reassembles Omi Glass photo notifications into a JPEG.

    Chunk layout: [index lo][index hi][data...]; chunk 0 has an orientation byte
    before its data (firmware >= 2.1.1); index 0xFFFF ends the image. An
    out-of-order chunk corrupts the image, so it is dropped until the next chunk 0.
    """

    def __init__(self, has_orientation=True):
        self.has_orientation = has_orientation
        self._reset()

    def _reset(self):
        self._buf         = bytearray()
        self._next        = 0
        self._active      = False
        self._orientation = 0

    def feed(self, chunk):
        """Returns (jpeg_bytes, orientation) when an image completes, else None."""
        if len(chunk) < 2:
            return None
        index = chunk[0] | (chunk[1] << 8)

        if index == IMAGE_END_MARKER:
            done = (bytes(self._buf), self._orientation) if self._active and self._buf else None
            self._reset()
            return done

        if index == 0:
            self._reset()
            self._active = True
        if not self._active:
            return None
        if index != self._next:
            self._reset()
            return None

        if index == 0 and self.has_orientation:
            if len(chunk) > 2:
                self._orientation = chunk[2]
            self._buf += chunk[3:]
        else:
            self._buf += chunk[2:]
        self._next += 1

        if len(self._buf) > IMAGE_MAX_BYTES:
            self._reset()
        return None


def parse_button(value):
    """Button notification → state int, or None if malformed."""
    if len(value) < 4:
        return None
    return struct.unpack_from("<I", bytes(value[:4]))[0]


def orientation_degrees(value):
    """Omi ImageOrientation (0..3) → clockwise rotation in degrees."""
    return {0: 0, 1: 90, 2: 180, 3: 270}.get(value, 0)
