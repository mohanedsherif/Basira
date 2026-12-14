"""
Measure the cloud reader on YOUR photographs: recognition accuracy (CER/WER), OpenAI request time,
tokens and cost per reading, for several variants (1 vs 3 photographs, detail level, resolution).

    python benchmark.py --corpus D:/ocr_corpus --variants 3:high:2304 1:high:2304 3:low:2304 \\
        3:original:2304 3:high:1152 --out results/cloud_benchmark.json --yes

It calls OpenAI (it costs money) only with --yes, after printing how many calls it will make.
--dry-run replaces OpenAI with a stand-in to check the corpus and the script; its numbers are NOT
measurements and are marked dry_run in the output.

Corpus: <corpus>/manifest.json, a list of {"files": [3 burst JPEGs] or "file": one JPEG,
"text": ground truth, "language", "category"} (see benchmarks/ocr_corpus). Bursts are best taken
with scripts/deploy/capture_ocr_burst.py on the glasses, so the model sees what it really gets.

Variant "N:detail:width": the first N photographs of each entry, resized to that width (aspect
kept, JPEG quality 90), sent in one request with that detail level. Prices: --price-in/--price-out
in USD per 1M tokens (defaults: gpt-6-luna standard, read from the pricing page on 2026-12-14;
check them again before quoting costs).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "scripts" / "evaluation"))

from basira_cloud_ocr.settings import Settings, ask_for_api_key, from_env   # noqa: E402
from basira_cloud_ocr.vision import VisionError, recognise     # noqa: E402
from ocr_benchmark import cer, normalise, wer                  # noqa: E402  (the repository's scoring)


def load_entries(corpus):
    entries = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    for entry in entries:
        entry["files"] = entry.get("files") or [entry["file"]]
    return entries


def prepare(paths, width):
    from PIL import Image
    out = []
    for path in paths:
        with Image.open(path) as image:
            image = image.convert("RGB")
            if width and image.width != width:
                image = image.resize((width, round(image.height * width / image.width)), Image.LANCZOS)
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=90)
            out.append(buffer.getvalue())
    return out


class DryRunClient:
    """Answers the ground truth back: checks the plumbing only."""

    def __init__(self):
        self.truth = ""
        self.responses = SimpleNamespace(create=self.create)

    def create(self, **kwargs):
        lines = [{"text": t, "language": "unknown"} for t in self.truth.split("\n") if t]
        text = json.dumps({"status": "completed" if lines else "no_text", "lines": lines, "uncertain": False})
        return SimpleNamespace(status="completed", output=[], output_text=text, model="dry-run",
                               usage=SimpleNamespace(input_tokens=0, output_tokens=0))


def summarise(group):
    scored = [r for r in group if "cer" in r]
    times = [r["model_ms"] for r in group if isinstance(r.get("model_ms"), int)]
    costs = [r["cost_usd"] for r in group if "cost_usd" in r]
    return {
        "readings": len(group), "errors": sum(r["status"] == "error" for r in group),
        "mean_cer": round(statistics.mean(r["cer"] for r in scored), 4) if scored else None,
        "mean_wer": round(statistics.mean(r["wer"] for r in scored), 4) if scored else None,
        "exact": sum(bool(r.get("exact")) for r in scored),
        "uncertain": sum(bool(r.get("uncertain")) for r in group),
        "median_model_ms": int(statistics.median(times)) if times else None,
        "max_model_ms": max(times) if times else None,
        "mean_input_tokens": round(statistics.mean(r["input_tokens"] for r in group if "input_tokens" in r))
        if costs else None,
        "mean_output_tokens": round(statistics.mean(r["output_tokens"] for r in group if "output_tokens" in r))
        if costs else None,
        "mean_cost_usd": round(statistics.mean(costs), 6) if costs else None,
        "total_cost_usd": round(sum(costs), 6) if costs else None,
        "false_positives": sum(bool(r.get("false_positive")) for r in group),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", type=Path, required=True)
    ap.add_argument("--variants", nargs="+", default=["3:high:2304", "1:high:2304"])
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--price-in", type=float, default=0.10, help="USD per 1M input tokens")
    ap.add_argument("--price-out", type=float, default=0.50, help="USD per 1M output tokens")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--yes", action="store_true", help="really call OpenAI (costs money)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    entries = load_entries(args.corpus)
    variants = []
    for spec in args.variants:
        count, detail, width = spec.split(":")
        variants.append((int(count), detail, int(width)))
    calls = sum(1 for _ in entries) * len(variants) * args.repeats
    base = from_env()
    print(f"{len(entries)} entries x {len(variants)} variants x {args.repeats} repeats = {calls} OpenAI calls "
          f"(model {base.model})")
    if args.dry_run:
        client = DryRunClient()
    elif not args.yes:
        raise SystemExit("Add --yes to make these calls (they are billed), or --dry-run to test the script.")
    else:
        if not ask_for_api_key():
            raise SystemExit("No OpenAI key given; nothing was sent.")
        base = from_env()
        import openai
        client = openai.OpenAI(api_key=base.openai_api_key, timeout=base.timeout_s, max_retries=0)

    rows = []
    for count, detail, width in variants:
        settings = Settings(**{**base.__dict__, "detail": detail})
        for entry in entries:
            paths = [args.corpus / f for f in entry["files"][:count]]
            if len(paths) < count:
                continue                       # this entry has fewer photographs than the variant needs
            images = prepare(paths, width)
            for repeat in range(args.repeats):
                if args.dry_run:
                    client.truth = entry.get("text", "")
                started = time.monotonic()
                row = {"variant": f"{count}:{detail}:{width}", "files": entry["files"][:count],
                       "category": entry.get("category"), "language": entry.get("language"),
                       "truth": entry.get("text", ""), "repeat": repeat, "upload_bytes": sum(map(len, images))}
                try:
                    result, meta = recognise(client, settings, images, entry.get("language"))
                    got = result["text"]
                    tokens_in, tokens_out = meta["input_tokens"] or 0, meta["output_tokens"] or 0
                    row.update(status=result["status"], got=got, uncertain=result["uncertain"],
                               model_ms=meta["model_ms"], input_tokens=tokens_in, output_tokens=tokens_out,
                               cost_usd=round((tokens_in * args.price_in + tokens_out * args.price_out) / 1e6, 6))
                    if row["truth"]:
                        row.update(cer=round(cer(row["truth"], got), 4), wer=round(wer(row["truth"], got), 4),
                                   exact=normalise(row["truth"]) == normalise(got))
                    else:
                        row["false_positive"] = bool(normalise(got))
                except VisionError as exc:
                    row.update(status="error", error=exc.code, model_ms=int((time.monotonic() - started) * 1000))
                rows.append(row)
                print(f"{row['variant']:>16} {row['category'] or '-':<16} {row['status']:<20} "
                      f"cer={row.get('cer', '-')} ms={row.get('model_ms')} cost={row.get('cost_usd', '-')}")

    summary = {}
    for variant in sorted({r["variant"] for r in rows}):
        group = [r for r in rows if r["variant"] == variant]
        summary[variant] = summarise(group)
        summary[variant]["by_category"] = {
            category: summarise([r for r in group if (r["category"] or "-") == category])
            for category in sorted({r["category"] or "-" for r in group})}
    report = {"dry_run": bool(args.dry_run), "model": base.model, "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
              "prices_usd_per_1m": {"input": args.price_in, "output": args.price_out},
              "summary": summary, "rows": rows}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    if args.dry_run:
        print("DRY RUN: these numbers are not measurements.")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    main()
