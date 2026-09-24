"""
python -m basira.sos check                 validate the SOS settings (no network)
python -m basira.sos history [-n 10]       recent SOS events on this device
python -m basira.sos send-test --yes       send one clearly labelled TEST message to TELEGRAM_CHAT_ID

send-test does not create an SOS event or start the cooldown. Point
TELEGRAM_CHAT_ID at a designated test chat first (docs/sos.md).
"""

import argparse
import os
import sys

from ..config import Config
from .messages import SAFE_ERRORS, format_utc
from .telegram import TelegramClient, validate_credentials

TEST_TEXT = ("🧪 Basira SOS TEST — no action needed.\n"
             "This is a setup check from Basira. It is not a real help request.\n"
             "اختبار من بصيرة — لا يلزم أي إجراء. هذا ليس طلب مساعدة حقيقيًا.")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(prog="python -m basira.sos", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="validate the SOS settings without contacting Telegram")
    h = sub.add_parser("history", help="show recent SOS events")
    h.add_argument("-n", type=int, default=10)
    t = sub.add_parser("send-test", help="send a labelled test message to the configured chat")
    t.add_argument("--yes", action="store_true", help="confirm that TELEGRAM_CHAT_ID is a test chat")
    args = ap.parse_args(argv)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    problems = validate_credentials(token, chat_id)

    if args.cmd == "check":
        print(f"SOS enabled:   {Config.SOS_ENABLED}")
        print(f"Cooldown:      {Config.SOS_COOLDOWN_SECONDS}s (minimum {Config.SOS_MIN_COOLDOWN}s)")
        print(f"Long press:    {Config.SOS_LONG_PRESS_MS} ms")
        gpio = (f"GPIO{Config.BUTTON_GPIO} (BCM), hold {Config.SOS_LONG_PRESS_MS} ms" if Config.BUTTON_GPIO is not None
                else "not configured (set BUTTON_GPIO in src/basira/config.py)")
        print(f"GPIO button:   {gpio}")
        print("Omi button:    " + ("pendant / DevKit long press (Omi Glass has no button events)"
                                   if Config.OMI_ENABLED else "Omi disabled"))
        print("Voice / app:   \"Basira, help\" / \"يا بصيرة، إلحقني\"; SOS button in the mobile app")
        print(f"Telegram:      {'configured' if not problems else '; '.join(problems)}")
        return 0 if not problems else 1

    if args.cmd == "history":
        from .store import SosStore
        store = SosStore()
        events, _ = store.history(limit=args.n)
        store.close()
        if not events:
            print("No SOS events yet.")
        for e in events:
            kind = e["delivery_kind"] or "-"
            err = f"  {SAFE_ERRORS.get(e['error_code'], e['error_code'])}" if e["error_code"] else ""
            print(f"{format_utc(e['created_at'])}  {e['status']:<8} {kind:<5} {e['source']:<12} {e['id']}{err}")
        return 0

    if problems:
        print("Not configured: " + "; ".join(problems))
        return 1
    if not args.yes:
        print("This sends a real Telegram message to TELEGRAM_CHAT_ID. "
              "Use a designated test chat, then re-run with --yes.")
        return 2
    result = TelegramClient(token, chat_id).send_test_message(TEST_TEXT)
    if result.status == "sent":
        print(f"Telegram accepted the test message (message_id {result.message_id}). "
              "Check that it arrived in the test chat.")
        return 0
    print(f"Test message {result.status}: {SAFE_ERRORS.get(result.error_code, result.error_code)}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
