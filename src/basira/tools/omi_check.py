"""
tools/omi_check.py — First test of Omi Glass with Basira, before switching the service to it.

    python -m basira.tools.omi_check --scan                 # list nearby Omi Glass devices
    python -m basira.tools.omi_check --photos 10 --save omi_last.jpg

Connects with the same camera adapter the service uses (camera/omi.py), receives photos,
and prints what was measured: transfer time per photo, photos per second, battery, and
whether frames are fresh enough for alerts under BASIRA_MAX_FRAME_AGE. Prints only
measured values. Exit code 0 only if at least one photo arrived and decoded.

Stop the Basira service first if it already uses the glasses (one Bluetooth central at a
time), and unpair them from the Omi phone app.
"""

import argparse
import asyncio
import sys
import time

import cv2

from ..config import Config
from ..camera.omi import OMI_SERVICE_UUID, OmiGlassCamera


def scan(seconds):
    try:
        from bleak import BleakScanner
    except ImportError:
        print("bleak is not installed: pip install bleak")
        return 2

    async def run():
        found = await BleakScanner.discover(timeout=seconds, return_adv=True)
        hits = 0
        for address, (dev, adv) in found.items():
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            is_omi = OMI_SERVICE_UUID in uuids or (dev.name or "").lower() == Config.OMI_DEVICE_NAME.lower()
            if is_omi:
                hits += 1
                print(f"  OMI   {address}  name={dev.name!r}  rssi={adv.rssi} dBm")
        print(f"{hits} Omi device(s) among {len(found)} Bluetooth devices seen in {seconds:.0f} s")
        if hits:
            print("Set BASIRA_OMI_ADDRESS=<address> in .env to always use that pair of glasses.")
        return 0 if hits else 1

    return asyncio.run(run())


def check(photos, timeout, save):
    camera = OmiGlassCamera()
    camera.start()
    print(f"Connecting (address {Config.OMI_DEVICE_ADDRESS or 'any'}, timeout {Config.OMI_CONNECT_TIMEOUT:.0f} s)...")
    deadline = time.monotonic() + timeout
    seen, transfers, ages = 0, [], []

    def record():
        # Photos can arrive faster than this loop polls; the camera's own count is the truth,
        # and only the newest photo's figures are sampled.
        nonlocal seen
        if camera.photos_received <= seen:
            return
        seen = camera.photos_received
        frame, _, ts = camera.get_latest(copy=False)
        if frame is None:
            return
        age_ms = round((time.monotonic() - ts) * 1000, 1)
        transfers.append(camera.last_transfer_ms)
        ages.append(age_ms)
        print(f"  photo {seen}: {frame.shape[1]}x{frame.shape[0]}, transfer {camera.last_transfer_ms} ms,"
              f" age when read {age_ms} ms")

    try:
        while time.monotonic() < deadline and camera.photos_received < photos and not camera.fatal:
            record()
            time.sleep(0.02)
        record()
        frame = camera.get_frame()
        info = camera.describe()
        counters = camera.capture_counters()
    finally:
        camera.stop()

    print()
    print(f"Device:            {info['device'] or 'not connected'}")
    print(f"Battery:           {info['battery_percent'] if info['battery_percent'] is not None else 'unknown'} %")
    print(f"Photos received:   {info['photos_received']}  (dropped incomplete: {info['photos_dropped']},"
          f" failed captures: {counters['capture_failures']}, reconnects: {counters['camera_reconnects']})")
    if camera.last_error:
        print(f"Last error:        {camera.last_error}")
    if not info["photos_received"] or not transfers:
        print("RESULT: FAIL - no photo arrived.")
        return 1
    transfers.sort()
    print(f"Transfer time:     median {transfers[len(transfers) // 2]} ms, worst {transfers[-1]} ms")
    print(f"Photos per second: {info['photos_per_second'] if info['photos_per_second'] is not None else 'n/a (need 2+)'}")
    limit_ms = Config.MAX_FRAME_AGE * 1000
    too_old = sum(1 for a in ages if a > limit_ms)
    print(f"Frame age limit:   {limit_ms:.0f} ms (BASIRA_MAX_FRAME_AGE); {too_old} of {len(ages)} photos were older,"
          " and the detector gives no alert from those.")
    if save and frame is not None:
        cv2.imwrite(save, frame)
        print(f"Saved the last photo to {save}: check it is upright and sharp.")
    print("RESULT: PASS - photos arrive and decode." if not too_old else
          "RESULT: PHOTOS OK, BUT TOO SLOW FOR ALERTS at the current frame age limit.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check Omi Glass over Bluetooth before using it in Basira.")
    parser.add_argument("--scan", action="store_true", help="only list nearby Omi devices")
    parser.add_argument("--seconds", type=float, default=10.0, help="scan time (default 10)")
    parser.add_argument("--photos", type=int, default=10, help="photos to receive (default 10)")
    parser.add_argument("--timeout", type=float, default=90.0, help="give up after this many seconds")
    parser.add_argument("--save", default="", help="save the last photo to this .jpg")
    args = parser.parse_args(argv)
    if args.scan:
        return scan(args.seconds)
    return check(args.photos, args.timeout, args.save)


if __name__ == "__main__":
    sys.exit(main())
