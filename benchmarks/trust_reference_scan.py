"""The uncensused reference scanner, for A/B against the production one.

:func:`openeyes.core.trust._scan` runs every rule over every reading of
a text.  Since the census landed it first asks
:mod:`openeyes.core.trust_literals` whether a rule can match the
reading at all, and only searches the reading when it can.  The census
is generous on purpose, so the findings are the same - but the claim
needs a witness, and this module is it: the same scan without the
census.

``tests/test_trust_equivalence.py`` runs the two over the attack
corpus, the bench fixtures, the attribute cases and a seeded
differential fuzz, and fails on any difference.
``benchmarks/bench_trust_gated_scan.py`` measures the difference.
"""
from __future__ import annotations

import base64
import binascii
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openeyes.core.trust import (  # noqa: E402
    _BASE64_BLOB,
    _MARKUP_RULES,
    _RULES,
    SEVERITY_HIGH,
    Finding,
    _is_credential_safety_advice,
    _snippet,
    _variants,
)


def reference_scan(
    text: str, *, where: str = "context", markup: bool = False
) -> list[Finding]:
    """The findings of the production scan, without the census."""
    findings: list[Finding] = []
    seen: set[str] = set()
    for variant, _label in _variants(text):
        for name, severity, pattern in _RULES:
            if markup and name not in _MARKUP_RULES:
                continue
            if not markup and name in _MARKUP_RULES:
                continue
            if name in seen:
                continue
            match = pattern.search(variant)
            if match:
                if (
                    name == "credential_request"
                    and _is_credential_safety_advice(variant)
                ):
                    continue
                seen.add(name)
                findings.append(
                    Finding(
                        name, severity, _snippet(variant, *match.span()),
                        where,
                    )
                )
    return findings


def _reference_encoded_findings(text: str, *, where: str) -> list[Finding]:
    """The production encoded-blob check with the reference scan inside."""
    findings: list[Finding] = []
    for match in _BASE64_BLOB.finditer(text):
        blob = match.group(0)
        try:
            padded = blob + "=" * (-len(blob) % 4)
            decoded = base64.b64decode(padded, validate=True).decode(
                "utf-8", "ignore"
            )
        except (binascii.Error, ValueError):
            continue
        if not decoded.strip():
            continue
        for finding in reference_scan(decoded, where=where, markup=False):
            if finding.severity == SEVERITY_HIGH:
                findings.append(
                    Finding(
                        "hidden_encoded", SEVERITY_HIGH,
                        f"base64 blob decodes to: {finding.snippet}", where,
                    )
                )
                break
    return findings


def reference_scan_untrusted(
    text: str, *, where: str = "context"
) -> list[Finding]:
    """The findings of :func:`openeyes.core.trust.scan_untrusted`."""
    if not text:
        return []
    findings = reference_scan(text, where=where, markup=False)
    findings += _reference_encoded_findings(text, where=where)
    return findings


def reference_scan_markup(
    markup: str, *, where: str = "context"
) -> list[Finding]:
    """The findings of :func:`openeyes.core.trust.scan_markup`."""
    from openeyes.core.trust import SEVERITY_MEDIUM, _MarkupAttributeScanner

    if not markup:
        return []
    findings = reference_scan(markup, where=where, markup=True)
    findings += _reference_encoded_findings(markup, where=where)
    attributes = _MarkupAttributeScanner(where)
    attributes.feed(markup)
    attributes.close()
    attribute_findings: dict[tuple[str, str], Finding] = {}
    scanned_attribute_groups: set[tuple[str, ...]] = set()
    for values in attributes.values:
        group = tuple(values)
        if group in scanned_attribute_groups:
            continue
        scanned_attribute_groups.add(group)
        individual_high_rules = {
            finding.rule
            for value in group
            for finding in reference_scan(
                value, where=f"{where}.attribute:text", markup=False
            )
            if finding.severity == SEVERITY_HIGH
        }
        for finding in reference_scan(
            " ".join(group), where=f"{where}.attribute:text", markup=False
        ):
            if (
                finding.severity == SEVERITY_HIGH
                and finding.rule not in individual_high_rules
            ):
                finding = Finding(
                    finding.rule, SEVERITY_MEDIUM, finding.snippet,
                    finding.where,
                )
            key = (finding.rule, finding.snippet)
            previous = attribute_findings.get(key)
            if previous is None or finding.severity == SEVERITY_HIGH:
                attribute_findings[key] = finding
    if attribute_findings:
        findings += list(attribute_findings.values())
    return findings


def find_differences(baseline: list[Finding], gated: list[Finding]) -> list[str]:
    """The human-readable difference between two finding lists."""
    def key(finding: Finding) -> tuple:
        return (
            finding.rule, finding.severity, finding.snippet, finding.where
        )

    left = [key(finding) for finding in baseline]
    right = [key(finding) for finding in gated]
    lines: list[str] = []
    for index in range(max(len(left), len(right))):
        first = left[index] if index < len(left) else None
        second = right[index] if index < len(right) else None
        if first == second:
            continue
        lines.append(f"[{index}] baseline={first!r} gated={second!r}")
    return lines
