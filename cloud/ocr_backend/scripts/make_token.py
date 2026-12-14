"""Print a new phone token (give it to the app once) and its SHA-256 (put it in the server's
BASIRA_OCR_CLIENT_TOKEN_SHA256). The server stores only the digest; remove it to revoke."""

import hashlib
import secrets

token = secrets.token_urlsafe(32)
print("Phone token (enter in the app, keep secret):", token)
print("Server digest (BASIRA_OCR_CLIENT_TOKEN_SHA256):", hashlib.sha256(token.encode()).hexdigest())
