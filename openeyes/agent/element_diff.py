"""Which controls changed between two observations.

A screenshot says the screen moved. An element list says *what* moved: this
button appeared, that field left, the dialog shifted, the box took focus. The
element list is also what the rest of OpenEyes already believes in - the
degradation chain is `uia -> cdp -> vision`, structured first, pixels last -
so it is the right thing to diff.

The unit is the element, not the character and not the pixel. A character
trajectory is a rendering of a document, and a pixel diff is blind to state
that is not on screen. An element has an identity that survives a move, so
"moved" is distinguishable from "gone and another one arrived".

Identity is `automation_id` when the backend offers one, because that is the
identifier that survives a label change at runtime - a countdown, a spinner,
a status line. Without it the identity is the control type plus the visible
name. Two elements that still share an identity are told apart by position,
so a page with two unnamed OK buttons does not merge them into one.

The delta is bounded: a window that rebuilds its whole tree produces a large
added/removed pair, and the caller gets a truncated delta with the counts it
dropped rather than an unbounded list.

The module is inert: it compares two lists the caller hands it. It does not
capture, does not scan, does not talk to a model and does not move anything.
"""
from __future__ import annotations

from dataclasses import dataclass

from openeyes.agent.change import DOMAIN_ELEMENT, ChangeEvent
from openeyes.core.schema import Element

#: A control appeared.
ADDED = "added"
#: A control went away.
REMOVED = "removed"
#: A control is still there, somewhere else.
MOVED = "moved"
#: A control is still there, but something about it changed.
CHANGED = "changed"

#: How much each kind of change is worth, on the 0..1 scale the change
#: accumulator uses. A control appearing or disappearing is the strongest
#: signal a desktop agent can get; a control moving is weaker, because a
#: reflow moves everything.
MAGNITUDE = {ADDED: 0.6, REMOVED: 0.6, MOVED: 0.3, CHANGED: 0.4}


_FIELD_NAMES = (
    "name",
    "enabled",
    "visible",
    "focused",
    "selected",
    "interactive",
    "class_name",
    "parent_chain",
    "value",
)


def element_identity(element: Element) -> tuple[str, str, str]:
    """A key that survives a move but not a different control.

    `automation_id` first: it is the identifier the accessibility tree gives
    a control, and it keeps pointing at the same control when the label
    changes. Without it, the control type plus the visible name is the best
    available answer.
    """
    automation_id = (element.automation_id or "").strip()
    if automation_id:
        return (element.backend, element.control_type, "id:" + automation_id)
    return (element.backend, element.control_type, "name:" + (element.name or ""))


def _state_of(element: Element) -> tuple:
    state = element.state
    return (
        element.name or "",
        state.enabled,
        state.visible,
        state.focused,
        state.selected,
        element.interactive,
        element.class_name or "",
        tuple(element.parent_chain or ()),
        element.value or "",
    )


def _position_of(element: Element) -> tuple[int, int]:
    return (element.bbox.x, element.bbox.y)


def _index_snapshot(elements: list[Element]) -> dict[tuple[str, str, str], list[Element]]:
    """Group elements by identity, disambiguating repeats by position."""
    groups: dict[tuple[str, str, str], list[Element]] = {}
    for element in elements:
        groups.setdefault(element_identity(element), []).append(element)
    for members in groups.values():
        if len(members) > 1:
            members.sort(key=lambda e: (_position_of(e), e.name or ""))
    return groups


def _key_for(identity: tuple[str, str, str], index: int) -> tuple[str, str, str, int]:
    return (identity[0], identity[1], identity[2], index)


@dataclass(frozen=True)
class ElementMove:
    """A control that is still there, at a different place."""

    identity: tuple[str, str, str]
    name: str
    before_bbox: tuple[int, int, int, int]
    after_bbox: tuple[int, int, int, int]

    @property
    def delta_xy(self) -> tuple[int, int]:
        return (self.after_bbox[0] - self.before_bbox[0],
                self.after_bbox[1] - self.before_bbox[1])

    def describe(self) -> str:
        return (f"{self.name!r} moved {self.before_bbox[:2]} -> "
                f"{self.after_bbox[:2]}")


@dataclass(frozen=True)
class ElementChange:
    """A control that is still there, with a different state."""

    identity: tuple[str, str, str]
    name: str
    field: str
    before: object
    after: object

    def describe(self) -> str:
        return f"{self.name!r} {self.field}: {self.before!r} -> {self.after!r}"


@dataclass(frozen=True)
class ElementDelta:
    """What changed between two element lists."""

    added: tuple[Element, ...] = ()
    removed: tuple[Element, ...] = ()
    moved: tuple[ElementMove, ...] = ()
    changed: tuple[ElementChange, ...] = ()
    dropped: int = 0
    truncated: bool = False

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.removed or self.moved or self.changed)

    @property
    def total(self) -> int:
        return len(self.added) + len(self.removed) + len(self.moved) + len(self.changed)

    def kinds(self) -> tuple[str, ...]:
        """Which kinds of change happened, in a stable order."""
        out = []
        for kind in (ADDED, REMOVED, MOVED, CHANGED):
            if getattr(self, kind):
                out.append(kind)
        return tuple(out)

    def describe(self) -> str:
        """One compact block: what changed, in words a model can read."""
        if self.is_empty:
            return ""
        lines = []
        for element in self.added:
            lines.append(f"+ {element.control_type} {element.name!r} @"
                         f"{element.bbox.x},{element.bbox.y}")
        for element in self.removed:
            lines.append(f"- {element.control_type} {element.name!r} @"
                         f"{element.bbox.x},{element.bbox.y}")
        for move in self.moved:
            lines.append(f"~ {move.describe()}")
        for change in self.changed:
            lines.append(f"* {change.describe()}")
        if self.truncated:
            lines.append(f"(+{self.dropped} more, truncated)")
        return "\n".join(lines)

    def to_change_events(self, sequence: int, occurred_monotonic_ns: int,
                         *, max_events: int = 64) -> list[ChangeEvent]:
        """Turn the delta into change events the accumulator can merge."""
        events: list[ChangeEvent] = []
        for element in self.added:
            events.append(ChangeEvent(
                sequence=sequence, domain=DOMAIN_ELEMENT, magnitude=MAGNITUDE[ADDED],
                summary=f"added {element.control_type} {element.name!r} "
                        f"@{element.bbox.x},{element.bbox.y}",
                occurred_monotonic_ns=occurred_monotonic_ns))
        for element in self.removed:
            events.append(ChangeEvent(
                sequence=sequence, domain=DOMAIN_ELEMENT, magnitude=MAGNITUDE[REMOVED],
                summary=f"removed {element.control_type} {element.name!r} "
                        f"@{element.bbox.x},{element.bbox.y}",
                occurred_monotonic_ns=occurred_monotonic_ns))
        for move in self.moved:
            events.append(ChangeEvent(
                sequence=sequence, domain=DOMAIN_ELEMENT, magnitude=MAGNITUDE[MOVED],
                summary=move.describe(), occurred_monotonic_ns=occurred_monotonic_ns))
        for change in self.changed:
            events.append(ChangeEvent(
                sequence=sequence, domain=DOMAIN_ELEMENT, magnitude=MAGNITUDE[CHANGED],
                summary=change.describe(), occurred_monotonic_ns=occurred_monotonic_ns))
        return events[:max_events]


def diff_elements(before: list[Element], after: list[Element], *,
                  move_tolerance_px: int = 2,
                  max_per_kind: int = 64) -> ElementDelta:
    """Compare two element lists.

    ``move_tolerance_px`` is how far a control may drift before it counts as
    moved; sub-pixel jitter should not fill the summary with noise.
    ``max_per_kind`` bounds each kind; anything beyond is counted in
    ``dropped`` and sets ``truncated``.
    """
    if (not isinstance(move_tolerance_px, int) or isinstance(move_tolerance_px, bool)
            or move_tolerance_px < 0):
        raise ValueError("move_tolerance_px must be a non-negative integer")
    if (not isinstance(max_per_kind, int) or isinstance(max_per_kind, bool)
            or max_per_kind < 1):
        raise ValueError("max_per_kind must be a positive integer")

    before_groups = _index_snapshot(before)
    after_groups = _index_snapshot(after)

    before_map = {_key_for(identity, index): element
                  for identity, members in before_groups.items()
                  for index, element in enumerate(members)}
    after_map = {_key_for(identity, index): element
                 for identity, members in after_groups.items()
                 for index, element in enumerate(members)}

    added: list[Element] = []
    removed: list[Element] = []
    moved: list[ElementMove] = []
    changed: list[ElementChange] = []

    for key, element in after_map.items():
        previous = before_map.get(key)
        if previous is None:
            added.append(element)
            continue
        dx = element.bbox.x - previous.bbox.x
        dy = element.bbox.y - previous.bbox.y
        if abs(dx) > move_tolerance_px or abs(dy) > move_tolerance_px:
            moved.append(ElementMove(
                identity=key[:3],
                name=element.name or "",
                before_bbox=(previous.bbox.x, previous.bbox.y,
                             previous.bbox.w, previous.bbox.h),
                after_bbox=(element.bbox.x, element.bbox.y,
                            element.bbox.w, element.bbox.h)))
        before_state = _state_of(previous)
        after_state = _state_of(element)
        if before_state != after_state:
            for index, (old, new) in enumerate(zip(before_state, after_state, strict=True)):
                if old == new:
                    continue
                changed.append(ElementChange(
                    identity=key[:3],
                    name=element.name or "",
                    field=_FIELD_NAMES[index],
                    before=old,
                    after=new))

    for key, element in before_map.items():
        if key not in after_map:
            removed.append(element)

    dropped = 0

    def bound(items: list) -> list:
        nonlocal dropped
        if len(items) > max_per_kind:
            dropped += len(items) - max_per_kind
            return items[:max_per_kind]
        return items

    return ElementDelta(
        added=tuple(bound(added)),
        removed=tuple(bound(removed)),
        moved=tuple(bound(moved)),
        changed=tuple(bound(changed)),
        dropped=dropped,
        truncated=dropped > 0,
    )

