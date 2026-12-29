"""``click_by_selector`` must cross the same coordinate gap as the CLI.

``Element.center`` from the UIA backend is measured *inside* the window,
while ``openeyes.core.actuator.click_xy`` speaks absolute screen pixels.
The CLI learned this first (``tests/test_coords.py``); ``click_by_selector``
is the library-level twin and used to hand the window-relative centre to
``click_xy`` unchanged, so a window at (300, 200) made every "successful"
click land (300, 200) away from the control.

The last test pins the WebDriver BiDi backend: it measures DOM boxes in the
page viewport, exactly like CDP, so it is registered as a viewport backend
rather than left to raise ``UnknownCoordinateSpace``.
"""
from __future__ import annotations

import sys
import types

import pytest

from openeyes.core.coords import (
    VIEWPORT,
    MissingViewportOrigin,
    element_space,
    to_screen_point,
)
from openeyes.core.schema import BBox, Center, Element
from openeyes.core.selector import click_by_selector, selector_guard


def _fake_win32gui(origin: tuple[int, int]) -> types.SimpleNamespace:
    """A stand-in for win32gui whose window sits at *origin*."""
    left, top = origin

    def get_window_rect(hwnd):
        return left, top, left + 800, top + 600

    return types.SimpleNamespace(GetWindowRect=get_window_rect)


def _element(backend: str = "uia", x: int = 10, y: int = 20,
             name: str = "Save") -> Element:
    return Element(backend=backend, control_type="Button", name=name,
                   bbox=BBox(x - 5, y - 5, 10, 10), center=Center(x, y),
                   automation_id="SaveButton")


def _patch_detect(monkeypatch, elements: list[Element]) -> None:
    """Return *elements* from the selector's own ``detect_elements``."""
    monkeypatch.setattr("openeyes.core.selector.detect_elements",
                        lambda *a, **k: list(elements))


def test_a_selector_click_re_resolves_the_target_before_pressing(monkeypatch):
    """The initial tree finds the label; the click path reads it again."""
    initial = _element("uia", 10, 20)
    _patch_detect(monkeypatch, [initial])
    seen = {}

    def fake_click_element(hwnd, **kwargs):
        seen.update(hwnd=hwnd, **kwargs)
        return {
            "ok": True, "method": "pixel", "center": (25, 35),
            "screen_point": (325, 235), "physical_input": True,
        }

    monkeypatch.setattr("openeyes.core.selector.click_element",
                        fake_click_element)

    target = click_by_selector(7, name_contains="Save", dry_run=False)

    assert target is initial
    assert seen["hwnd"] == 7
    assert seen["method"] == "pixel"
    assert seen["automation_id"] == "SaveButton"
    assert seen["name_contains"] is None
    assert seen["button"] == "left"
    assert seen["double"] is False


def test_a_dry_run_does_not_click_and_returns_the_same_element(monkeypatch):
    """Dry-run stays a pure read: no window rectangle, no pointer."""
    element = _element("uia", 10, 20)
    _patch_detect(monkeypatch, [element])

    def fail(*a, **k):
        raise AssertionError("a dry run must not click")

    monkeypatch.setattr("openeyes.core.actuator.click_xy", fail)
    monkeypatch.setattr("openeyes.core.selector._window_origin", fail,
                        raising=False)

    assert click_by_selector(7, name_contains="Save", dry_run=True) is element


def test_a_selector_click_fails_closed_when_the_live_target_is_gone(monkeypatch):
    initial = _element("uia", 10, 20)
    _patch_detect(monkeypatch, [initial])
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: {
            "ok": False,
            "error": "resolve failed: the control disappeared",
        },
    )

    def fail(*a, **k):
        raise AssertionError("stale coordinates must not be clicked")

    monkeypatch.setattr("openeyes.backends.uia.click_xy", fail)

    with pytest.raises(LookupError, match="disappeared"):
        click_by_selector(7, name_contains="Save", dry_run=False)


def test_a_selector_click_rejects_an_ambiguous_initial_match(monkeypatch):
    first = _element("uia", 10, 20)
    second = _element("uia", 30, 40)
    _patch_detect(monkeypatch, [first, second])

    with pytest.raises(LookupError, match="matches=2"):
        click_by_selector(7, name_contains="Save", dry_run=False)


@pytest.mark.parametrize("fresh", [[], None])
def test_selector_guard_fails_closed_when_live_observation_is_unavailable(
        monkeypatch, fresh):
    expected = _element("uia", 10, 20)

    def observe(*_args, **_kwargs):
        if fresh is None:
            raise OSError("UIA disconnected")
        return fresh

    monkeypatch.setattr("openeyes.core.selector.detect_elements", observe)
    result = selector_guard(7, expected)
    assert result["ok"] is False
    assert result["error_code"] == "OBSERVATION_UNAVAILABLE"


def test_selector_guard_accepts_a_unique_target_that_moved(monkeypatch):
    expected = _element("uia", 10, 20)
    moved = _element("uia", 80, 120)
    monkeypatch.setattr("openeyes.core.selector.detect_elements",
                        lambda *_a, **_k: [moved])

    result = selector_guard(7, expected)

    assert result["ok"] is True
    assert result["target"].center == moved.center


def test_selector_guard_rejects_changed_identity_or_geometry(monkeypatch):
    expected = _element("uia", 10, 20)
    changed = Element(
        backend="uia", control_type="Text", name="Save",
        bbox=BBox(0, 0, 40, 20), center=Center(20, 10),
        automation_id="SaveButton",
    )
    monkeypatch.setattr("openeyes.core.selector.detect_elements",
                        lambda *_a, **_k: [changed])

    result = selector_guard(7, expected)

    assert result["ok"] is False
    assert result["error_code"] == "TARGET_CHANGED"
    assert "control_type changed" in result["error"]


def test_selector_guard_rejects_a_duplicate_live_automation_id(monkeypatch):
    expected = _element("uia", 10, 20)
    monkeypatch.setattr("openeyes.core.selector.detect_elements",
                        lambda *_a, **_k: [expected, expected])

    result = selector_guard(7, expected)

    assert result["ok"] is False
    assert result["error_code"] == "TARGET_CHANGED"
    assert "ambiguous" in result["error"]


def test_bidi_is_a_viewport_backend():
    """BiDi reports DOM boxes in the viewport space, like CDP."""
    assert element_space(_element("bidi", 10, 20)) == VIEWPORT


def test_a_bidi_element_without_a_viewport_origin_raises():
    """No viewport origin: fail loudly, never click the raw DOM centre."""
    with pytest.raises(MissingViewportOrigin):
        to_screen_point(_element("bidi", 10, 20), window_origin=(300, 200))


def test_a_bidi_element_uses_the_viewport_origin():
    """The same pixel as CDP: (10, 20) + viewport (300, 200) = (310, 220)."""
    assert to_screen_point(_element("bidi", 10, 20),
                           viewport_origin=(300, 200)) == (310, 220)


class _Rect:
    """A pywinauto-shaped rectangle, in absolute screen pixels."""

    def __init__(self, left: int, top: int, width: int, height: int):
        self.left = left
        self.top = top
        self.width = width
        self.height = height

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

class _Node:
    """A pywinauto-shaped accessibility node."""

    def __init__(self, name: str, control_type: str, rect: _Rect,
                 children: list[_Node] | None = None):
        self.name = name
        self.control_type = control_type
        self.rectangle = rect
        self.automation_id = ""
        self.class_name = ""
        self.children = children or []


def _patch_backend(monkeypatch, origin: tuple[int, int], root: _Node) -> None:
    """Run the real uia backend against a fake tree at *origin*."""
    from openeyes.backends import uia as uia_backend

    class _FakeDesktop:
        def __init__(self, backend: str | None = None) -> None:
            self.backend = backend

        def window(self, handle: int) -> _FakeWindow:
            return _FakeWindow(root)

    monkeypatch.setitem(sys.modules, "win32gui", _fake_win32gui(origin))
    monkeypatch.setattr(uia_backend, "Desktop", _FakeDesktop)
    monkeypatch.setattr(uia_backend, "user32", types.SimpleNamespace(
        ShowWindow=lambda *a, **k: 0))

class _FakeWrapper:
    def __init__(self, node) -> None:
        self.element_info = node

    def invoke(self) -> None:
        raise RuntimeError("the fixture exercises the pixel rung")


class _FakeChild:
    def __init__(self, node) -> None:
        self._node = node

    def wrapper_object(self) -> _FakeWrapper:
        return _FakeWrapper(self._node)


class _FakeWindow:
    def __init__(self, node) -> None:
        self.element_info = node
        self._node = node

    def child_window(self, **_kwargs) -> _FakeChild:
        return _FakeChild(self._node)


def test_the_uia_backend_reports_window_relative_boxes(monkeypatch):
    """UIA measures absolute pixels; ``Element.bbox`` must be window-relative.

    A window at (300, 200) whose button sits at absolute (310, 220) is the
    button at (10, 20) inside the window - which is the space
    ``openeyes.core.coords`` and ``schema.Element`` both promise.
    """
    from openeyes.backends import uia as uia_backend

    _patch_backend(monkeypatch, (300, 200),
                   _Node("Save", "Button", _Rect(310, 220, 40, 20)))

    elements = uia_backend.detect_elements(7)

    assert [(e.name, e.bbox.x, e.bbox.y) for e in elements] == [("Save", 10, 20)]
    assert (elements[0].center.x, elements[0].center.y) == (30, 30)


def test_selector_click_through_the_real_backend_adds_the_origin_once(monkeypatch):
    """End to end: the tree says (10, 20), the click lands at (310, 220)."""
    _patch_backend(monkeypatch, (300, 200),
                   _Node("Save", "Button", _Rect(310, 220, 40, 20)))
    clicked: list[tuple[int, int]] = []
    monkeypatch.setattr("openeyes.backends.uia.click_xy",
                        lambda x, y, **k: clicked.append((int(x), int(y))))
    monkeypatch.setattr("openeyes.actuators.win32.cursor_pos",
                        lambda: clicked[-1])

    target = click_by_selector(7, name_contains="Save", dry_run=False)

    assert target.name == "Save"
    assert clicked == [(330, 230)]


def test_the_uia_backend_refuses_to_guess_a_window_origin(monkeypatch):
    """No rectangle: fail loudly, never subtract (0, 0) and call it relative."""
    from openeyes.backends import uia as uia_backend

    _patch_backend(monkeypatch, (300, 200),
                   _Node("Save", "Button", _Rect(310, 220, 40, 20)))

    def broken(hwnd):
        raise OSError("GetWindowRect failed")

    monkeypatch.setitem(sys.modules, "win32gui",
                        types.SimpleNamespace(GetWindowRect=broken))

    with pytest.raises(uia_backend.WindowOriginUnavailable):
        uia_backend.detect_elements(7)
