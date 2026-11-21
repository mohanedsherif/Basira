"""Pair a phone with the running Basira service, without typing or showing the API token.

    basira-pair            (or: python -m basira.tools.pair)

Opens a short pairing window in the running service and prints a 6-digit PIN and the address
to enter in the Basira app. The app exchanges the PIN for the token over the local network.
Run it on the glasses (it talks to the service on 127.0.0.1 with the token from ~/basira/.env).
The token itself is never printed.
"""

from __future__ import annotations

import argparse
import socket
import sys

import requests

from ..config import Config


def lan_addresses():
    """This machine's private IPv4 address(es) the phone can reach. No packet is sent: a UDP
    'connect' only asks the kernel which interface would be used."""
    found = []
    for probe in ("192.0.2.1", "10.255.255.255"):          # TEST-NET-1, a private address
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((probe, 9))
                address = s.getsockname()[0]
        except OSError:
            continue
        if address not in found and not address.startswith("127."):
            found.append(address)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)
    if not Config.API_TOKEN:
        print("BASIRA_API_TOKEN is not set (see ~/basira/.env); the API cannot be paired.")
        return 1
    url = f"http://127.0.0.1:{Config.API_PORT}/pairing/start"
    try:
        reply = requests.post(url, headers={"Authorization": f"Bearer {Config.API_TOKEN}"}, timeout=5)
    except requests.RequestException:
        print(f"The Basira service is not running or its API is off (nothing answers on port {Config.API_PORT}).")
        print("Start it with: sudo systemctl start basira")
        return 1
    if reply.status_code != 200:
        print(f"The service refused to open pairing (HTTP {reply.status_code}).")
        return 1
    opened = reply.json()
    addresses = lan_addresses()
    print("In the Basira app, enter:")
    if addresses:
        for address in addresses:
            print(f"  Address:      {address}")
    else:
        print("  Address:      (no network address found: is Wi-Fi connected?)")
    if str(Config.API_HOST).strip().lower() in ("", "localhost", "127.0.0.1"):
        print("  NOTE: the API only listens on this machine (BASIRA_API_HOST). Set BASIRA_API_HOST=lan.")
    print(f"  Pairing code: {opened['pin']}")
    print(f"The code works once, for {opened['expires_in']:g} seconds. Use it on a private network only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
