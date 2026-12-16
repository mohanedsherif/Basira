"""
Add up the token usage of real readings from the backend log and price it. No network, no key.

    .venv\\Scripts\\python scripts\\usage_cost.py %USERPROFILE%\\basira-ocr-usage.log
    .venv\\Scripts\\python scripts\\usage_cost.py backend.log --input-price 0.10 --output-price 0.50

The log is written by `run_local.py --log-file`. Each successful reading logs one line:
    ocr ok: status=... images=3 model_ms=... total_ms=... tokens_in=9123 tokens_out=412

Prices are US dollars per 1M tokens, Standard tier, prompts under 272K tokens. The defaults are
gpt-6-luna's on the official pricing page (developers.openai.com/api/docs/pricing), read
2026-12-16. Check that page again before relying on them.

Limit: a call that OpenAI answered but the backend then refused (for example an answer that does
not fit the schema) is billed by OpenAI but logged as "ocr failed" without token counts. The
OpenAI usage page (platform.openai.com/usage) is the authority. This script is a cross-check.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

LINE = re.compile(r"ocr ok: status=(?P<status>\S+) images=(?P<images>\d+) .*?"
                  r"tokens_in=(?P<tin>\d+|None) tokens_out=(?P<tout>\d+|None)")
FAILED = re.compile(r"ocr failed: code=(?P<code>\S+)")


def summarise(lines, input_price, output_price):
    readings, failed, unknown = [], [], 0
    for line in lines:
        m = LINE.search(line)
        if m:
            if m["tin"] == "None" or m["tout"] == "None":
                unknown += 1
                continue
            readings.append((m["status"], int(m["images"]), int(m["tin"]), int(m["tout"])))
            continue
        f = FAILED.search(line)
        if f:
            failed.append(f["code"])
    tin = sum(r[2] for r in readings)
    tout = sum(r[3] for r in readings)
    cost = tin / 1e6 * input_price + tout / 1e6 * output_price
    return {
        "readings": len(readings),
        "by_status": {s: sum(1 for r in readings if r[0] == s) for s in sorted({r[0] for r in readings})},
        "input_tokens": tin,
        "output_tokens": tout,
        "cost_usd": cost,
        "cost_per_reading_usd": cost / len(readings) if readings else None,
        "max_input_tokens": max((r[2] for r in readings), default=None),
        "max_output_tokens": max((r[3] for r in readings), default=None),
        "failed": failed,
        "without_usage": unknown,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log", type=Path)
    ap.add_argument("--input-price", type=float, default=0.10, help="USD per 1M input tokens")
    ap.add_argument("--output-price", type=float, default=0.50, help="USD per 1M output tokens")
    args = ap.parse_args(argv)
    s = summarise(args.log.read_text(encoding="utf-8", errors="replace").splitlines(),
                  args.input_price, args.output_price)
    print(f"Successful readings: {s['readings']}  {s['by_status']}")
    print(f"Input tokens:  {s['input_tokens']}  (largest reading {s['max_input_tokens']})")
    print(f"Output tokens: {s['output_tokens']}  (largest reading {s['max_output_tokens']})")
    print(f"Cost: ${s['cost_usd']:.5f}" + (f"  (${s['cost_per_reading_usd']:.5f} per reading)"
                                         if s["readings"] else ""))
    if s["failed"]:
        print(f"Failed readings (may still be billed, check platform.openai.com/usage): {s['failed']}")
    if s["without_usage"]:
        print(f"Readings without token counts: {s['without_usage']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
