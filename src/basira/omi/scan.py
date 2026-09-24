"""
python -m basira.omi.scan [--photo] [--audio SECONDS] [--address MAC]

Lists nearby Omi devices, then (optionally) connects, saves one Omi Glass
photo to .runtime/omi_photo.jpg and records the mic to .runtime/omi_audio.wav.
Unpair the device from the Omi phone app first — BLE allows one central.
"""

import argparse
import asyncio
import os
import time
import wave

from ..config import Config
from . import protocol as P


async def _list(timeout):
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    rows = []
    for dev, adv in found.values():
        name = adv.local_name or dev.name or ""
        omi = P.OMI_SERVICE in [u.lower() for u in (adv.service_uuids or [])]
        if omi or any(name.lower().startswith(n.lower()) for n in Config.OMI_DEVICE_NAMES):
            rows.append((dev.address, name, adv.rssi))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--address")
    ap.add_argument("--photo", action="store_true")
    ap.add_argument("--audio", type=float, default=0)
    args = ap.parse_args()

    print(f"Scanning {Config.OMI_SCAN_TIMEOUT}s for Omi devices...")
    rows = asyncio.run(_list(Config.OMI_SCAN_TIMEOUT))
    for addr, name, rssi in rows:
        print(f"  {addr}  {name:<16} RSSI {rssi}")
    if not rows:
        print("  none found")
    if not (args.photo or args.audio):
        return

    from .device import OmiDevice
    from .photo import OmiPhotoClient
    dev = OmiDevice(address=args.address)
    photos = OmiPhotoClient(dev)
    pcm = bytearray()
    dev.on_audio(pcm.extend)
    dev.start()
    if not dev.wait_connected(Config.OMI_SCAN_TIMEOUT + 15):
        print("Could not connect.")
        return
    os.makedirs(Config.RUNTIME_DIR, exist_ok=True)

    if args.photo:
        import cv2
        frame = photos.capture()
        if frame is None:
            print("No photo (device has no camera, or timed out).")
        else:
            path = os.path.join(Config.RUNTIME_DIR, "omi_photo.jpg")
            cv2.imwrite(path, frame)
            print(f"Saved {path} ({frame.shape[1]}x{frame.shape[0]})")

    if args.audio:
        pcm.clear()
        print(f"Recording {args.audio:.0f}s from the Omi mic (codec {dev.codec})...")
        time.sleep(args.audio)
        path = os.path.join(Config.RUNTIME_DIR, "omi_audio.wav")
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(P.SAMPLE_RATE)
            wf.writeframes(bytes(pcm))
        print(f"Saved {path} ({len(pcm) / 2 / P.SAMPLE_RATE:.1f}s of audio)")
    dev.stop()


if __name__ == "__main__":
    main()
