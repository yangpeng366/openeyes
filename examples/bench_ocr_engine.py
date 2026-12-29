"""Compare RapidOCR detector resize settings on the same RGB input.

Each variant runs in its own process so the peak-RSS delta belongs to one
configuration instead of accumulating every engine built during the run.

The report distinguishes two cases:

* with ``--gold-file``: line precision/recall/F1 and Levenshtein CER against
  independent expected text;
* without it: only agreement to the default engine. Agreement is not accuracy.

Run from the repository root:

    python examples/bench_ocr_engine.py --image page.png --runs 9
    python examples/bench_ocr_engine.py --image page.png --gold-file gold.txt

``min_height`` and detector-only variants are deliberately absent. In the
installed RapidOCR, ``min_height`` is a detector letterbox parameter rather
than a small-text filter, and detector-only output has boxes but no text.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from examples.ocr_bench_common import (  # noqa: E402
    canonical_line,
    measure_call,
    text_score,
)
from openeyes.backends.ocr import (  # noqa: E402
    RapidOCREngine,
    ocr_engine,
    read_text,
)

VARIANTS: dict[str, int | None] = {
    "default": None,
    "max_side_736": 736,
    "max_side_1280": 1280,
}


def _build_engine(name: str) -> Any:
    side = VARIANTS[name]
    if side is None:
        return ocr_engine()
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCREngine(RapidOCR(max_side_len=side))


def _worker(args: argparse.Namespace) -> int:
    import numpy as np
    from PIL import Image

    image = Image.open(args.image[0]).convert("RGB")
    pixels = np.asarray(image)
    engine = _build_engine(args.variant)

    def call() -> list[dict[str, Any]]:
        return read_text(pixels, engine=engine)

    measured = measure_call(call, args.runs)
    measured["variant"] = args.variant
    print(json.dumps(measured, ensure_ascii=False))
    return 0


def _run_worker(image: Path, variant: str, runs: int) -> dict[str, Any]:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "--variant", variant,
        "--image", str(image),
        "--runs", str(runs),
    ]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"worker {variant} failed with exit {completed.returncode}: "
            f"{completed.stderr.strip() or completed.stdout.strip()}"
        )
    return json.loads(completed.stdout)


def _gold_lines(path: Path | None) -> list[str] | None:
    if path is None:
        return None
    text = path.read_text(encoding="utf-8")
    lines = [canonical_line(line) for line in text.splitlines()]
    return [line for line in lines if line]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", action="append", default=[],
                        help="an image to read; repeatable")
    parser.add_argument("--gold-file", type=Path,
                        help="UTF-8 expected text, one logical OCR line per line")
    parser.add_argument("--runs", type=int, default=9)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--variant", choices=sorted(VARIANTS),
                        help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        if not args.image or args.variant is None:
            parser.error("worker needs --image and --variant")
        return _worker(args)
    if not args.image:
        parser.error("at least one --image is needed")
    if args.runs < 9:
        parser.error("--runs must be at least 9")

    gold_lines = _gold_lines(args.gold_file)
    report: dict[str, Any] = {
        "purpose": (
            "local RapidOCR configuration comparison; agreement to default "
            "is not recognition accuracy"
        ),
        "runs": args.runs,
        "gold_file": str(args.gold_file) if args.gold_file else None,
        "reference_kind": "independent_gold" if gold_lines is not None
        else "default_engine_agreement",
        "rss_isolation": "one subprocess per image/variant after warm-up",
        "cases": {},
    }

    for image_text in args.image:
        image = Path(image_text)
        case: dict[str, Any] = {
            "size": None,
            "variants": {},
        }
        baseline_lines: list[str] | None = None
        for variant in VARIANTS:
            measured = _run_worker(image, variant, args.runs)
            if case["size"] is None:
                from PIL import Image

                with Image.open(image) as opened:
                    case["size"] = [opened.width, opened.height]
            lines = measured.pop("lines")
            if variant == "default":
                baseline_lines = lines
            if gold_lines is not None:
                score = text_score(gold_lines, lines)
                score["cer"] = score.pop("edit_rate")
                measured["recognition"] = score
            elif baseline_lines is not None:
                measured["agreement_to_default"] = text_score(
                    baseline_lines, lines)
            case["variants"][variant] = measured
        report["cases"][image.name] = case

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
