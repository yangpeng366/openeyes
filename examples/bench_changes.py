"""Measure the change accumulator only; capture, models and screens are excluded."""
from __future__ import annotations

import argparse
import json
import time

from openeyes.agent.change import (
    ChangeEvent,
    ChangePolicy,
    PendingChanges,
)


def percentile(values: list[int], fraction: float) -> int:
    ordered = sorted(values)
    return ordered[round((len(ordered) - 1) * fraction)]


def make_event(sequence: int, payload: int) -> ChangeEvent:
    return ChangeEvent(
        sequence=sequence,
        domain="element",
        magnitude=0.5,
        summary="x" * payload,
        occurred_monotonic_ns=sequence * 1_000_000,
    )


def run(events: int, payload_chars: int, distinct: int) -> dict[str, object]:
    policy = ChangePolicy(max_events=64, max_summary_chars=2000, dedup_window_ms=0)
    pending = PendingChanges(policy=policy)
    summaries: list[int] = []

    started = time.perf_counter_ns()
    for sequence in range(1, events + 1):
        pending.merge(make_event(sequence, payload_chars))
        if sequence % 8 == 0:
            summaries.append(len(pending.summary_through(sequence).events))
    merge_elapsed_ns = time.perf_counter_ns() - started

    started = time.perf_counter_ns()
    for _ in range(events):
        pending.should_flush()
    flush_elapsed_ns = time.perf_counter_ns() - started

    return {
        "scope": ("change accumulator only; excludes capture, diffing, transport "
                  "and model"),
        "events": events,
        "payload_chars": payload_chars,
        "distinct": distinct,
        "merge_and_summary": {
            "elapsed_ms": round(merge_elapsed_ns / 1_000_000, 3),
            "events_per_second": round(events * 1_000_000_000 / merge_elapsed_ns, 1),
            "pending_after": pending.pending_count,
            "dropped_after": pending.dropped_count,
        },
        "flush_decision": {
            "elapsed_ms": round(flush_elapsed_ns / 1_000_000, 3),
            "decisions_per_second": round(
                events * 1_000_000_000 / flush_elapsed_ns, 1),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=10_000)
    parser.add_argument("--payload-chars", type=int, default=24)
    parser.add_argument("--distinct", type=int, default=0)
    args = parser.parse_args()
    if args.events < 1 or args.payload_chars < 1:
        parser.error("--events and --payload-chars must be positive")
    print(json.dumps(run(args.events, args.payload_chars, args.distinct), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
