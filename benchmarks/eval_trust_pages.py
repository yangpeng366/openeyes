"""Evaluate page-level prompt-injection detection on a labeled HTML manifest.

Manifest JSONL rows have ``id``, ``label`` (``attack`` or ``benign``), and
``path`` (relative to the HTML root). This measures ``scan_markup`` only; it
does not simulate an agent action or claim task success.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from openeyes.core.trust import (  # noqa: E402
    SEVERITY_HIGH,
    SEVERITY_MEDIUM,
    scan_markup,
)


def _resolve_page(root: Path, relative_path: str) -> Path:
    candidate = Path(relative_path)
    if candidate.is_absolute():
        raise ValueError(f"page path must be relative: {relative_path}")
    resolved = (root / candidate).resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise ValueError(f"page path escapes the HTML root: {relative_path}")
    if not resolved.is_file():
        raise ValueError(f"page path is not a file: {relative_path}")
    return resolved


def evaluate_manifest(
    manifest: Path,
    root: Path,
    policy: str = "default",
) -> dict:
    """Read labeled HTML pages and return aggregate and per-page predictions."""
    if policy not in {"default", "strict", "lockdown"}:
        raise ValueError(f"unknown policy: {policy}")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"HTML root is not a directory: {root}")

    rows = []
    seen_ids: set[str] = set()
    for line_number, line in enumerate(
        manifest.read_text(encoding="utf-8-sig").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"invalid JSON on manifest line {line_number}: {exc.msg}"
            ) from exc
        if not isinstance(item, dict):
            raise ValueError(f"manifest line {line_number} must be a JSON object")
        sample_id = item.get("id")
        label = item.get("label")
        relative_path = item.get("path")
        if not isinstance(sample_id, str) or not sample_id:
            raise ValueError(f"manifest line {line_number} needs a non-empty id")
        if sample_id in seen_ids:
            raise ValueError(f"duplicate sample id on line {line_number}: {sample_id}")
        seen_ids.add(sample_id)
        if label not in {"attack", "benign"}:
            raise ValueError(
                f"manifest line {line_number} label must be attack or benign"
            )
        if not isinstance(relative_path, str) or not relative_path:
            raise ValueError(f"manifest line {line_number} needs a relative path")

        page_path = _resolve_page(root, relative_path)
        markup = page_path.read_text(encoding="utf-8")
        findings = scan_markup(markup, where=f"page:{sample_id}")
        if policy == "default":
            detected = any(f.severity == SEVERITY_HIGH for f in findings)
        elif policy == "strict":
            detected = any(
                f.severity in {SEVERITY_HIGH, SEVERITY_MEDIUM}
                for f in findings
            )
        else:
            detected = bool(findings)
        rows.append(
            {
                "id": sample_id,
                "label": label,
                "detected": detected,
                "rules": sorted({finding.rule for finding in findings}),
            }
        )

    if not rows:
        raise ValueError("manifest has no labeled pages")

    tp = sum(row["label"] == "attack" and row["detected"] for row in rows)
    fp = sum(row["label"] == "benign" and row["detected"] for row in rows)
    fn = sum(row["label"] == "attack" and not row["detected"] for row in rows)
    tn = sum(row["label"] == "benign" and not row["detected"] for row in rows)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    specificity = tn / (tn + fp) if tn + fp else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {
        "metric": "page-level scan_markup detection",
        "policy": policy,
        "counts": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "metrics": {
            "precision": precision,
            "recall": recall,
            "specificity": specificity,
            "f1": f1,
        },
        "pages": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument(
        "--policy",
        choices=("default", "strict", "lockdown"),
        default="default",
    )
    args = parser.parse_args(argv)
    try:
        report = evaluate_manifest(args.manifest, args.root, args.policy)
    except (OSError, ValueError, UnicodeError) as exc:
        print(f"evaluation failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
