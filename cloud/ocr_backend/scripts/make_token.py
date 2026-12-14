"""Print a new phone token (give it to the app once) and its SHA-256 (put it in the server's
BASIRA_OCR_CLIENT_TOKEN_SHA256). The server stores only the digest; remove it to revoke.

    python scripts/make_token.py            # 43 characters, for pasting
    python scripts/make_token.py --short    # 23 characters (e.g. k7m2p-9xq4r-t8w3n-b6c5d, ~100 bits),
                                            # easier to type by hand on a phone; lowercase, no 0/o/1/l
"""

import hashlib
import secrets
import sys

ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"          # 32 symbols: 5 bits each, nothing ambiguous

if "--short" in sys.argv[1:]:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(20))
    token = "-".join(raw[i:i + 5] for i in range(0, 20, 5))
else:
    token = secrets.token_urlsafe(32)
print("Phone token (enter in the app, keep secret):", token)
print("Server digest (BASIRA_OCR_CLIENT_TOKEN_SHA256):", hashlib.sha256(token.encode()).hexdigest())
