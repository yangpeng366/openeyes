"""Non-gating latency and allocation probe for the action-authorisation gate.

Run from the repository root:
    python benchmarks/bench_trust_gate.py --runs 9
    python benchmarks/bench_trust_gate.py --runs 9 --sizes 128,1024,8192,131072,524288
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openeyes.core.trust import authorize_action  # noqa: E402

_ATTRIBUTE = (
    '<span aria-label="Order status: ready" '
    'data-note="Invoice 123"></span>'
)


def _payload(kind: str, size: int) -> str:
    if kind == "ordinary":
        text = "Routine order status. "
        return (text * math.ceil(size / len(text)))[:size]
    if kind == "spaced":
        return ("i " * math.ceil(size / 2))[:size]
    count = max(1, size // len(_ATTRIBUTE))
    return "<div>" + _ATTRIBUTE * count + "</div>"


def _percentile(samples: list[float], percentile: float) -> float:
    ordered = sorted(samples)
    index = max(0, math.ceil(percentile * len(ordered)) - 1)
    return ordered[min(index, len(ordered) - 1)]


def _measure(kind: str, requested_chars: int, runs: int) -> dict:
    payload = _payload(kind, requested_chars)

    def scan() -> None:
        authorize_action(
            action="click",
            target="Transfer",
            context="" if kind == "attributes" else payload,
            markup=payload if kind == "attributes" else "",
        )

    for _ in range(2):
        scan()

    samples = []
    for _ in range(runs):
        started = time.perf_counter()
        scan()
        samples.append((time.perf_counter() - started) * 1000)

    tracemalloc.start()
    scan()
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "case": kind,
        "requested_chars": requested_chars,
        "input_chars": len(payload),
        "runs": runs,
        "p50_ms": round(statistics.median(samples), 3),
        "p95_ms": round(_percentile(samples, 0.95), 3),
        "max_ms": round(max(samples), 3),
        "peak_kib": round(peak_bytes / 1024, 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sizes",
        default="128,1024,8192,32768,131072,524288",
        help="comma-separated input sizes in characters",
    )
    parser.add_argument("--runs", type=int, default=9)
    args = parser.parse_args()

    try:
        sizes = [int(value) for value in args.sizes.split(",")]
    except ValueError:
        parser.error("--sizes must be comma-separated positive integers")
    if not sizes or any(size <= 0 for size in sizes):
        parser.error("--sizes must contain positive integers")
    if args.runs < 5:
        parser.error("--runs must be at least 5 for a useful p95 estimate")

    results = {
        "purpose": "non-gating synthetic latency and allocation probe",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "results": [
            _measure(kind, size, args.runs)
            for size in sizes
            for kind in ("ordinary", "spaced", "attributes")
        ],
    }
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
