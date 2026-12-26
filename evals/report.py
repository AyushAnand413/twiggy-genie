"""Print aggregate scores without exporting conversation text or credentials."""

import json
import sys
from collections import defaultdict
from math import ceil
from pathlib import Path
from statistics import mean, median


def summarize(rows):
    results = defaultdict(list)
    for row in rows:
        results[row["case"]].append(row)
    failed = [
        case for case, turns in results.items() if not all(t["passed"] for t in turns)
    ]
    latency = sorted(r["seconds"] for r in rows)
    return {
        "cases": len(results),
        "passed": len(results) - len(failed),
        "failed": failed,
        "violations": sum(len(r["violations"]) for r in rows),
        "turns": len(rows),
        "model_turns": sum(bool(r["raw"]) for r in rows),
        "corrected_or_rejected": sum(r["corrected"] for r in rows),
        "attempts": sum(r["attempts"] for r in rows),
        "tools_per_case": round(sum(r["tools"] for r in rows) / len(results), 2),
        "first_mean_s": round(mean(r["first"] for r in rows), 3),
        "median_s": round(median(latency), 3),
        "p95_s": latency[ceil(len(rows) * 0.95) - 1],
        "estimated_inr": round(sum(r["cost"] for r in rows), 6),
    }


if __name__ == "__main__":
    records = [
        json.loads(line)
        for line in Path(sys.argv[1]).read_text(encoding="utf8").splitlines()
    ]
    for dimension in ("family", "split"):
        for label in sorted({r[dimension] for r in records}):
            print(label, summarize([r for r in records if r[dimension] == label]))
    if records:
        print("overall", summarize(records))
