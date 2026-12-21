"""Measure the OCR path: what a cheaper image costs in recognition.

The scene-text pipeline reads a window capture with OCR.  On a 2258x1357
page that is about three seconds, and the obvious ways to make it cheaper
- crop to the region of interest, downsample, split the image into tiles
that can be read in parallel - all trade recognition for speed.  A speed
number without the recognition number is not a result, so this script
reports both.

For every image it reads:

* ``full``    - the whole image, the way the pipeline reads it today;
* ``scale50`` - the image downsampled by half;
* ``tiles2``  - the image cut into two halves that are read separately.

The lines of a variant are compared with the lines of ``full``: a line
counts as found when its normalised text appears in the other reading.
The report gives precision, recall, F1, an edit-distance based CER, the
p50/p95 latency, the CPU time, the peak resident memory and the size of
the text the variant produced.

Run from the repository root:

    python examples/bench_ocr_roi.py --image <png> --image <png> --runs 9

The numbers are local measurements on the given images.  They are not an
end-to-end scene-reading score: the scene pipeline also spends time on
the accessibility tree and on the contours.
"""
from __future__ import annotations

import argparse
import difflib
import json
import math
import re
import statistics
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from openeyes.backends.ocr import read_text  # noqa: E402

try:
    import psutil
except ImportError:  # pragma: no cover - optional
    psutil = None

#: What counts as the same line on both sides of the comparison.
_NOISE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")


def _normalize(text: str) -> str:
    return _NOISE.sub("", text.lower())


def _lines(items: list[dict]) -> list[str]:
    return [_normalize(item.get("text", "")) for item in items]


def _score(baseline: list[str], variant: list[str]) -> dict:
    """Line-level precision/recall/F1 and an edit-distance CER."""
    remaining = list(baseline)
    matched = 0
    for line in variant:
        if line and line in remaining:
            remaining.remove(line)
            matched += 1
    found = matched
    missed = len(baseline) - matched
    extra = len(variant) - matched
    precision = found / len(variant) if variant else 1.0
    recall = found / len(baseline) if baseline else 1.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if (precision + recall)
        else 0.0
    )
    left = "".join(baseline)
    right = "".join(variant)
    edits = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, left, right, autojunk=False
    ).get_opcodes():
        if tag != "equal":
            edits += max(i2 - i1, j2 - j1)
    return {
        "baseline_lines": len(baseline),
        "variant_lines": len(variant),
        "found": found,
        "missed": missed,
        "extra": extra,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "cer": round(edits / len(left), 4) if left else 0.0,
        "text_bytes": len(right.encode("utf-8")),
    }


def _variant_full(image: Image.Image) -> list[dict]:
    return read_text(np.asarray(image))


def _variant_scale(image: Image.Image, factor: float) -> list[dict]:
    width, height = image.size
    small = image.resize(
        (max(1, int(width * factor)), max(1, int(height * factor))),
        Image.LANCZOS,
    )
    items = read_text(np.asarray(small))
    for item in items:
        box = [
            [int(x / factor), int(y / factor)] for x, y in item.get("box", [])
        ]
        item["box"] = box
        if item.get("bbox"):
            x, y, w, h = item["bbox"]
            item["bbox"] = (
                int(x / factor), int(y / factor),
                int(w / factor), int(h / factor),
            )
    return items


def _variant_tiles(image: Image.Image, count: int) -> list[dict]:
    width, height = image.size
    step = height // count
    items: list[dict] = []
    for index in range(count):
        top = index * step
        bottom = height if index == count - 1 else (index + 1) * step
        tile = image.crop((0, top, width, bottom))
        for item in read_text(np.asarray(tile)):
            box = [
                [x, y + top] for x, y in item.get("box", [])
            ]
            item["box"] = box
            if item.get("bbox"):
                x, y, w, h = item["bbox"]
                item["bbox"] = (x, y + top, w, h)
            items.append(item)
    return items


VARIANTS = {
    "full": lambda image: _variant_full(image),
    "scale75": lambda image: _variant_scale(image, 0.75),
    "scale50": lambda image: _variant_scale(image, 0.5),
    "gray": lambda image: read_text(
        np.asarray(image.convert("L").convert("RGB"))
    ),
    "tiles2": lambda image: _variant_tiles(image, 2),
}


def _p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    rank = math.ceil(0.95 * len(ordered))
    return ordered[rank - 1]


class _MemoryWatcher:
    """The resident memory high-water mark of this process."""

    def __init__(self) -> None:
        self.peak = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._process = psutil.Process() if psutil else None

    def __enter__(self) -> _MemoryWatcher:
        if self._process is not None:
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
            except Exception:  # pragma: no cover - defensive
                return
            self.peak = max(self.peak, rss)
            self._stop.wait(0.02)


def _measure(variant, image: Image.Image, runs: int) -> dict:
    variant(image)  # warm the engine up
    samples = []
    cpu = []
    texts: list[list[str]] = []
    with _MemoryWatcher() as watcher:
        for _ in range(runs):
            started = time.perf_counter()
            started_cpu = time.process_time()
            items = variant(image)
            samples.append((time.perf_counter() - started) * 1000)
            cpu.append((time.process_time() - started_cpu) * 1000)
            texts.append(_lines(items))
    return {
        "runs": runs,
        "p50_ms": round(statistics.median(samples), 1),
        "p95_ms": round(_p95(samples), 1),
        "cpu_p50_ms": round(statistics.median(cpu), 1),
        "peak_rss_mib": round(watcher.peak / (1024 * 1024), 1),
        "lines": texts[0],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", action="append", default=[],
                        help="a PNG to read; repeatable")
    parser.add_argument("--runs", type=int, default=9)
    args = parser.parse_args()
    if not args.image:
        parser.error("at least one --image is needed")
    if args.runs < 9:
        parser.error("--runs must be at least 9")

    report = {
        "purpose": (
            "local OCR variant comparison on given images; "
            "not an end-to-end scene-reading score"
        ),
        "cases": {},
    }
    for path_text in args.image:
        path = Path(path_text)
        image = Image.open(path).convert("RGB")
        case = {"size": [image.size[0], image.size[1]], "variants": {}}
        baseline_lines: list[str] | None = None
        for name, variant in VARIANTS.items():
            measured = _measure(variant, image, args.runs)
            lines = measured.pop("lines")
            if baseline_lines is None:
                baseline_lines = lines
                measured["vs_full"] = {"reference": "full"}
            else:
                measured["vs_full"] = _score(baseline_lines, lines)
            case["variants"][name] = measured
        report["cases"][path.name] = case

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
