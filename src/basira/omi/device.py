"""
omi/device.py — One BLE connection to an Omi device (Omi Glass, pendant, DevKit),
shared by the audio source, the photo client and the button/battery controls.

bleak runs on a private asyncio loop in a background thread; everything public
here is thread-safe and non-blocking. Reconnects automatically, like
camera/mjpeg.py does for the WiFi camera.
"""

import asyncio
import threading

from ..config import Config
from . import protocol as P

_device = None
_device_lock = threading.Lock()


def get_device():
    """The process-wide OmiDevice (created on first use, not started)."""
    global _device
    with _device_lock:
        if _device is None:
            _device = OmiDevice()
        return _device


class OmiDevice:
    def __init__(self, address=None, names=None):
        self.address      = address or Config.OMI_DEVICE_ADDRESS
        self.names        = tuple(n.lower() for n in (names or Config.OMI_DEVICE_NAMES))
        self.name         = None
        self.codec        = None
        self.battery      = None
        self.has_camera   = False
        self.has_button   = False    # pendant / DevKit: True; Omi Glass has no button characteristic
        self._audio_cbs   = []
        self._photo_cbs   = []
        self._button_cbs  = []
        self._battery_cbs = []
        self._connection_cbs = []
        self._client      = None
        self._loop        = None
        self._running     = False
        self._started     = False
        self._connected   = threading.Event()
        self._lock        = threading.Lock()

    # ── Listeners (register before or after start) ──

    def on_audio(self, cb):   self._audio_cbs.append(cb)     # cb(pcm16_bytes)
    def on_photo(self, cb):   self._photo_cbs.append(cb)     # cb(jpeg_bytes, orientation)
    def on_button(self, cb):  self._button_cbs.append(cb)    # cb(state_int)
    def on_battery(self, cb): self._battery_cbs.append(cb)   # cb(percent)
    def on_connection(self, cb): self._connection_cbs.append(cb)   # cb(connected_bool)

    def remove_audio(self, cb):
        if cb in self._audio_cbs:
            self._audio_cbs.remove(cb)

    # ── Lifecycle ──

    def start(self):
        with self._lock:
            if self._started:
                return
            self._started = True
            self._running = True
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True, name="omi-ble").start()
        asyncio.run_coroutine_threadsafe(self._run(), self._loop)

    def stop(self):
        self._running = False
        if self._loop and self._client:
            asyncio.run_coroutine_threadsafe(self._client.disconnect(), self._loop)

    def is_connected(self):
        return self._connected.is_set()

    def wait_connected(self, timeout=None):
        return self._connected.wait(timeout)

    def request_photo(self):
        """Ask Omi Glass for one photo; it arrives via on_photo. False if not possible."""
        if not (self.is_connected() and self.has_camera):
            return False
        asyncio.run_coroutine_threadsafe(
            self._client.write_gatt_char(P.IMAGE_CONTROL, P.PHOTO_SINGLE, response=True),
            self._loop)
        return True

    # ── BLE ──

    async def _find(self):
        from bleak import BleakScanner
        if self.address:
            return await BleakScanner.find_device_by_address(
                self.address, timeout=Config.OMI_SCAN_TIMEOUT)
        found = await BleakScanner.discover(timeout=Config.OMI_SCAN_TIMEOUT, return_adv=True)
        for dev, adv in found.values():
            name = (adv.local_name or dev.name or "").lower()
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            if P.OMI_SERVICE in uuids or any(name.startswith(n) for n in self.names):
                return dev
        return None

    async def _run(self):
        from bleak import BleakClient
        while self._running:
            try:
                dev = await self._find()
                if dev is None:
                    print("[Omi] No Omi device found — is it on and not paired to the phone app?")
                    await asyncio.sleep(3)
                    continue
                self.name = dev.name
                print(f"[Omi] Connecting to {dev.name} ({dev.address})")
                disconnected = asyncio.Event()
                async with BleakClient(dev, disconnected_callback=lambda _c, ev=disconnected: ev.set()) as client:
                    self._client = client
                    await self._subscribe(client)
                    self._connected.set()
                    self._notify_connection(True)
                    print(f"[Omi] Connected — codec {self.codec}, camera: {self.has_camera}, "
                          f"button: {self.has_button}, battery: {self.battery}%")
                    while self._running and not disconnected.is_set():
                        try:
                            await asyncio.wait_for(disconnected.wait(), timeout=60)
                        except asyncio.TimeoutError:
                            await self._read_battery(client)
            except Exception as e:
                print(f"[Omi] Error: {e} — reconnecting in 2s...")
            finally:
                was_connected = self._connected.is_set()
                self._connected.clear()
                self._client = None
                if was_connected:
                    self._notify_connection(False)   # e.g. cancel a button press in progress
            if self._running:
                await asyncio.sleep(2)

    def _notify_connection(self, connected):
        for cb in list(self._connection_cbs):
            try:
                cb(connected)
            except Exception as e:
                print(f"[Omi] Connection listener error: {e}")

    async def _subscribe(self, client):
        services = client.services

        if services.get_characteristic(P.AUDIO_DATA):
            raw = await client.read_gatt_char(P.AUDIO_CODEC)
            self.codec = raw[0] if raw else P.CODEC_PCM16
            decoder = P.AudioDecoder(self.codec)

            def audio(_s, data):
                pcm = decoder.decode(data)
                if pcm:
                    for cb in list(self._audio_cbs):
                        cb(pcm)
            await client.start_notify(P.AUDIO_DATA, audio)

        self.has_camera = services.get_characteristic(P.IMAGE_DATA) is not None
        if self.has_camera:
            assembler = P.PhotoAssembler()

            def image(_s, data):
                done = assembler.feed(data)
                if done:
                    for cb in list(self._photo_cbs):
                        cb(*done)
            await client.start_notify(P.IMAGE_DATA, image)
            await client.write_gatt_char(P.IMAGE_CONTROL, P.PHOTO_STOP, response=True)

        self.has_button = services.get_characteristic(P.BUTTON_TRIGGER) is not None
        if self.has_button:
            def button(_s, data):
                state = P.parse_button(data)
                if state is not None:
                    for cb in list(self._button_cbs):
                        cb(state)
            await client.start_notify(P.BUTTON_TRIGGER, button)

        await self._read_battery(client)

    async def _read_battery(self, client):
        if not client.services.get_characteristic(P.BATTERY_LEVEL):
            return
        try:
            self.battery = (await client.read_gatt_char(P.BATTERY_LEVEL))[0]
        except Exception:
            return
        for cb in list(self._battery_cbs):
            cb(self.battery)

