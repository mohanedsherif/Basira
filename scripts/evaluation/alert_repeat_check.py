"""
Count spoken alerts on the running glasses during a supervised, stationary test (P0, A02).

Run ON THE PI while the service runs, with the camera on a stable mount and one volunteer
standing still in view:

    ~/basira/venv/bin/python scripts/evaluation/alert_repeat_check.py --seconds 60

It polls GET /diagnostics on the loopback API (read-only: it never posts a command, never
raises an SOS) and prints every NEW alert once, then counts per text and per track id, and the
alert-policy counters (events, suppression reasons). The token is read from BASIRA_API_TOKEN or
~/basira/.env and never printed. No image, audio or identity is stored.

Pass criterion for a still volunteer (event alerts on): each alert text at most once per track,
AND a confirmed object was in view for most of the run (otherwise the result is INCONCLUSIVE:
silence because nothing was detected proves nothing). Policy counters are reported as the change
during the run, not totals since the service started.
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
    ap.add_argument("--min-in-view", type=float, default=0.8,
                    help="share of polls that must show a confirmed object (default 0.8)")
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
    errors, polls, in_view, labels_seen = 0, 0, 0, Counter()
    last = first
    while time.monotonic() - start < args.seconds:
        time.sleep(args.interval)
        try:
            last = fetch(url, token)
        except OSError as exc:
            errors += 1
            print(f"  poll failed: {type(exc).__name__}")
            continue
        polls += 1
        confirmed = [o for o in last.get("objects") or [] if o.get("confirmed")]
        if confirmed:
            in_view += 1
        for o in confirmed:
            labels_seen[o.get("label")] += 1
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
    def delta(name):
        before = ((first.get("alert_policy") or {}).get(name) or {})
        after = ((last.get("alert_policy") or {}).get(name) or {})
        return {k: after.get(k, 0) - before.get(k, 0) for k in after if after.get(k, 0) != before.get(k, 0)}
    print("Policy events during the run:", json.dumps(delta("events")))
    print("Suppressed during the run:   ", json.dumps(delta("suppressed")))
    share = in_view / polls if polls else 0.0
    print(f"Confirmed object in view: {in_view}/{polls} polls ({share:.0%}); "
          f"labels: {dict(labels_seen.most_common(5)) or 'none'}")
    print(f"Poll errors: {errors}")
    if repeats:
        verdict = "REPEATS FOUND"
    elif share < args.min_in_view:
        verdict = (f"INCONCLUSIVE: an object was in view in only {share:.0%} of polls "
                   f"(need {args.min_in_view:.0%}); check the person is in frame and detected")
    else:
        verdict = "PASS (object in view, no repeat per track)"
    print("RESULT:", verdict, "- automated count only; human audio check still required")


if __name__ == "__main__":
    main()
