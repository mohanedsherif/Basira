"""
camera/omi.py — Omi Glass (XIAO ESP32-S3 Sense) as a Basira camera, over Bluetooth LE.

Used with the permission of Omi. Protocol read from the open-source Omi Glass firmware
(omiGlass/firmware/src, version 2.3.2), not invented:

    service        19B10000-E8F2-537E-4F6C-D104768A1214
    photo data     19B10005-...  notify. One JPEG arrives as numbered pieces:
                     first   [0x00, 0x00, orientation, up to 199 JPEG bytes]
                     next    [index lo, index hi, up to 200 JPEG bytes]
                     end     [0xFF, 0xFF]
    photo control  19B10006-...  write one signed byte: -1 one photo, 0 stop,
                                 5..300 interval (the stock firmware then uses a fixed 30 s)
    battery        0x180F / 0x2A19, percent

Because interval mode is fixed at 30 s, Basira asks for one photo at a time and asks for the
next one as soon as the last piece arrives. Frames are therefore as fast as the Bluetooth
transfer allows (measured on the device only; nothing here assumes a rate).

A frame is stamped with the time its FIRST piece arrived, not its last, so the detector's
stale-frame rule (BASIRA_MAX_FRAME_AGE) sees the transfer delay. The real capture happened a
little earlier still, so the reported age is a lower bound.

bleak (the Bluetooth library) is imported only when this camera opens, like Picamera2.
"""

import asyncio
import queue
import struct
import threading
import time

import cv2
import numpy as np

from ..config import Config
from .frames import CameraUnavailable
from .sources import CaptureCamera

OMI_SERVICE_UUID   = "19b10000-e8f2-537e-4f6c-d104768a1214"
PHOTO_DATA_UUID    = "19b10005-e8f2-537e-4f6c-d104768a1214"
PHOTO_CONTROL_UUID = "19b10006-e8f2-537e-4f6c-d104768a1214"
BATTERY_LEVEL_UUID = "00002a19-0000-1000-8000-00805f9b34fb"

CMD_SINGLE_PHOTO = -1
CMD_STOP         = 0

END_MARKER     = b"\xff\xff"
MAX_PHOTO_BYTES = 1024 * 1024      # a VGA JPEG is tens of kB; anything this large is garbage

# Orientation byte -> cv2 rotation, as the Omi Glass app applies it (0, 90, 180, 270 clockwise).
_ROTATIONS = {
    0: None,
    1: cv2.ROTATE_90_CLOCKWISE,
    2: cv2.ROTATE_180,
    3: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


class OmiPhotoAssembler:
    """Rebuilds JPEGs from photo-data notifications. Pure logic, no Bluetooth.

    A missing or repeated piece drops the whole photo (a JPEG with a hole is useless); pieces
    that arrive before a photo has started are ignored, as the Omi app does.
    """

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._buf = None           # bytearray while a photo is being received
        self._next = 0
        self._orientation = 0
        self._started_at = 0.0
        self.completed = 0
        self.dropped = 0

    @property
    def receiving(self):
        return self._buf is not None

    def feed(self, packet):
        """Returns (jpeg_bytes, orientation, started_at) when a photo completes, else None."""
        packet = bytes(packet)
        if len(packet) < 2:
            return None
        if packet[:2] == END_MARKER and len(packet) == 2:
            if self._buf is None:
                return None
            photo = (bytes(self._buf), self._orientation, self._started_at)
            self._buf = None
            self.completed += 1
            return photo

        index = packet[0] | (packet[1] << 8)
        if index == 0:
            if self._buf is not None:
                self.dropped += 1          # a new photo began before the last one ended
            if len(packet) < 3:
                self._buf = None
                return None
            self._orientation = packet[2]
            self._buf = bytearray(packet[3:])
            self._next = 1
            self._started_at = self._clock()
            return None

        if self._buf is None:
            return None                    # joined in the middle of a photo: wait for the next
        if index != self._next:
            self._buf = None
            self.dropped += 1
            return None
        self._buf += packet[2:]
        self._next += 1
        if len(self._buf) > MAX_PHOTO_BYTES:
            self._buf = None
            self.dropped += 1
        return None


def decode_photo(jpeg, orientation):
    """JPEG bytes -> upright BGR frame, or None if it does not decode."""
    frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return None
    rotation = _ROTATIONS.get(int(orientation))
    return cv2.rotate(frame, rotation) if rotation is not None else frame


class BleakOmiTransport:
    """The real Bluetooth link, through bleak, on its own asyncio loop thread.

    Every method is synchronous so the camera thread can use it like any other device.
    """

    def __init__(self, address="", name="", connect_timeout=15.0):
        try:
            import bleak  # noqa: F401
        except ImportError as e:
            raise CameraUnavailable(
                "bleak is not installed, so Omi Glass cannot be reached over Bluetooth. "
                f"Install it in Basira's venv: pip install bleak ({e})"
            ) from e
        self.address = address.strip()
        self.name = name.strip()
        self.connect_timeout = connect_timeout
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name="omi-ble")
        self._thread.start()
        self._client = None
        self._connected = False
        self.on_photo_packet = None
        self.on_battery = None
        self.device_label = None

    def _call(self, coro, timeout):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    @property
    def is_connected(self):
        return self._connected

    def connect(self):
        self._call(self._connect(), self.connect_timeout * 2 + 5)

    async def _connect(self):
        from bleak import BleakClient, BleakScanner

        if self.address:
            device = await BleakScanner.find_device_by_address(self.address, timeout=self.connect_timeout)
        else:
            wanted = self.name.lower()

            def match(dev, adv):
                uuids = [u.lower() for u in (adv.service_uuids or [])]
                return OMI_SERVICE_UUID in uuids or (wanted and (dev.name or "").lower() == wanted)

            device = await BleakScanner.find_device_by_filter(match, timeout=self.connect_timeout)
        if device is None:
            where = self.address or f"named {self.name!r} or advertising the Omi service"
            raise RuntimeError(f"No Omi Glass found ({where}). Is it on, charged and not paired to a phone?")

        def gone(_client):
            self._connected = False

        client = BleakClient(device, disconnected_callback=gone, timeout=self.connect_timeout)
        await client.connect()
        self._client = client
        self._connected = True
        self.device_label = f"{device.name or 'Omi Glass'} ({device.address})"

        def photo(_sender, data):
            if self.on_photo_packet:
                self.on_photo_packet(bytes(data))

        await client.start_notify(PHOTO_DATA_UUID, photo)
        try:
            level = await client.read_gatt_char(BATTERY_LEVEL_UUID)
            if self.on_battery and level:
                self.on_battery(int(level[0]))

            def battery(_sender, data):
                if self.on_battery and data:
                    self.on_battery(int(data[0]))

            await client.start_notify(BATTERY_LEVEL_UUID, battery)
        except Exception as e:          # battery is a nice-to-have, never a reason to fail
            print(f"[Omi] battery level unavailable: {e}")

    def write_control(self, value):
        self._call(self._write(value), 5.0)

    async def _write(self, value):
        if self._client is None:
            raise RuntimeError("Omi Glass is not connected")
        await self._client.write_gatt_char(PHOTO_CONTROL_UUID, struct.pack("b", value), response=True)

    def disconnect(self):
        try:
            if self._client is not None:
                self._call(self._disconnect(), 10.0)
        finally:
            self._client = None
            self._connected = False
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=2.0)

    async def _disconnect(self):
        client = self._client
        try:
            if client.is_connected:
                await client.write_gatt_char(PHOTO_CONTROL_UUID, struct.pack("b", CMD_STOP), response=True)
        except Exception:
            pass                        # stopping capture only saves the glasses' battery
        await client.disconnect()


def _default_transport():
    return BleakOmiTransport(Config.OMI_DEVICE_ADDRESS, Config.OMI_DEVICE_NAME, Config.OMI_CONNECT_TIMEOUT)


class OmiGlassCamera(CaptureCamera):
    """Omi Glass photos as Basira frames. One photo requested at a time, newest kept."""

    # No lens data and no calibration for this camera: metres would be a guess, so none.
    distance_supported = False

    def __init__(self, transport_factory=None, photo_timeout=None):
        super().__init__("omi-glass")
        self._factory = transport_factory or _default_transport
        self.photo_timeout = Config.OMI_PHOTO_TIMEOUT if photo_timeout is None else photo_timeout
        self._transport = None
        self._assembler = None
        self._photos = queue.Queue(maxsize=1)
        self._captured_at = None
        self._requested = False
        self.battery_percent = None
        self.device_label = None
        self.last_transfer_ms = None     # first piece -> last piece of the newest photo
        self.photos_received = 0
        self._photo_times = []           # monotonic arrival times, for the measured rate

    # ── device ────────────────────────────────────────
    def _open(self):
        self._assembler = OmiPhotoAssembler()
        self._drain()
        self._requested = False
        transport = self._factory()
        transport.on_photo_packet = self._on_packet
        transport.on_battery = self._on_battery
        self._transport = transport
        transport.connect()
        self.device_label = getattr(transport, "device_label", None)
        print(f"[Omi] connected to {self.device_label or 'Omi Glass'}")

    def _close(self):
        transport, self._transport = self._transport, None
        if transport is not None:
            transport.disconnect()

    def _on_battery(self, percent):
        self.battery_percent = percent

    def _on_packet(self, packet):
        photo = self._assembler.feed(packet) if self._assembler else None
        if photo is None:
            return
        try:
            self._photos.put_nowait((photo, time.monotonic()))
        except queue.Full:                     # keep the newest only
            self._drain()
            self._photos.put_nowait((photo, time.monotonic()))

    def _drain(self):
        while True:
            try:
                self._photos.get_nowait()
            except queue.Empty:
                return

    # ── frames ────────────────────────────────────────
    def _read(self):
        transport = self._transport
        if transport is None or not transport.is_connected:
            raise RuntimeError("Omi Glass disconnected")
        if not self._requested:
            transport.write_control(CMD_SINGLE_PHOTO)
            self._requested = True
        try:
            (jpeg, orientation, started_at), arrived_at = self._photos.get(timeout=self.photo_timeout)
        except queue.Empty:
            self._requested = False            # ask again; the glasses may have missed it
            if not transport.is_connected:
                raise RuntimeError("Omi Glass disconnected")
            return None
        self._requested = False
        frame = decode_photo(jpeg, orientation)
        if frame is None:
            return None
        self.last_transfer_ms = round((arrived_at - started_at) * 1000, 1)
        self._captured_at = started_at
        self.photos_received += 1
        self._photo_times = [t for t in self._photo_times if arrived_at - t <= 10.0] + [arrived_at]
        return frame

    def _publish(self, frame):
        super()._publish(frame, captured_at=self._captured_at)

    def describe(self):
        """Measured link figures for /status and /diagnostics. None until measured."""
        times = self._photo_times
        rate = None
        if len(times) >= 2 and times[-1] > times[0]:
            rate = round((len(times) - 1) / (times[-1] - times[0]), 2)
        assembler = self._assembler
        return {
            "device": self.device_label,
            "battery_percent": self.battery_percent,
            "photos_received": self.photos_received,
            "photos_dropped": assembler.dropped if assembler else 0,
            "photos_per_second": rate,
            "last_transfer_ms": self.last_transfer_ms,
            "frames_too_old_for_alerts": (
                self.last_transfer_ms is not None
                and self.last_transfer_ms > Config.MAX_FRAME_AGE * 1000
            ),
        }
