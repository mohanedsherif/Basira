"""
Face recognition hardware evaluation with consenting participants (protocol:
audit_reports/BASIRA_FACE_EVALUATION_PROTOCOL.md). Run ON the Raspberry Pi, so the trial times
and the glasses' event log share one clock.

1. Start the glasses with face recognition and the evaluation log on, for this session only:
       BASIRA_FACE_RECOGNITION=true BASIRA_FACE_EVAL_LOG=true  (in the shell, not in ~/basira/.env)
2. Record trials (operator presses Enter at the start and end of each scenario):
       python scripts/evaluation/face_eval.py record --base http://127.0.0.1:8765 --out trials.csv
   It also samples detector FPS and latency from GET /status every 2 s into <out>.perf.csv.
3. Score:
       python scripts/evaluation/face_eval.py score --events ~/basira/data/face_eval/faces-*.jsonl \
           --trials trials.csv --perf trials.csv.perf.csv

Trials file columns: trial, start, end, scenario, condition, present. `present` lists who stood in
front of the glasses: enrolled names, or "unknown" for a consenting non-enrolled participant,
separated by ";".

Measures:
  * false acceptance (FA): a CONFIRMED name of someone not present (includes naming an unknown
    person, and a name moving to the other person after a crossing). Per trial and per
    confirmation. This is the measure that matters most: naming the wrong person.
  * false rejection (FR): an enrolled person present for the whole trial whose name was never
    confirmed in it;
  * time to name: trial start -> first correct confirmation (median, p95);
  * single-recognition match errors before voting (observations naming someone not present);
  * detector FPS and inference latency during face trials vs the baseline trial (scenario
    "baseline", face recognition running but nobody in view).
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import statistics
import sys
import threading
import time
from pathlib import Path

SCENARIOS = ("baseline", "single", "unknown", "lighting", "angle", "distance", "crossing", "group")


def read_events(paths):
    events = []
    for pattern in paths:
        for path in sorted(glob.glob(pattern)) or [pattern]:
            with open(path, encoding="utf-8") as f:
                events.extend(json.loads(line) for line in f if line.strip())
    return sorted(events, key=lambda e: e["wall"])


def read_trials(path):
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        row["start"], row["end"] = float(row["start"]), float(row["end"])
        row["present"] = {p.strip() for p in (row.get("present") or "").split(";") if p.strip()}
    return rows


def pct(values, q):
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo), 3)


def score(events, trials):
    per_trial, latencies = [], []
    totals = {"trials": 0, "fa_trials": 0, "confirmations": 0, "wrong_confirmations": 0,
              "enrolled_presences": 0, "rejected_presences": 0, "observations": 0, "wrong_matches": 0}
    by_scenario = {}
    for trial in trials:
        inside = [e for e in events if trial["start"] <= e["wall"] <= trial["end"]]
        enrolled = {p for p in trial["present"] if p != "unknown"}
        confirmed = [e for e in inside if e["event"] == "confirmed"]
        wrong = [e for e in confirmed if e.get("name") not in enrolled]
        named = {e.get("name") for e in confirmed if e.get("name") in enrolled}
        rejected = enrolled - named
        matches = [e for e in inside if e["event"] == "observation" and e.get("status") == "match"]
        wrong_matches = [e for e in matches if e.get("name") not in enrolled]
        first = {}
        for e in confirmed:
            if e.get("name") in enrolled and e["name"] not in first:
                first[e["name"]] = e["wall"] - trial["start"]
        latencies.extend(first.values())
        row = {"trial": trial["trial"], "scenario": trial["scenario"], "condition": trial.get("condition"),
               "present": sorted(trial["present"]), "confirmed": [e.get("name") for e in confirmed],
               "false_acceptances": [e.get("name") for e in wrong], "not_named": sorted(rejected),
               "time_to_name_s": {k: round(v, 2) for k, v in first.items()},
               "observations": len([e for e in inside if e["event"] == "observation"]),
               "wrong_single_matches": len(wrong_matches)}
        per_trial.append(row)
        totals["trials"] += 1
        totals["fa_trials"] += bool(wrong)
        totals["confirmations"] += len(confirmed)
        totals["wrong_confirmations"] += len(wrong)
        totals["enrolled_presences"] += len(enrolled)
        totals["rejected_presences"] += len(rejected)
        totals["observations"] += len(matches)
        totals["wrong_matches"] += len(wrong_matches)
        s = by_scenario.setdefault(trial["scenario"], {"trials": 0, "fa_trials": 0, "presences": 0, "rejected": 0})
        s["trials"] += 1
        s["fa_trials"] += bool(wrong)
        s["presences"] += len(enrolled)
        s["rejected"] += len(rejected)

    def rate(a, b):
        return round(a / b, 4) if b else None

    return {
        "false_acceptance_per_trial": rate(totals["fa_trials"], totals["trials"]),
        "false_acceptance_per_confirmation": rate(totals["wrong_confirmations"], totals["confirmations"]),
        "false_rejection": rate(totals["rejected_presences"], totals["enrolled_presences"]),
        "single_match_error": rate(totals["wrong_matches"], totals["observations"]),
        "time_to_name_s": {"median": pct(latencies, 0.5), "p95": pct(latencies, 0.95), "n": len(latencies)},
        "totals": totals,
        "by_scenario": {k: dict(v, fa_rate=rate(v["fa_trials"], v["trials"]),
                                fr_rate=rate(v["rejected"], v["presences"])) for k, v in by_scenario.items()},
        "trials": per_trial,
    }


def perf_summary(perf_path, trials):
    if not perf_path or not Path(perf_path).exists():
        return None
    with open(perf_path, newline="", encoding="utf-8") as f:
        rows = [{k: (float(v) if v not in ("", "None") else None) for k, v in r.items()} for r in csv.DictReader(f)]

    def window(kind):
        spans = [(t["start"], t["end"]) for t in trials if (t["scenario"] == "baseline") == (kind == "baseline")]
        picked = [r for r in rows if any(a <= r["wall"] <= b for a, b in spans)]
        fps = [r["inference_fps"] for r in picked if r.get("inference_fps") is not None]
        lat = [r["latency_median_ms"] for r in picked if r.get("latency_median_ms") is not None]
        return {"samples": len(picked), "inference_fps_median": pct(fps, 0.5),
                "latency_median_ms_median": pct(lat, 0.5)}

    return {"baseline": window("baseline"), "face_trials": window("faces")}


def record(args, ask=input, api=None):
    import requests
    token = os.environ.get("BASIRA_API_TOKEN")
    if api is None:
        if not token:
            raise SystemExit("export BASIRA_API_TOKEN first")
        session = requests.Session()
        session.headers["Authorization"] = f"Bearer {token}"
        api = lambda path: session.get(args.base.rstrip("/") + path, timeout=5).json()  # noqa: E731
    status = api("/status")
    faces = (api("/diagnostics").get("faces") or {})
    if not faces.get("enabled"):
        raise SystemExit("face recognition is off on the glasses: start them with BASIRA_FACE_RECOGNITION=true "
                         "and BASIRA_FACE_EVAL_LOG=true for this session")
    stop = threading.Event()
    perf_path = Path(str(args.out) + ".perf.csv")

    def sample():
        with open(perf_path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if f.tell() == 0:
                w.writerow(["wall", "inference_fps", "latency_median_ms", "latency_p95_ms", "cpu_system_percent",
                            "temperature_c"])
            while not stop.is_set():
                try:
                    d = api("/status").get("detector") or {}
                    w.writerow([round(time.time(), 3), d.get("inference_fps"), d.get("latency_median_ms"),
                                d.get("latency_p95_ms"), d.get("cpu_system_percent"), d.get("temperature_c")])
                    f.flush()
                except Exception:                    # noqa: BLE001 - a missed sample is fine
                    pass
                stop.wait(2.0)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    new = not args.out.exists()
    with open(args.out, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["trial", "start", "end", "scenario", "condition", "present"])
        n = 0
        print(f"Detector before trials: {status.get('detector', {}).get('inference_fps')} FPS. Scenarios: {', '.join(SCENARIOS)}")
        while True:
            scenario = ask("\nScenario (empty to finish): ").strip()
            if not scenario:
                break
            if scenario not in SCENARIOS:
                print("  unknown scenario")
                continue
            condition = ask("  Condition (e.g. indoor LED 1.5 m frontal): ").strip()
            present = ask("  Who is in front (names and/or unknown, ';'-separated; empty for nobody): ").strip()
            ask("  Press Enter to START the trial")
            start = time.time()
            ask("  Press Enter to END the trial")
            n += 1
            w.writerow([n, round(start, 3), round(time.time(), 3), scenario, condition, present])
            f.flush()
    stop.set()
    sampler.join(timeout=5)
    print(f"{n} trial(s) in {args.out}; performance samples in {perf_path}")
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--base", default="http://127.0.0.1:8765")
    r.add_argument("--out", type=Path, required=True)
    s = sub.add_parser("score")
    s.add_argument("--events", nargs="+", required=True)
    s.add_argument("--trials", required=True)
    s.add_argument("--perf")
    s.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "record":
        return record(args)
    trials = read_trials(args.trials)
    result = score(read_events(args.events), trials)
    result["performance"] = perf_summary(args.perf, trials)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "trials"}, indent=2, ensure_ascii=False))
    return result


if __name__ == "__main__":
    sys.exit(0 if main() is not None else 1)
