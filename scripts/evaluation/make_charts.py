"""
Reproducible charts and tables for the graduation presentation, built ONLY from result files in
benchmarks/results. A chart whose results do not exist yet is skipped and listed as pending;
nothing is estimated or filled in. Every figure states where its numbers were measured:

    PC benchmark     held-out photographs on the Windows development PC
    Scripted test    hand-written model outputs through the real decision code
    Raspberry Pi     measured on the Pi 5 (only from benchmarks/results/pi5_graduation)

    python scripts/evaluation/make_charts.py --out docs/report/figures/graduation
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RES = ROOT / "benchmarks" / "results"

# Reference palette (dataviz skill, light mode): categorical slots in fixed order.
SERIES = ["#257de0", "#f47230", "#00b894"]
TEXT, TEXT2, GRID, SURFACE = "#191919", "#666666", "#e6e6e6", "#ffffff"
GATE = "#666666"

plt.rcParams.update({
    "font.size": 11, "axes.edgecolor": GRID, "axes.labelcolor": TEXT2, "xtick.color": TEXT2,
    "ytick.color": TEXT2, "axes.titlecolor": TEXT, "figure.facecolor": SURFACE, "axes.facecolor": SURFACE,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": GRID,
    "grid.linewidth": 0.8, "axes.axisbelow": True,
})


def title(ax, main, category):
    ax.set_title(main, loc="left", fontsize=13, fontweight="bold", pad=22)
    ax.text(0, 1.02, category, transform=ax.transAxes, fontsize=9.5, color=TEXT2)


def save(fig, out, name, rows, header):
    fig.tight_layout()
    fig.savefig(out / f"{name}.png", dpi=180)
    plt.close(fig)
    with open(out / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return name


def grouped_hbars(ax, labels, series, names, fmt="{:.2f}", xmax=1.0, legend_below=False):
    n = len(series)
    h = 0.8 / n
    for i, (values, name) in enumerate(zip(series, names)):
        ys = [y + (i - (n - 1) / 2) * h for y in range(len(labels))]
        vals = [v if v is not None else 0 for v in values]
        ax.barh(ys, vals, height=h * 0.86, color=SERIES[i], label=name, edgecolor=SURFACE, linewidth=1)
        for y, v in zip(ys, values):
            ax.text((v or 0) + xmax * 0.01, y, "n/a" if v is None else fmt.format(v), va="center", fontsize=9, color=TEXT)
    ax.set_yticks(range(len(labels)), labels)
    ax.invert_yaxis()
    ax.set_xlim(0, xmax * 1.12)
    ax.grid(axis="y", visible=False)
    if legend_below:
        ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.28), ncol=len(names), fontsize=9)
    else:
        ax.legend(frameon=False, loc="lower right", fontsize=9)


def fig_coco_conditions(out):
    path = RES / "accuracy_11n_vs_11s_x86" / "accuracy_results.json"
    if not path.is_file():
        return None
    runs = [r for r in json.loads(path.read_text())["runs"] if r["nms"] == "class" and r["input_size"] == 416]
    by = {r["model"].replace(".pt", "").replace("yolo", "YOLO"): r["conditions"] for r in runs}
    names = list(by)
    conds = ["clean", "low_light", "motion_blur", "distant", "occluded"]
    labels = ["Clean", "Low light", "Motion blur", "Distant", "Partly occluded"]
    series = [[by[m][c]["near_hazard_recall"] for c in conds] for m in names]
    fig, ax = plt.subplots(figsize=(8, 4.6))
    grouped_hbars(ax, labels, series, [f"{m} @ 416 px" for m in names])
    ax.set_xlabel("Share of near hazards found (recall), confidence 0.40")
    title(ax, "Near-hazard recall: YOLO11n vs YOLO11s",
          f"PC benchmark · held-out COCO val2017, {runs[0]['conditions']['clean']['near_hazard_objects']} near hazards · conditions are synthetic")
    rows = [[lab] + [s[i] for s in series] for i, lab in enumerate(labels)]
    return save(fig, out, "fig1_near_hazard_recall_11n_vs_11s", rows, ["condition"] + names)


def fig_pipeline(out):
    path = RES / "pipeline_comparison" / "pipeline_comparison.json"
    if not path.is_file():
        return None
    rows_in = [r for r in json.loads(path.read_text())["rows"] if r["metric"].startswith("announcements (ideal 1)")]
    short = {"Class flicker": "Class flicker\n(car / truck)", "Boundary jitter": "Boundary jitter\n(left / ahead)",
             "Duplicate boxes": "Duplicate boxes\n(car + truck)"}
    labels = [next((v for k, v in short.items() if r["scenario"].startswith(k)), r["scenario"]) for r in rows_in]
    series = [[r["legacy"] for r in rows_in], [r["new"] for r in rows_in]]
    fig, ax = plt.subplots(figsize=(8, 4.2))
    grouped_hbars(ax, labels, series, ["Old pipeline", "New pipeline"], fmt="{:d}", xmax=2.0, legend_below=True)
    ax.axvline(1, color=GATE, linestyle="--", linewidth=1)
    ax.set_xlabel("Spoken announcements for ONE physical object (dashed line: ideal = 1)")
    ax.set_xticks([0, 1, 2])
    title(ax, "Repeated warnings for one object", "Scripted test · identical frame sequences · real decision code of both pipelines")
    rows = [[r["scenario"], r["legacy"], r["new"]] for r in rows_in]
    return save(fig, out, "fig2_pipeline_repeats_old_vs_new", rows, ["scenario", "old", "new"])


def name_only_leakage(rod):
    """Share of published valid/test images whose source photo (name before .rf.<hash>) is also
    in train. The narrowest definition: exact augmented copies only."""
    path = rod / "rename_map.csv"
    if not path.is_file():
        return None
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    train = {r["old_stem"].split(".rf.")[0] for r in rows if r["split"] == "train"}
    out = {}
    for split in ("valid", "test"):
        mine = [r for r in rows if r["split"] == split]
        out[split] = sum(r["old_stem"].split(".rf.")[0] in train for r in mine) / len(mine)
    return out


def fig_leakage(out, data, rod):
    manifest = data / "manifest.json"
    if not manifest.is_file():
        return None
    leak = json.loads(manifest.read_text())["published_split_leakage"]
    by_name = name_only_leakage(rod)
    labels = ["Published validation", "Published test"]
    full = [leak["valid"]["share"] * 100, leak["test"]["share"] * 100]
    series, names = [full], ["Any related image"]
    if by_name:
        series = [[by_name["valid"] * 100, by_name["test"] * 100], full]
        names = ["Copy of the same photo", names[0]]
    fig, ax = plt.subplots(figsize=(8, 3.6))
    grouped_hbars(ax, labels, series, names, fmt="{:.1f} %", xmax=max(full), legend_below=True)
    ax.set_xlabel("% of images with a related image in TRAINING (BASIRA re-split: 0 %)")
    title(ax, "ROD's published test split overlaps its training split",
          "Dataset audit · ROD (MIT) · related = same photo, video, session or near-identical pixels")
    rows = [[l] + [s_[i] for s_ in series] for i, l in enumerate(labels)]
    return save(fig, out, "fig3_rod_split_leakage", rows, ["split"] + names)


def fig_hazard_classes(out):
    path = RES / "hazard_x86" / "hazard_eval.json"
    if not path.is_file():
        return None
    full = json.loads(path.read_text())
    rep = full["report"]
    items = sorted(rep["classes"].items(), key=lambda kv: -(kv[1]["recall"] or 0))
    labels = [f"{k} ({v['test_objects']})" for k, v in items]
    fig, ax = plt.subplots(figsize=(8, 5.2))
    ys = range(len(items))
    ax.scatter([v["precision"] if v["precision"] is not None else float("nan") for _, v in items], ys,
               s=64, color=SERIES[0], label="Precision (lower bound)", zorder=3, edgecolor=SURFACE, linewidth=2)
    ax.scatter([v["recall"] for _, v in items], ys, s=64, marker="D", color=SERIES[1], label="Recall",
               zorder=3, edgecolor=SURFACE, linewidth=2)
    g = rep["gate"]
    ax.axvline(g["precision"], color=GATE, linestyle="--", linewidth=1)
    ax.axvline(g["recall"], color=GATE, linestyle=":", linewidth=1)
    for y, (_, v) in enumerate(items):
        ax.text(1.05, y, "spoken" if v["status"] == "experimental" else "not spoken", va="center", fontsize=9,
                color=TEXT if v["status"] == "experimental" else TEXT2, transform=ax.get_yaxis_transform())
    ax.set_yticks(list(ys), labels)
    ax.invert_yaxis()
    ax.set_xlim(0, 1.03)
    ax.set_xlabel(f"Held-out test split at confidence {rep['confidence']} · gate: precision ≥ {g['precision']} (dashed), recall ≥ {g['recall']} (dotted)")
    ax.legend(frameon=False, loc="upper left", fontsize=9)
    title(ax, "Experimental hazard specialist, per class", "PC benchmark · ROD photographs, leak-free test split · (n) = test objects")
    rows = [[k, v["test_objects"], v["precision"], v["recall"], v["ap50"], v["status"]] for k, v in items]
    return save(fig, out, "fig4_hazard_specialist_per_class", rows, ["class", "test_objects", "precision", "recall", "ap50", "status"])


def fig_coco_on_rod(out):
    path = RES / "hazard_x86" / "hazard_eval.json"
    if not path.is_file():
        return None
    coco = json.loads(path.read_text()).get("coco_models_on_rod_test") or {}
    if not coco:
        return None
    names = list(coco)
    conds, labels = ["clean", "low_light", "motion_blur"], ["Clean", "Low light", "Motion blur"]
    series = [[coco[m][c]["recall"] for c in conds] for m in names]
    objects = coco[names[0]]["clean"]["objects"]
    fig, ax = plt.subplots(figsize=(8, 3.6))
    grouped_hbars(ax, labels, series, [m.replace(".pt", "").replace("yolo", "YOLO") for m in names])
    ax.set_xlabel("Recall of labelled people, vehicles, dogs, benches, chairs, hydrants (confidence 0.40)")
    title(ax, "COCO detectors on pedestrian-view street photos",
          f"PC benchmark · ROD leak-free test split, {objects} labelled objects · recall only (labels incomplete)")
    rows = [[lab] + [s[i] for s in series] for i, lab in enumerate(labels)]
    return save(fig, out, "fig5_coco_models_on_rod", rows, ["condition"] + names)


def fig_pi_latency(out):
    path = next(iter(sorted((RES / "pi5_graduation").glob("**/pipeline/pipeline_benchmark.json"))), None) \
        if (RES / "pi5_graduation").is_dir() else None
    if path is None:
        return None
    report = json.loads(path.read_text())
    if not report["environment"].get("is_raspberry_pi"):
        return None                       # never present a PC run as a Pi result
    res = [r for r in report["results"] if "error" not in r]
    labels = [r["config"] for r in res]
    series = [[r["frame_ms"]["median"] for r in res], [r["frame_ms"]["p95"] for r in res]]
    top = max(max(s) for s in series + [[130]])
    fig, ax = plt.subplots(figsize=(8, 4.2))
    grouped_hbars(ax, labels, series, ["Median", "95th percentile"], fmt="{:.0f} ms", xmax=top, legend_below=True)
    ax.axvline(100, color=GATE, linestyle="--", linewidth=1)
    ax.axvline(130, color=GATE, linestyle=":", linewidth=1)
    ax.set_xlabel("Detector pipeline time per frame (ms) · gates: median ≤ 100 (dashed), p95 ≤ 130 (dotted)")
    title(ax, "Per-frame detection time on the Raspberry Pi 5",
          f"Raspberry Pi · {report['environment'].get('raspberry_pi_model')} · {report['created']}")
    rows = [[r["config"], r["frame_ms"]["median"], r["frame_ms"]["p95"], r["throughput_fps"]] for r in res]
    return save(fig, out, "fig6_pi_pipeline_latency", rows, ["config", "median_ms", "p95_ms", "fps"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "report" / "figures" / "graduation")
    ap.add_argument("--hazard-data", type=Path, default=ROOT / "datasets" / "basira_hazard")
    ap.add_argument("--rod", type=Path, default=ROOT / "datasets" / "rod_raw")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    made, pending = [], []
    for name, fn in [("Near-hazard recall 11n vs 11s (PC)", lambda: fig_coco_conditions(args.out)),
                     ("Old vs new pipeline (scripted)", lambda: fig_pipeline(args.out)),
                     ("ROD split leakage", lambda: fig_leakage(args.out, args.hazard_data, args.rod)),
                     ("Hazard specialist per class (PC)", lambda: fig_hazard_classes(args.out)),
                     ("COCO models on ROD test (PC)", lambda: fig_coco_on_rod(args.out)),
                     ("Pipeline latency on the Pi", lambda: fig_pi_latency(args.out))]:
        result = fn()
        (made if result else pending).append(result or name)
    lines = ["# Graduation figures", "", "Generated by `scripts/evaluation/make_charts.py` from benchmarks/results. "
             "Each PNG has a CSV with the same numbers.", "", "Made:"] + [f"- {m}.png" for m in made]
    lines += ["", "Pending (results not available yet, nothing drawn):"] + [f"- {p}" for p in pending]
    (args.out / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("made:", made)
    print("pending:", pending)


if __name__ == "__main__":
    main()
