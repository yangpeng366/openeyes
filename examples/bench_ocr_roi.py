"""Measure what a cheaper OCR image costs, against gold or the default.

For every image the script reads:

* ``full``    - the whole image in RGB, through the shipped OCR adapter;
* ``scale75`` / ``scale50`` - Lanczos downsampling;
* ``gray``    - grayscale converted back to three-channel RGB;
* ``tiles2``  - two serial half-height tiles, with coordinates restored.

With ``--gold-file`` the report contains recognition precision/recall/F1 and
Levenshtein CER. Without it the report contains only agreement to ``full``;
that is not recognition accuracy. Empty OCR lines are discarded before both
metrics.

Run from the repository root:

    python examples/bench_ocr_roi.py --image page.png --runs 9
    python examples/bench_ocr_roi.py --image page.png --gold-file gold.txt

The tile split is intentionally a hard midpoint in this experiment. A line
that crosses the cut is information loss, and the gold score should expose it
rather than hide it. This script does not claim an end-to-end scene score.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from examples.ocr_bench_common import (  # noqa: E402
    canonical_line,
    measure_call,
    text_score,
)
from openeyes.backends.ocr import read_text  # noqa: E402

Variant = Callable[[Image.Image], list[dict[str, Any]]]


def _read(image: Image.Image) -> list[dict[str, Any]]:
    return read_text(np.asarray(image.convert("RGB")))


def _scale(image: Image.Image, factor: float) -> list[dict[str, Any]]:
    width, height = image.size
    small = image.resize(
        (max(1, int(width * factor)), max(1, int(height * factor))),
        Image.Resampling.LANCZOS,
    )
    items = _read(small)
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


def _tiles(image: Image.Image, count: int) -> list[dict[str, Any]]:
    width, height = image.size
    step = height // count
    items: list[dict[str, Any]] = []
    for index in range(count):
        top = index * step
        bottom = height if index == count - 1 else (index + 1) * step
        tile = image.crop((0, top, width, bottom))
        for item in _read(tile):
            box = [[x, y + top] for x, y in item.get("box", [])]
            item["box"] = box
            if item.get("bbox"):
                x, y, w, h = item["bbox"]
                item["bbox"] = (x, y + top, w, h)
            items.append(item)
    return items


VARIANTS: dict[str, Variant] = {
    "full": _read,
    "scale75": lambda image: _scale(image, 0.75),
    "scale50": lambda image: _scale(image, 0.50),
    "gray": lambda image: _read(image.convert("L").convert("RGB")),
    "tiles2": lambda image: _tiles(image, 2),
}


def _gold_lines(path: Path | None) -> list[str] | None:
    if path is None:
        return None
    lines = [canonical_line(line) for line in path.read_text(
        encoding="utf-8").splitlines()]
    return [line for line in lines if line]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", action="append", default=[],
                        help="an image to read; repeatable")
    parser.add_argument("--gold-file", type=Path,
                        help="UTF-8 expected text, one logical OCR line per line")
    parser.add_argument("--runs", type=int, default=9)
    args = parser.parse_args()
    if not args.image:
        parser.error("at least one --image is needed")
    if args.runs < 9:
        parser.error("--runs must be at least 9")

    gold_lines = _gold_lines(args.gold_file)
    report: dict[str, Any] = {
        "purpose": (
            "local OCR image-variant comparison; agreement to full is not "
            "recognition accuracy"
        ),
        "runs": args.runs,
        "gold_file": str(args.gold_file) if args.gold_file else None,
        "reference_kind": "independent_gold" if gold_lines is not None
        else "full_image_agreement",
        "rss_scope": "process-level, not isolated per variant",
        "tile_boundary_risk": "hard midpoint; lines crossing it can be lost",
        "cases": {},
    }

    for image_text in args.image:
        path = Path(image_text)
        with Image.open(path) as opened:
            image = opened.convert("RGB")
        case: dict[str, Any] = {
            "size": [image.width, image.height],
            "variants": {},
        }
        baseline_lines: list[str] | None = None
        for name, variant in VARIANTS.items():
            measured = measure_call(partial(variant, image), args.runs)
            lines = measured.pop("lines")
            if name == "full":
                baseline_lines = lines
            if gold_lines is not None:
                score = text_score(gold_lines, lines)
                score["cer"] = score.pop("edit_rate")
                measured["recognition"] = score
            elif baseline_lines is not None:
                measured["agreement_to_default"] = text_score(
                    baseline_lines, lines)
            case["variants"][name] = measured
        report["cases"][path.name] = case

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
