"""
inference/metrics.py — Latency statistics and baseline-consistency metrics.

Consistency metrics compare an optimised model against the PyTorch baseline on the
same images. They are NOT ground-truth accuracy (no mAP without human labels).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from .detection import box_iou


def percentile(values, pct) -> float:
    """Linear-interpolated percentile (same definition as numpy's default)."""
    if not values:
        return float("nan")
    data = sorted(values)
    if len(data) == 1:
        return float(data[0])
    k = (len(data) - 1) * (pct / 100.0)
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return float(data[int(k)])
    return float(data[lo] + (data[hi] - data[lo]) * (k - lo))


def latency_summary(samples_ms) -> dict:
    samples = [float(s) for s in samples_ms]
    if not samples:
        return {"count": 0, "mean_ms": float("nan"), "median_ms": float("nan"),
                "p95_ms": float("nan"), "p99_ms": float("nan"), "min_ms": float("nan"),
                "max_ms": float("nan"), "std_ms": float("nan"), "fps": 0.0}
    mean = sum(samples) / len(samples)
    var = sum((s - mean) ** 2 for s in samples) / len(samples)
    return {
        "count": len(samples),
        "mean_ms": mean,
        "median_ms": percentile(samples, 50),
        "p95_ms": percentile(samples, 95),
        "p99_ms": percentile(samples, 99),
        "min_ms": min(samples),
        "max_ms": max(samples),
        "std_ms": math.sqrt(var),
        "fps": 1000.0 / mean if mean > 0 else 0.0,
    }


@dataclass
class ConsistencyStats:
    images: int = 0
    baseline_detections: int = 0
    candidate_detections: int = 0
    matched: int = 0
    class_mismatches: int = 0          # overlapping box, different class
    missed: int = 0                    # baseline detection with no candidate match
    extra: int = 0                     # candidate detection with no baseline match
    iou_sum: float = 0.0
    conf_delta_sum: float = 0.0        # candidate - baseline, over matched pairs
    abs_conf_delta_sum: float = 0.0
    images_with_count_change: int = 0
    # Safety-relevant subset (people / vehicles / configured danger classes)
    priority_baseline: int = 0
    priority_missed: int = 0

    def add(self, other: "ConsistencyStats"):
        for k, v in asdict(other).items():
            setattr(self, k, getattr(self, k) + v)

    def summary(self) -> dict:
        d = asdict(self)
        m = self.matched
        d["mean_iou"] = self.iou_sum / m if m else float("nan")
        d["mean_conf_delta"] = self.conf_delta_sum / m if m else float("nan")
        d["mean_abs_conf_delta"] = self.abs_conf_delta_sum / m if m else float("nan")
        d["recall_vs_baseline"] = m / self.baseline_detections if self.baseline_detections else float("nan")
        d["precision_vs_baseline"] = m / self.candidate_detections if self.candidate_detections else float("nan")
        d["priority_recall_vs_baseline"] = (
            1 - self.priority_missed / self.priority_baseline if self.priority_baseline else float("nan")
        )
        for k in ("iou_sum", "conf_delta_sum", "abs_conf_delta_sum"):
            d.pop(k)
        return d


def compare_detections(baseline, candidate, iou_threshold=0.5, priority_labels=()) -> ConsistencyStats:
    """Greedy one-to-one matching by IoU (highest-confidence baseline boxes first).

    A pair matches when IoU >= threshold and the class agrees. Overlapping boxes with a
    different class are counted as class mismatches (and as both missed and extra).
    """
    stats = ConsistencyStats(images=1,
                             baseline_detections=len(baseline),
                             candidate_detections=len(candidate))
    priority = set(priority_labels)
    stats.priority_baseline = sum(1 for d in baseline if d.label in priority)
    used = set()
    for b in sorted(baseline, key=lambda d: -d.confidence):
        best_j, best_iou, best_any_j, best_any_iou = None, 0.0, None, 0.0
        for j, c in enumerate(candidate):
            if j in used:
                continue
            iou = box_iou(b.bbox_xyxy, c.bbox_xyxy)
            if iou > best_any_iou:
                best_any_j, best_any_iou = j, iou
            if c.class_id == b.class_id and iou > best_iou:
                best_j, best_iou = j, iou
        if best_j is not None and best_iou >= iou_threshold:
            used.add(best_j)
            c = candidate[best_j]
            stats.matched += 1
            stats.iou_sum += best_iou
            delta = c.confidence - b.confidence
            stats.conf_delta_sum += delta
            stats.abs_conf_delta_sum += abs(delta)
        else:
            stats.missed += 1
            if b.label in priority:
                stats.priority_missed += 1
            if best_any_j is not None and best_any_iou >= iou_threshold:
                stats.class_mismatches += 1
    stats.extra = len(candidate) - len(used)
    stats.images_with_count_change = int(len(baseline) != len(candidate))
    return stats
