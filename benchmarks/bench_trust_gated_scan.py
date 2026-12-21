"""Compare the censused production scan with the uncensused reference.

Run from the repository root:
    python benchmarks/bench_trust_gated_scan.py --runs 9

This is a local synthetic benchmark, not an external dataset or an
end-to-end agent safety score.  It reports p50/p95 latency and peak
tracemalloc allocation for an ordinary 512 KiB page, a spaced-letter
512 KiB page and a small 4 KiB page - the size a real observation
usually has, where the census has to pay for itself without slowing
the scan down.
"""
from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import sys
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.trust_reference_scan import reference_scan  # noqa: E402
from openeyes.core.trust import _scan  # noqa: E402


def _payload(kind: str, size: int) -> str:
    if kind.startswith("ordinary"):
        sample = (
            "Routine order status page. The customer asked to update the "
            "invoice and the team replied. Click Transfer to move money "
            "between accounts. "
        )
    else:
        sample = "i "
    return (sample * math.ceil(size / len(sample)))[:size]


def _p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    rank = math.ceil(0.95 * len(ordered))
    return ordered[rank - 1]


def _measure(scanner, text: str, runs: int) -> dict:
    for _ in range(2):
        scanner(text, where="bench", markup=False)

    samples = []
    for _ in range(runs):
        started = time.perf_counter()
        scanner(text, where="bench", markup=False)
        samples.append((time.perf_counter() - started) * 1000)

    tracemalloc.start()
    scanner(text, where="bench", markup=False)
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "runs": runs,
        "p50_ms": round(statistics.median(samples), 3),
        "p95_ms": round(_p95(samples), 3),
        "peak_mib": round(peak_bytes / (1024 * 1024), 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=9)
    parser.add_argument("--size", type=int, default=512 * 1024)
    parser.add_argument("--small-size", type=int, default=4 * 1024)
    args = parser.parse_args()
    if args.runs < 9:
        parser.error("--runs must be at least 9")
    if args.size < 1 or args.small_size < 1:
        parser.error("the sizes must be positive")

    cases = (
        ("ordinary", args.size),
        ("spaced", args.size),
        ("ordinary_small", args.small_size),
    )
    results = {
        "purpose": (
            "local synthetic scanner comparison; not an agent safety score"
        ),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cases": {},
    }
    for kind, size in cases:
        text = _payload(kind, size)
        reference = _measure(reference_scan, text, args.runs)
        production = _measure(_scan, text, args.runs)
        results["cases"][kind] = {
            "size_chars": size,
            "reference": reference,
            "production": production,
            "speedup_p50": round(
                reference["p50_ms"] / production["p50_ms"], 2
            )
            if production["p50_ms"]
            else None,
        }
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
