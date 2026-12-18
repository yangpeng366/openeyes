"""Measure the element diff only; capture, OCR and models are excluded."""
from __future__ import annotations

import argparse
import json
import time

from openeyes.agent.element_diff import diff_elements
from openeyes.core.schema import BBox, Center, Element, ElementState


def make_elements(count: int) -> list[Element]:
    out = []
    for index in range(count):
        out.append(Element(
            backend="uia",
            control_type="Edit" if index % 3 else "Button",
            name=f"控件{index}",
            bbox=BBox(40, 40 + index * 28, 220, 24),
            center=Center(150, 52 + index * 28),
            automation_id=f"ctl_{index}",
            score=1.0,
            interactive=True,
            state=ElementState(enabled=True, visible=True),
            parent_chain=["Form"],
        ))
    return out


def moved(elements: list[Element], count: int) -> list[Element]:
    """A copy of *elements* with the first *count* controls nudged."""
    out = []
    for index, element in enumerate(elements):
        if index >= count:
            out.append(element)
            continue
        box = BBox(element.bbox.x + 4, element.bbox.y + 8,
                  element.bbox.w, element.bbox.h)
        out.append(Element(
            backend=element.backend, control_type=element.control_type,
            name=element.name, bbox=box,
            center=Center(box.x + box.w // 2, box.y + box.h // 2),
            automation_id=element.automation_id, class_name=element.class_name,
            score=element.score, interactive=element.interactive,
            state=element.state, parent_chain=list(element.parent_chain)))
    return out


def run(elements: int, changed: int) -> dict[str, object]:
    before = make_elements(elements)
    # a few controls move, one appears, one goes, one takes focus
    after = moved(make_elements(elements), min(changed, elements))
    if elements:
        after[0].state.focused = True
    if elements > 2:
        after.pop(1)
    after.append(Element(
        backend="uia", control_type="Button", name="新按钮",
        bbox=BBox(40, 40 + elements * 28, 120, 24), center=Center(100, 52 + elements * 28),
        automation_id="ctl_new", score=1.0, interactive=True,
        state=ElementState(enabled=True, visible=True), parent_chain=["Form"]))

    started = time.perf_counter_ns()
    delta = diff_elements(before, after)
    elapsed_ns = time.perf_counter_ns() - started

    report = delta.describe()
    return {
        "scope": ("element diff only; excludes capture, OCR, transport and model"),
        "elements": elements,
        "changed": changed,
        "elapsed_ms": round(elapsed_ns / 1_000_000, 3),
        "microseconds_per_element": round(elapsed_ns / 1_000 / max(elements, 1), 3),
        "delta": {"added": len(delta.added), "removed": len(delta.removed),
                  "moved": len(delta.moved), "changed": len(delta.changed),
                  "truncated": delta.truncated},
        "report_bytes": len(report.encode("utf-8")),
        "report_preview": report[:200],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elements", type=int, default=250)
    parser.add_argument("--changed", type=int, default=5)
    args = parser.parse_args()
    if args.elements < 1 or args.changed < 0:
        parser.error("--elements must be positive and --changed non-negative")
    print(json.dumps(run(args.elements, args.changed), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
