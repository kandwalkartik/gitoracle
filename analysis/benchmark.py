"""Measure local index+analysis latency; never execute repository code."""
from __future__ import annotations

import argparse
import json
import math
from statistics import median
from time import perf_counter

from . import analyze, index_directory


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("--runs", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= args.runs <= 100:
        parser.error("--runs must be between 1 and 100")
    durations = []
    report = None
    try:
        for _ in range(args.runs):
            start = perf_counter()
            report = analyze(index_directory(args.base), index_directory(args.head))
            durations.append((perf_counter() - start) * 1000)
    except (ValueError, OSError, UnicodeError, SyntaxError) as exc:
        parser.error(str(exc))
    assert report is not None
    print(json.dumps({"runs": args.runs, "p50_ms": round(median(durations), 2),
                      "p95_ms": round(sorted(durations)[math.ceil(.95 * args.runs) - 1], 2),
                      "summary": report["summary"], "resolution": report["resolution"],
                      "recommended_test_cases": len(report["test_impact"]["test_cases"]),
                      "analysis_limits": report["analysis_limits"]}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
