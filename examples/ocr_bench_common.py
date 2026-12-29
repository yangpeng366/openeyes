"""Shared measurement helpers for the OCR benchmark examples."""
from __future__ import annotations

import math
import re
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover - optional dependency
    psutil = None

_WHITESPACE = re.compile(r"\s+")


def canonical_line(text: str) -> str:
    """Normalise text without dropping non-Latin scripts or punctuation."""
    normalised = unicodedata.normalize("NFKC", str(text)).casefold()
    return _WHITESPACE.sub(" ", normalised).strip()


def extracted_lines(items: Iterable[dict[str, Any]]) -> tuple[list[str], int]:
    """Return non-empty canonical OCR lines and the number removed."""
    lines: list[str] = []
    removed = 0
    for item in items:
        line = canonical_line(item.get("text", ""))
        if line:
            lines.append(line)
        else:
            removed += 1
    return lines, removed


def levenshtein_distance(left: str, right: str) -> int:
    """Return the Levenshtein edit distance using two rows of memory."""
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for row, left_char in enumerate(left, start=1):
        current = [row]
        for column, right_char in enumerate(right, start=1):
            current.append(min(
                current[column - 1] + 1,
                previous[column] + 1,
                previous[column - 1] + (left_char != right_char),
            ))
        previous = current
    return previous[-1]


def line_score(reference: list[str], candidate: list[str]) -> dict[str, Any]:
    """Return line multiset precision, recall and F1."""
    reference_counts = Counter(reference)
    candidate_counts = Counter(candidate)
    matched = sum((reference_counts & candidate_counts).values())
    precision = matched / len(candidate) if candidate else 1.0
    recall = matched / len(reference) if reference else 1.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {
        "reference_lines": len(reference),
        "candidate_lines": len(candidate),
        "matched_lines": matched,
        "missed_lines": len(reference) - matched,
        "extra_lines": len(candidate) - matched,
        "line_precision": round(precision, 4),
        "line_recall": round(recall, 4),
        "line_f1": round(f1, 4),
    }


def text_score(reference: list[str], candidate: list[str]) -> dict[str, Any]:
    """Return line metrics plus character error rate against an independent gold."""
    result = line_score(reference, candidate)
    reference_text = "\n".join(reference)
    candidate_text = "\n".join(candidate)
    edits = levenshtein_distance(reference_text, candidate_text)
    result.update({
        "char_edits": edits,
        "reference_chars": len(reference_text),
        "edit_rate": round(edits / len(reference_text), 4)
        if reference_text else 0.0,
        "text_bytes": len(candidate_text.encode("utf-8")),
    })
    return result


def percentile(samples: list[float], fraction: float) -> float:
    """Nearest-rank percentile; the input must be non-empty."""
    if not samples:
        raise ValueError("percentile needs at least one sample")
    ordered = sorted(samples)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


class MemoryWatcher:
    """Sample this process's RSS while a measurement is running."""

    def __init__(self) -> None:
        self.start = 0
        self.peak = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._process = psutil.Process() if psutil else None

    def __enter__(self) -> MemoryWatcher:
        if self._process is not None:
            self.start = self._process.memory_info().rss
            self.peak = self.start
            self._thread = threading.Thread(target=self._watch, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _watch(self) -> None:
        assert self._process is not None
        while not self._stop.is_set():
            try:
                rss = self._process.memory_info().rss
            except Exception:  # pragma: no cover - process teardown race
                return
            self.peak = max(self.peak, rss)
            self._stop.wait(0.02)

    def report(self) -> dict[str, Any]:
        mib = 1024 * 1024
        return {
            "rss_start_mib": round(self.start / mib, 1),
            "rss_peak_mib": round(self.peak / mib, 1),
            "rss_peak_delta_mib": round(max(0, self.peak - self.start) / mib, 1),
            "rss_scope": (
                "single benchmark process after engine warm-up; "
                "model initialisation is excluded"
                if self._process is not None
                else "unavailable (install psutil)"
            ),
        }


def measure_call(call, runs: int) -> dict[str, Any]:
    """Measure a callable that returns OCR items."""
    call()  # warm-up
    wall_samples: list[float] = []
    cpu_samples: list[float] = []
    signatures: set[tuple[str, ...]] = set()
    first_lines: list[str] = []
    empty_removed = 0
    with MemoryWatcher() as watcher:
        for _ in range(runs):
            wall_started = time.perf_counter()
            cpu_started = time.process_time()
            items = call()
            wall_samples.append((time.perf_counter() - wall_started) * 1000)
            cpu_samples.append((time.process_time() - cpu_started) * 1000)
            lines, removed = extracted_lines(items)
            first_lines = first_lines or lines
            empty_removed = max(empty_removed, removed)
            signatures.add(tuple(lines))
    result = {
        "runs": runs,
        "p50_ms": round(percentile(wall_samples, 0.50), 1),
        "p95_ms": round(percentile(wall_samples, 0.95), 1),
        "cpu_p50_ms": round(percentile(cpu_samples, 0.50), 1),
        "stable_text": len(signatures) == 1,
        "empty_lines_removed": empty_removed,
        "lines": first_lines,
    }
    result.update(watcher.report())
    return result
