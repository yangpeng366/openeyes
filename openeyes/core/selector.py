"""Detect elements via backend, then filter by selector."""
from __future__ import annotations

import re
import sys
from collections.abc import Callable
from typing import Any

from openeyes.core.platform import require_windows
from openeyes.core.schema import BBox, Center, Element


def detect_elements(hwnd: int, *, restore: bool = False,
                    max_depth: int | None = None) -> list[Element]:
    """Enumerate interactive elements in a window via the platform backend.

    On UWP / Windows Store apps, the accessibility tree is empty when the
    window is minimized. Pass ``restore=True`` to call ShowWindow(SW_RESTORE)
    first.
    """
    if sys.platform.startswith("win"):
        require_windows("UIA element detection")
        from openeyes.backends import uia as backend
        if max_depth is None:
            max_depth = backend.DEFAULT_MAX_DEPTH
        return backend.detect_elements(
            hwnd, restore=restore, max_depth=max_depth)
    if sys.platform.startswith("linux"):
        from openeyes.backends import atspi as backend
        return backend.detect_elements(
            hwnd, restore=restore, max_depth=max_depth or 12)
    require_windows("UIA element detection")
    raise AssertionError("unreachable")


def find_elements(elements: list[Element], *,
                  name_contains: str | None = None,
                  control_type: str | None = None,
                  regex: str | None = None,
                  automation_id: str | None = None) -> list[Element]:
    """Filter an element list by name (substring) / control_type (exact) / regex.

    ``automation_id`` matches the stable control identifier from the
    accessibility tree — prefer it over the visible name when the label
    changes at runtime (countdowns, spinners, "0:18 left - click to reset").
    """
    out: list[Element] = []
    for e in elements:
        if control_type and e.control_type != control_type:
            continue
        if automation_id and e.automation_id != automation_id:
            continue
        if name_contains and name_contains.lower() not in (e.name or "").lower():
            continue
        if regex and not re.search(regex, e.name or "", re.IGNORECASE):
            continue
        out.append(e)
    return out


def same_target(expected: Element, live: Element) -> tuple[bool, str]:
    """Compare stable identity and geometry while allowing the control to move."""
    if expected.backend.casefold() != live.backend.casefold():
        return False, "backend changed"
    if expected.automation_id:
        if expected.automation_id != live.automation_id:
            return False, "automation_id changed"
    elif expected.name != live.name:
        return False, "name changed"
    if expected.control_type.casefold() != live.control_type.casefold():
        return False, "control_type changed"
    if expected.class_name and expected.class_name != live.class_name:
        return False, "class_name changed"
    for label, old, new in (
        ("width", expected.bbox.w, live.bbox.w),
        ("height", expected.bbox.h, live.bbox.h),
    ):
        tolerance = max(2, round(abs(old) * 0.05))
        if abs(old - new) > tolerance:
            return False, f"{label} changed"
    return True, ""


def _element_from_wrapper(hwnd: int, wrapper: Any) -> Element:
    """Read a live UIA wrapper into the same window-relative schema as a scan."""
    info = wrapper.element_info
    rect = info.rectangle
    left, top, width, height = (
        int(value() if callable(value) else value)
        for value in (rect.left, rect.top, rect.width, rect.height)
    )
    origin = _window_origin(hwnd)
    return Element(
        backend="uia",
        control_type=str(info.control_type or ""),
        name=str(info.name or "").strip(),
        bbox=BBox(left - origin[0], top - origin[1], width, height),
        center=Center(
            left - origin[0] + width // 2,
            top - origin[1] + height // 2),
        automation_id=str(info.automation_id or ""),
        class_name=str(info.class_name or ""),
    )


def selector_guard(hwnd: int, expected: Element, *, live: Any | None = None,
                   max_depth: int | None = None) -> dict[str, Any]:
    """Re-observe a selector and reject ambiguity, disappearance or rebinding."""
    if expected.backend == "atspi":
        from openeyes.backends import atspi
        return atspi.selector_guard(hwnd, expected, live=live)

    from openeyes.agent.errors import OBSERVATION_UNAVAILABLE, TARGET_CHANGED

    try:
        elements = detect_elements(hwnd, restore=False, max_depth=max_depth)
    except Exception as exc:
        return {
            "ok": False, "error_code": OBSERVATION_UNAVAILABLE,
            "error": f"could not re-read hwnd={hwnd}: {exc}",
        }
    if not elements:
        return {
            "ok": False, "error_code": OBSERVATION_UNAVAILABLE,
            "error": f"the live UIA tree is empty for hwnd={hwnd}",
        }

    if expected.automation_id:
        candidates = [e for e in elements
                      if e.automation_id == expected.automation_id]
    elif expected.name:
        candidates = [e for e in elements if e.name == expected.name]
    elif expected.class_name and expected.control_type:
        candidates = [
            e for e in elements
            if e.class_name == expected.class_name
            and e.control_type.casefold() == expected.control_type.casefold()
        ]
    else:
        candidates = []
    if len(candidates) != 1:
        return {
            "ok": False, "error_code": TARGET_CHANGED,
            "error": (
                "the live selector is missing or ambiguous "
                f"(matches={len(candidates)})"
            ),
        }

    target = candidates[0]
    matches, reason = same_target(expected, target)
    if not matches:
        return {
            "ok": False, "error_code": TARGET_CHANGED,
            "error": f"the live selector no longer identifies the target: {reason}",
        }
    if live is not None:
        try:
            live_element = _element_from_wrapper(hwnd, live)
        except Exception as exc:
            return {
                "ok": False, "error_code": OBSERVATION_UNAVAILABLE,
                "error": f"could not inspect the live UIA wrapper: {exc}",
            }
        matches, reason = same_target(target, live_element)
        if not matches:
            return {
                "ok": False, "error_code": TARGET_CHANGED,
                "error": f"the resolved wrapper does not match the live target: {reason}",
            }
    return {"ok": True, "target": target, "elements": elements}


def _make_verify(hwnd: int, expected: Element) -> Callable[[Any], dict[str, Any]]:
    """Create a verify callback for click_element that revalidates the target."""
    def verify(wrapper: Any) -> dict[str, Any]:
        return selector_guard(hwnd, expected, live=wrapper)
    return verify


def _unique_initial_match(elements: list[Element], **selector: Any) -> Element:
    from openeyes.agent.errors import TARGET_CHANGED

    matches = find_elements(elements, **selector)
    if len(matches) != 1:
        raise LookupError(
            f"{TARGET_CHANGED}: selector must match exactly one element "
            f"(matches={len(matches)})"
        )
    return matches[0]


def _window_origin(hwnd: int) -> tuple[int, int]:
    """The window's top-left corner in absolute screen pixels.

    The UIA backend measures *inside* the window; ``click_xy`` speaks
    absolute screen pixels. Reading the rectangle is the only way back
    across that gap, and it is read here - at the click - rather than
    cached from a capture that may be stale by now.  An unreadable
    rectangle raises ``WindowOriginUnavailable``: guessing (0, 0) would
    click one whole window away.
    """
    from openeyes.backends.uia import WindowOriginUnavailable, window_origin

    origin = window_origin(hwnd)
    if origin is None:
        raise WindowOriginUnavailable(
            f"GetWindowRect failed for hwnd={hwnd}; the window-relative "
            "element centre cannot be turned into a screen point"
        )
    return origin


def click_by_selector(hwnd: int, *, name_contains: str | None = None,
                      control_type: str | None = None,
                      regex: str | None = None,
                      automation_id: str | None = None,
                      button: str = "left", double: bool = False,
                      dry_run: bool = True) -> Element:
    """One-shot: detect, require a unique match, then revalidate before acting.

    The matched element's ``center`` is window-relative (UIA), but
    ``click_xy`` takes absolute screen pixels: the window origin is added
    back through :func:`openeyes.core.coords.to_screen_point` before the
    pointer moves. A conversion that cannot be done - no window rectangle,
    or a backend with no known coordinate space - raises instead of
    clicking one window origin away from the control.
    """
    elements = detect_elements(hwnd, restore=True)
    try:
        target = _unique_initial_match(
            elements, name_contains=name_contains, control_type=control_type,
            regex=regex, automation_id=automation_id)
    except LookupError as exc:
        raise LookupError(
            f"{exc}; name_contains={name_contains!r} "
            f"control_type={control_type!r} regex={regex!r} "
            f"automation_id={automation_id!r} in hwnd={hwnd}"
        ) from exc
    if not dry_run:
        def verify(wrapper: Any) -> dict[str, Any]:
            return selector_guard(hwnd, target, live=wrapper)

        report = click_element(
            hwnd,
            automation_id=target.automation_id or None,
            name_contains=(
                None if target.automation_id or regex else name_contains),
            name_regex=None if target.automation_id else regex,
            control_type=target.control_type or None,
            method="invoke" if target.backend == "atspi" else "pixel",
            dry_run=False,
            button=button,
            double=double,
            expected=target,
            verify=verify,
        )
        if not report.get("ok"):
            raise LookupError(
                report.get("error")
                or "the live element could not be clicked")
    return target


def _verify_wrapper(hwnd: int, expected: Element, live: Any) -> dict[str, Any]:
    return selector_guard(hwnd, expected, live=live)


def click_element(hwnd: int, *, name_contains: str | None = None,
                  name_regex: str | None = None,
                  control_type: str | None = None,
                  automation_id: str | None = None,
                  method: str = "auto", dry_run: bool = True,
                  budget: Any | None = None,
                  lease: Any | None = None, button: str = "left",
                  double: bool = False, expected: Element | None = None,
                  verify: Callable[[Any], dict[str, Any]] | None = None,
                  focus_titlebar: bool = False,
                  lease_held: bool = False) -> dict:
    """Click an element through the platform backend.

    Unlike :func:`click_by_selector` this asks the accessibility tree to
    perform the click (Invoke pattern) whenever the control supports it,
    which needs no pixel maths, no window focus and never moves the user's
    mouse. See ``openeyes.backends.uia.click_element`` for the report
    fields and for the delivery ladder.

    ``budget`` is an ``openeyes.agent.profile.FocusBudget``. When one is
    given, the rungs that reach for the user's pointer are paid for from
    it; without one, nothing is gated.
    """
    if sys.platform.startswith("linux"):
        from openeyes.backends import atspi as backend
        return backend.click_element(
            hwnd, automation_id=automation_id, name_regex=name_regex,
            name_contains=name_contains, control_type=control_type,
            method=method, dry_run=dry_run, button=button, double=double,
            expected=expected, verify=verify,
        )
    from openeyes.backends import uia as backend
    if expected is not None and verify is None:
        verify = _make_verify(hwnd, expected)
    return backend.click_element(
        hwnd, automation_id=automation_id, name_regex=name_regex,
        name_contains=name_contains, control_type=control_type,
        method=method, dry_run=dry_run, budget=budget, lease=lease,
        button=button, double=double, verify=verify,
        focus_titlebar=focus_titlebar, lease_held=lease_held,
    )
