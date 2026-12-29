"""Contract tests for the OCR benchmark's text scoring."""
from __future__ import annotations

from examples.ocr_bench_common import (
    canonical_line,
    extracted_lines,
    levenshtein_distance,
    percentile,
)


def test_canonical_line_keeps_non_latin_text_and_folds_width_case():
    assert canonical_line("  中文  ＡＢＣ  ") == "中文 abc"
    assert canonical_line("Привет") == "привет"


def test_extracted_lines_drops_only_empty_canonical_lines():
    lines, removed = extracted_lines([
        {"text": "  First\tline  "},
        {"text": " \t "},
        {"text": ""},
        {"text": "Второй"},
    ])

    assert lines == ["first line", "второй"]
    assert removed == 2


def test_levenshtein_distance_is_true_edit_distance():
    # SequenceMatcher reports a different ratio-derived distance for this
    # pair; OCR CER must use the insertion/deletion/substitution recurrence.
    assert levenshtein_distance("bbabcbbbb", "cacab") == 6


def test_percentile_uses_nearest_rank():
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.50) == 2.0
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.95) == 4.0
