"""
Run the backend on this PC for a local test with the phone: HTTPS on the home Wi-Fi only.

    .venv\\Scripts\\python run_local.py --host 192.168.1.20 --cert %USERPROFILE%\\basira-local-tls\\basira-ocr.pem ^
        --key %USERPROFILE%\\basira-local-tls\\basira-ocr-key.pem

- The OpenAI key is asked for with hidden input (or taken from OPENAI_API_KEY if it is already set)
  and kept in this process's memory only: not on disk, not in the shell history, never printed.
- It listens on one private (LAN) address, never 0.0.0.0 or a public address, and only with TLS.
  127.0.0.1 may run without TLS, for checks from this PC.
- Every reading needs a phone token (BASIRA_OCR_CLIENT_TOKEN_SHA256, from scripts/make_token.py).
- --no-openai starts without a key: the phone can test TLS and its token (an authorised reading
  answers 503 not_configured) and nothing is sent to OpenAI.
- Before serving, the key and the model are checked with one free call (GET /v1/models/<model>).

Stop with Ctrl+C. The rate limits of the real service apply (6 a minute, 300 a day by default).
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from basira_cloud_ocr import settings as settings_module   # noqa: E402


def check_host(host, has_tls):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise SystemExit(f"--host must be an IP address of this PC, not {host!r}")
    if address.is_unspecified:
        raise SystemExit("--host 0.0.0.0 listens everywhere; give this PC's Wi-Fi address (ipconfig)")
    if address.is_loopback:
        return
    if not address.is_private:
        raise SystemExit(f"{host} is not a private (home network) address; this script is for local tests only")
    if not has_tls:
        raise SystemExit("A Wi-Fi address needs --cert and --key: the phone token must never travel unencrypted")


def check_openai(settings):
    """One free request: is the key accepted, and may it use the model?"""
    import openai
    client = openai.OpenAI(api_key=settings.openai_api_key, timeout=15, max_retries=0)
    try:
        model = client.models.retrieve(settings.model)
    except openai.AuthenticationError:
        raise SystemExit("OpenAI rejected the key (401). Nothing was started.")
    except openai.NotFoundError:
        raise SystemExit(f"This key cannot use the model {settings.model!r} (404). Nothing was started.")
    except openai.APIConnectionError as exc:
        raise SystemExit(f"OpenAI could not be reached ({type(exc).__name__}). Check this PC's internet.")
    print(f"OpenAI key accepted; model {model.id} available.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", required=True, help="this PC's Wi-Fi IPv4 address (ipconfig), or 127.0.0.1")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--cert", type=Path, help="TLS certificate (PEM) whose names include --host")
    ap.add_argument("--key", type=Path, help="its private key (PEM)")
    ap.add_argument("--no-openai", action="store_true", help="no key: test TLS and the phone token only")
    ap.add_argument("--log-file", type=Path,
                    help="also append the service log here (token counts and timings; never images, "
                         "text or the key), for scripts/usage_cost.py")
    args = ap.parse_args(argv)

    has_tls = bool(args.cert and args.key)
    if bool(args.cert) != bool(args.key):
        raise SystemExit("Give both --cert and --key")
    if has_tls:
        for path in (args.cert, args.key):
            if not path.is_file():
                raise SystemExit(f"Not found: {path}")
    check_host(args.host, has_tls)

    if args.no_openai:
        os.environ.pop("OPENAI_API_KEY", None)
    elif not settings_module.ask_for_api_key():
        raise SystemExit("No key given. Use --no-openai to test the connection without one.")

    settings = settings_module.from_env()
    if not settings.client_token_digests:
        raise SystemExit("Set BASIRA_OCR_CLIENT_TOKEN_SHA256 first (run scripts\\make_token.py).")
    problems = [p for p in settings.problems() if not (args.no_openai and "OPENAI_API_KEY" in p)]
    if problems:
        raise SystemExit("Configuration problems:\n  " + "\n  ".join(problems))
    if not args.no_openai:
        check_openai(settings)

    import uvicorn
    from basira_cloud_ocr.app import create_app
    import logging
    handlers = [logging.StreamHandler()]
    if args.log_file:
        handlers.append(logging.FileHandler(args.log_file, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        handlers=handlers)

    scheme = "https" if has_tls else "http"
    print(f"Serving {scheme}://{args.host}:{args.port}  model={settings.model} detail={settings.detail} "
          f"phones={len(settings.client_token_digests)} openai={'off' if args.no_openai else 'on'}")
    uvicorn.run(create_app(settings), host=args.host, port=args.port, workers=1, server_header=False,
                ssl_certfile=str(args.cert) if has_tls else None, ssl_keyfile=str(args.key) if has_tls else None)


if __name__ == "__main__":
    main()
