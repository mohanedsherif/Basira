"""
Count spoken alerts on the running glasses during a supervised, stationary test (P0, A02).

Run ON THE PI while the service runs, with the camera on a stable mount and one volunteer
standing still in view:

    ~/basira/venv/bin/python scripts/evaluation/alert_repeat_check.py --seconds 60

It polls GET /diagnostics on the loopback API (read-only: it never posts a command, never
raises an SOS) and prints every NEW alert once, then counts per text and per track id, and the
alert-policy counters (events, suppression reasons). The token is read from BASIRA_API_TOKEN or
~/basira/.env and never printed. No image, audio or identity is stored.

Pass criterion for a still volunteer (event alerts on): each alert text at most once per track.
A counter is NOT proof that anything was heard: a person must also listen on the headset.
"""

import argparse
import json
import os
import time
import urllib.request
from collections import Counter
from pathlib import Path


def load_token(env_file):
    token = os.environ.get("BASIRA_API_TOKEN", "").strip()
    if token:
        return token
    try:
        for line in Path(env_file).expanduser().read_text(encoding="utf-8").splitlines():
            if line.startswith("BASIRA_API_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    raise SystemExit("No API token: set BASIRA_API_TOKEN or pass --env-file (value is never printed)")


def fetch(url, token):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--interval", type=float, default=0.5)
    ap.add_argument("--port", type=int, default=int(os.environ.get("BASIRA_API_PORT", 8765)))
    ap.add_argument("--env-file", default="~/basira/.env")
    args = ap.parse_args()

    token = load_token(args.env_file)
    url = f"http://127.0.0.1:{args.port}/diagnostics"
    seen, texts, per_track = set(), Counter(), Counter()
    start = time.monotonic()
    first = fetch(url, token)
    for a in first.get("alerts") or []:          # alerts from before the test are not counted
        seen.add((a.get("time"), a.get("text")))
    print(f"Mode: {(first.get('alert_policy') or {}).get('mode', 'unknown (older build?)')}; "
          f"counting for {args.seconds:g} s. Stand still.")
    errors = 0
    last = first
    while time.monotonic() - start < args.seconds:
        time.sleep(args.interval)
        try:
            last = fetch(url, token)
        except OSError as exc:
            errors += 1
            print(f"  poll failed: {type(exc).__name__}")
            continue
        for a in last.get("alerts") or []:
            key = (a.get("time"), a.get("text"))
            if key in seen:
                continue
            seen.add(key)
            texts[a.get("text")] += 1
            per_track[(a.get("track_id"), a.get("text"))] += 1
            t = time.monotonic() - start
            print(f"  +{t:5.1f}s  [{a.get('priority')}] track {a.get('track_id')}: {a.get('text')}"
                  f"  ({a.get('reason')})")

    print("\nAlerts by text:")
    for text, n in texts.most_common():
        print(f"  {n:3d}  {text}")
    repeats = {k: n for k, n in per_track.items() if n > 1}
    print("\nSame text repeated for one track:", repeats or "none")
    print("Policy counters:", json.dumps(last.get("alert_policy"), indent=2))
    print(f"Poll errors: {errors}")
    print("RESULT:", "PASS (no repeat per track)" if not repeats else "REPEATS FOUND",
          "- automated count only; human audio check still required")


if __name__ == "__main__":
    main()
