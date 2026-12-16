"""
Hand the local test CA's PUBLIC certificate to the iPhone once, over the home Wi-Fi:

    .venv\\Scripts\\python scripts\\share_ca_once.py --host 192.168.100.201 --ca "%LOCALAPPDATA%\\mkcert\\rootCA.pem"

Open the printed address in Safari on the iPhone. It serves this one file, exits after the first
complete download (or after 5 minutes), and refuses any file that holds a private key, so the CA
key (rootCA-key.pem) can never be sent by mistake. Compare the SHA-256 it prints with the one
iOS shows (Settings > General > About > Certificate Trust Settings, or the profile's details).
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

NAME = "basira-local-ca.crt"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", required=True, help="this PC's Wi-Fi IPv4 address")
    ap.add_argument("--ca", type=Path, required=True, help="the CA certificate (rootCA.pem), never its key")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)

    if not ipaddress.ip_address(args.host).is_private:
        raise SystemExit("Use this PC's private Wi-Fi address")
    text = args.ca.read_text(encoding="ascii")
    if "PRIVATE KEY" in text or "key" in args.ca.name.lower():
        raise SystemExit("That file holds a private key. Give rootCA.pem, never rootCA-key.pem.")
    if text.count("BEGIN CERTIFICATE") != 1:
        raise SystemExit("Expected exactly one PEM certificate")
    der = ssl.PEM_cert_to_DER_cert(text)
    fingerprint = hashlib.sha256(der).hexdigest().upper()

    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            print(f"{self.client_address[0]} {fmt % a}")

        def do_GET(self):
            if self.path != f"/{NAME}":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-x509-ca-cert")
            self.send_header("Content-Length", str(len(der)))
            self.send_header("Content-Disposition", f'attachment; filename="{NAME}"')
            self.end_headers()
            self.wfile.write(der)
            done.set()

    server = HTTPServer((args.host, args.port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"On the iPhone, open in Safari:  http://{args.host}:{args.port}/{NAME}")
    print("SHA-256 (compare on the iPhone):", " ".join(fingerprint[i:i + 2] for i in range(0, 64, 2)))
    finished = done.wait(timeout=300)
    server.shutdown()
    print("Sent once; stopped." if finished else "Nothing was downloaded in 5 minutes; stopped.")


if __name__ == "__main__":
    main()
