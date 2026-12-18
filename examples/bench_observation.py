"""Measure the observation handoff only; capture, encoding and models are excluded."""
from __future__ import annotations

import argparse
import json
import time

from openeyes.agent.observe import ObservationFrame, ObservationSession


def percentile(values: list[int], fraction: float) -> int:
    ordered = sorted(values)
    return ordered[round((len(ordered) - 1) * fraction)]


def make_frame(sequence: int, payload: bytes) -> ObservationFrame:
    return ObservationFrame(
        sequence=sequence,
        captured_monotonic_ns=sequence,
        source_id="synthetic",
        coordinate_space="window_physical_px",
        origin_xy=(0, 0),
        size_xy=(1280, 720),
        payload=payload,
    )


def run(frames: int, payload_bytes: int) -> dict[str, object]:
    payload = bytes(payload_bytes)

    overwrite = ObservationSession(max_frame_bytes=payload_bytes)
    started = time.perf_counter_ns()
    for sequence in range(1, frames + 1):
        overwrite.publish(make_frame(sequence, payload))
    overwrite_elapsed_ns = time.perf_counter_ns() - started
    latest = overwrite.next_cycle()

    handoff = ObservationSession(max_frame_bytes=payload_bytes)
    cycle_ns: list[int] = []
    started = time.perf_counter_ns()
    for sequence in range(1, frames + 1):
        cycle_started = time.perf_counter_ns()
        handoff.publish(make_frame(sequence, payload))
        handoff.next_cycle(after_sequence=sequence - 1)
        cycle_ns.append(time.perf_counter_ns() - cycle_started)
    handoff_elapsed_ns = time.perf_counter_ns() - started

    return {
        "scope": "observation session handoff only; excludes capture, encoding, transport and model",
        "frames": frames,
        "payload_bytes": payload_bytes,
        "replace_latest": {
            "elapsed_ms": round(overwrite_elapsed_ns / 1_000_000, 3),
            "publish_frames_per_second": round(
                frames * 1_000_000_000 / overwrite_elapsed_ns, 1
            ),
            "dropped_frames": overwrite.dropped_frames,
            "buffered_frames": overwrite.buffered_frames,
            "latest_sequence": latest.frame.sequence if latest else None,
        },
        "publish_and_consume": {
            "elapsed_ms": round(handoff_elapsed_ns / 1_000_000, 3),
            "cycles_per_second": round(
                frames * 1_000_000_000 / handoff_elapsed_ns, 1
            ),
            "cycle_latency_us_p50": round(percentile(cycle_ns, 0.50) / 1_000, 2),
            "cycle_latency_us_p95": round(percentile(cycle_ns, 0.95) / 1_000, 2),
            "dropped_frames": handoff.dropped_frames,
            "buffered_frames": handoff.buffered_frames,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=10_000)
    parser.add_argument("--payload-bytes", type=int, default=256 * 1024)
    args = parser.parse_args()
    if args.frames < 1 or args.payload_bytes < 1:
        parser.error("--frames and --payload-bytes must be positive")
    print(json.dumps(run(args.frames, args.payload_bytes), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
