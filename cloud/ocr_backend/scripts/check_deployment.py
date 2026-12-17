"""Check a deployed BASIRA reading service from this PC. Free: it calls /healthz and the
authenticated /api/v1/status only (no reading, so OpenAI bills nothing). The phone token is asked
with hidden input and kept in this process only.

    python scripts/check_deployment.py https://<service>.up.railway.app

Exit 0 when the service is ready for the phone; 1 otherwise, with the reason.
"""

from __future__ import annotations

import getpass
import json
import sys
import urllib.error
import urllib.request


def get(url, token=None, timeout=15):
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}


def main(argv):
    if len(argv) != 2 or not argv[1].startswith("https://"):
        print(__doc__)
        return 2
    base = argv[1].rstrip("/")
    try:
        status, body = get(f"{base}/healthz")
    except (urllib.error.URLError, OSError) as exc:
        print(f"FAIL  {base}/healthz did not answer: {exc}")
        return 1
    print(f"{'ok  ' if status == 200 and body.get('ok') else 'FAIL'}  /healthz -> {status}")
    if status != 200:
        return 1
    token = getpass.getpass("Phone token (hidden; the same one you enter in the app): ").strip()
    if not token:
        print("No token given: only liveness was checked.")
        return 1
    status, body = get(f"{base}/api/v1/status", token)
    if status == 401:
        print("FAIL  /api/v1/status -> 401: the service does not know this token. Check that its SHA-256 is in "
              "BASIRA_OCR_CLIENT_TOKEN_SHA256 (python scripts/make_token.py prints both).")
        return 1
    if status != 200 or body.get("service") != "basira-cloud-ocr":
        print(f"FAIL  /api/v1/status -> {status}: not the BASIRA reading service (or an older version).")
        return 1
    print(f"{'ok  ' if body.get('configured') else 'FAIL'}  configuration"
          + ("" if body.get("configured") else ": " + "; ".join(body.get("problems", []))))
    provider = body.get("provider", {})
    print(f"{'ok  ' if provider.get('state') == 'ok' else 'FAIL'}  OpenAI accepts the key and model {body.get('model')}"
          + ("" if provider.get("state") == "ok" else f" ({provider.get('state')}: {provider.get('code')})"))
    limits = body.get("limits", {})
    print(f"      limits: {limits.get('used_today')}/{limits.get('per_day')} today for this phone, "
          f"{limits.get('service_used_today')}/{limits.get('service_per_day')} for the service, "
          f"${limits.get('spent_today_usd')} of ${limits.get('budget_usd')} estimated budget")
    if limits.get("total_limit") or limits.get("total_budget_usd"):
        print(f"      in total: {limits.get('total_used')}/{limits.get('total_limit') or 'no cap'} readings, "
              f"${limits.get('total_spent_usd')} of ${limits.get('total_budget_usd') or 'no cap'}")
    if limits.get("store_ok") is False:
        print("FAIL  the usage file cannot be read or written: readings are refused (check the volume and RAILWAY_RUN_UID=0)")
    print(f"{'ok  ' if limits.get('persistent') else 'WARN'}  counters "
          + ("survive restarts (OCR_USAGE_FILE)" if limits.get("persistent")
             else "are in memory only: a restart starts them from zero (set OCR_USAGE_FILE on a volume)"))
    print("READY" if body.get("ready") else "NOT READY")
    return 0 if body.get("ready") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
