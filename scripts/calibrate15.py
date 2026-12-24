"""Group and wake specific threshold replay on disjoint anonymous batches.

No config, provider or runtime state. Input rows extend calibrate14 with a
stable anonymous sample id and split. Keep the same id for the same example.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from fractions import Fraction
import json
from pathlib import Path
import re

from .calibrate14 import compare, number


def _support(metrics):
    return dict(positive=metrics["tp"] + metrics["fn"], negative=metrics["tn"] + metrics["fp"])


def _cost(metrics):
    support = _support(metrics)
    return (Fraction(metrics["fp"], support["negative"]) +
            Fraction(metrics["fn"], support["positive"]))


def _split(samples):
    if not isinstance(samples, list) or not samples:
        raise ValueError("supply anonymous fit and holdout rows")
    seen = set()
    buckets = defaultdict(lambda: {"fit": [], "holdout": []})
    for sample in samples:
        if not isinstance(sample, dict):
            raise ValueError("invalid sample")
        row = sample.copy()
        key = row.pop("sample", None)
        partition = row.pop("split", None)
        if (not isinstance(key, str) or not re.fullmatch(r"S[0-9]{1,9}", key)
                or key in seen or partition not in ("fit", "holdout")):
            raise ValueError("invalid split or repeated anonymous sample id")
        seen.add(key)
        compare([row], thresholds=(70,))  # validate fields before indexing or aggregating
        buckets[row["group"], row["wake"]][partition].append(row)
    return buckets


def evaluate(samples, *, minimum=5, baseline=70, candidates=(50, 60, 70, 80, 90), old_threshold=70):
    """Select on fit only. Report paired holdout outcomes without changing live settings."""
    if type(minimum) is not int or minimum < 1:
        raise ValueError("minimum must be positive")
    levels = (*candidates, baseline, old_threshold)
    if any(type(n) is not int for n in levels):
        raise ValueError("use integer percentages")
    levels = sorted({number(n, 100) for n in levels[:-1]})
    number(old_threshold, 100)
    report = {}
    for (group, wake), parts in sorted(_split(samples).items()):
        def replay(split, threshold):
            return compare(parts[split], thresholds=(old_threshold,),
                           sovereign_floor=threshold / 100)[group][wake]

        support = {part: dict(positive=sum(r["expected"] for r in rows),
                              negative=sum(not r["expected"] for r in rows)) for part, rows in parts.items()}
        result = dict(support=support, candidate_pct=None, status="insufficient_fit")
        report.setdefault(group, {})[wake] = result
        if min(support["fit"].values()) < minimum:
            continue
        fit = {value: replay("fit", value)["sovereign"] for value in levels}
        chosen = min(levels, key=lambda t: (_cost(fit[t]), abs(t - baseline), t))
        result.update(candidate_pct=chosen, fit_by_percent={str(k): v for k, v in fit.items()})
        if min(support["holdout"].values()) < minimum:
            result["status"] = "insufficient_holdout"
            continue
        reference = replay("holdout", baseline)
        current = reference["sovereign"]
        candidate = replay("holdout", chosen)["sovereign"]
        result["holdout"] = dict(candidate=candidate, baseline=current,
                                 legacy=reference[f"persona_{old_threshold}"])
        # Same labels and denominators on both sides. Never hide a tradeoff
        # between false positives and missed replies behind a combined score.
        improves = (all(candidate[k] <= current[k] for k in ("fp", "fn")) and
                    any(candidate[k] < current[k] for k in ("fp", "fn")))
        result["status"] = "review_only" if improves else "keep_baseline"
    return dict(minimum_per_class=minimum, baseline_pct=baseline, old_threshold_pct=old_threshold,
                groups=report)


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate input field")
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path)
    parser.add_argument("--minimum", type=int, default=5)
    parser.add_argument("--baseline", type=int, default=70)
    parser.add_argument("--old-threshold", type=int, default=70)
    parser.add_argument("--candidates", type=int, nargs="+", default=[50, 60, 70, 80, 90])
    args = parser.parse_args()
    rows = json.loads(args.sample.read_text("utf-8-sig"), object_pairs_hook=_unique)
    print(json.dumps(evaluate(rows, minimum=args.minimum, baseline=args.baseline, candidates=args.candidates,
                              old_threshold=args.old_threshold), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
