"""Tests for the delivery ladder.

The ladder is a promise with two halves: the cheapest path that works
wins, and the user's pointer is only reached for when nothing else
does - and only when the budget says yes.

These tests drive the ladder directly with a stand-in wrapper, so they
say what the rules are without needing a real window.
"""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

if sys.platform != "win32":
    pytest.skip("UIA backend is Windows-only", allow_module_level=True)

from openeyes.agent.profile import FocusBudget  # noqa: E402
from openeyes.backends import uia  # noqa: E402


class _Wrapper:
    """A stand-in for a UIA wrapper."""

    def __init__(self, *, invoke_ok=True, handle=0, control_type="Button"):
        self._invoke_ok = invoke_ok
        self.element_info = SimpleNamespace(
            handle=handle,
            name="Save",
            automation_id="SaveButton",
            control_type=control_type,
            rectangle=SimpleNamespace(left=0, top=0, right=10, bottom=10),
        )

    def invoke(self):
        if not self._invoke_ok:
            raise RuntimeError("no invoke pattern")


def _report():
    return {"ok": False, "method": None, "error": None, "error_code": None,
            "landed": None}


def _deliver(wrapper, **kwargs):
    options = {"method": "auto", "budget": None, "lease": None, "cx": 5, "cy": 5,
               "control_type": "Button", "press_ms": 0, "settle_ms": 0}
    options.update(kwargs)
    report = _report()
    uia._deliver(wrapper, 42, report=report, **options)
    return report


def _no_pointer(monkeypatch):
    """Make any attempt on the pointer a loud failure."""
    def fail(*args, **kwargs):
        raise AssertionError("the pointer must not be touched")

    monkeypatch.setattr("openeyes.backends.uia.click_xy", fail)
    return fail


# ------------------------------------------------------------------ the rungs
def test_an_invoke_never_reaches_for_the_pointer(monkeypatch):
    _no_pointer(monkeypatch)
    report = _deliver(_Wrapper(invoke_ok=True))
    assert report["ok"] is True
    assert report["method"] == "invoke"
    assert report["error_code"] is None


def test_a_failed_invoke_falls_to_the_window_message(monkeypatch):
    _no_pointer(monkeypatch)
    posted = []
    monkeypatch.setattr("win32gui.PostMessage",
                        lambda hwnd, msg, wparam, lparam: posted.append(hwnd))
    report = _deliver(_Wrapper(invoke_ok=False, handle=0x1234))
    assert report["ok"] is True
    assert report["method"] == "message"
    assert posted == [0x1234]


def test_the_message_rung_is_skipped_when_the_control_owns_no_window(monkeypatch):
    _no_pointer(monkeypatch)
    report = _deliver(_Wrapper(invoke_ok=False, handle=0))
    assert report["ok"] is False
    assert report["method"] is None


def test_the_pixel_rung_needs_a_budget(monkeypatch):
    """No budget, no pointer: the action fails instead of taking the mouse."""
    _no_pointer(monkeypatch)
    report = _deliver(_Wrapper(invoke_ok=False, handle=0),
                      budget=FocusBudget(0))
    assert report["ok"] is False
    assert report["error_code"] == "BACKGROUND_UNAVAILABLE"


def test_a_budget_lets_the_pixel_rung_run(monkeypatch):
    clicked = []
    monkeypatch.setattr("openeyes.backends.uia.click_xy",
                        lambda x, y, **kwargs: clicked.append((x, y)))
    monkeypatch.setattr("openeyes.actuators.win32.cursor_pos", lambda: (5, 5))
    budget = FocusBudget(1)
    report = _deliver(_Wrapper(invoke_ok=False, handle=0), budget=budget)
    assert report["ok"] is True
    assert report["method"] == "pixel"
    assert report["landed"] is True
    assert clicked == [(5, 5)]
    assert budget.used == 1


def test_an_exhausted_budget_says_so(monkeypatch):
    _no_pointer(monkeypatch)
    budget = FocusBudget(1)
    budget.spend()
    report = _deliver(_Wrapper(invoke_ok=False, handle=0), budget=budget)
    assert report["ok"] is False
    assert report["error_code"] == "BUDGET_EXCEEDED"


def test_an_explicit_pixel_request_ignores_the_budget(monkeypatch):
    """Asking for it is the authorisation; it is still counted."""
    clicked = []
    monkeypatch.setattr("openeyes.backends.uia.click_xy",
                        lambda x, y, **kwargs: clicked.append((x, y)))
    monkeypatch.setattr("openeyes.actuators.win32.cursor_pos", lambda: (5, 5))
    report = _deliver(_Wrapper(invoke_ok=False, handle=0), method="pixel",
                      budget=FocusBudget(0))
    assert report["ok"] is True
    assert report["method"] == "pixel"
    assert clicked == [(5, 5)]


def test_a_refused_delivery_says_no_semantic_path(monkeypatch):
    _no_pointer(monkeypatch)
    report = _deliver(_Wrapper(invoke_ok=False, handle=0), method="invoke")
    assert report["ok"] is False
    assert report["error_code"] == "NO_SEMANTIC_PATH"
    assert "invoke failed" in report["error"]


def test_the_foreground_rung_takes_the_window_to_the_front(monkeypatch):
    clicked = []
    monkeypatch.setattr("openeyes.backends.uia.click_xy",
                        lambda x, y, **kwargs: clicked.append((x, y)))
    monkeypatch.setattr("openeyes.actuators.win32.cursor_pos", lambda: (5, 5))
    focused = []
    monkeypatch.setattr("openeyes.actuators.win32.focus_window",
                        lambda hwnd: focused.append(hwnd) or True)
    report = _deliver(_Wrapper(invoke_ok=False, handle=0),
                      method="foreground")
    assert report["ok"] is True
    assert report["method"] == "foreground"
    assert focused == [42]
    assert clicked == [(5, 5)]

# ------------------------------------------------------------------- the lease
def test_the_physical_rung_waits_for_the_lease(monkeypatch):
    """Two agents, one pointer: the second one waits its turn."""
    class _Busy:
        def acquire(self):
            return False

        def release(self):
            raise AssertionError("nothing was acquired, nothing to release")

    _no_pointer(monkeypatch)
    report = _deliver(_Wrapper(invoke_ok=False, handle=0), lease=_Busy())
    assert report["ok"] is False
    assert report["error_code"] == "LEASE_TIMEOUT"


def test_the_lease_is_released_after_the_click(monkeypatch):
    released = []

    class _Lease:
        def acquire(self):
            return True

        def release(self):
            released.append(True)

    monkeypatch.setattr("openeyes.backends.uia.click_xy",
                        lambda x, y, **kwargs: None)
    monkeypatch.setattr("openeyes.actuators.win32.cursor_pos", lambda: (5, 5))
    report = _deliver(_Wrapper(invoke_ok=False, handle=0), method="pixel",
                      lease=_Lease())
    assert report["ok"] is True
    assert released == [True]


def test_auto_right_click_skips_semantic_rungs_and_forwards_the_gesture(monkeypatch):
    """A right click cannot be silently delivered as an Invoke left click."""
    clicked = []
    monkeypatch.setattr(
        "openeyes.backends.uia.click_xy",
        lambda x, y, **kwargs: clicked.append((x, y, kwargs)) or True,
    )
    monkeypatch.setattr("openeyes.actuators.win32.cursor_pos", lambda: (5, 5))

    report = _deliver(_Wrapper(invoke_ok=True), button="right",
                      double=True, budget=FocusBudget(1))

    assert report["ok"] is True
    assert report["method"] == "pixel"
    assert clicked[0][2]["button"] == "right"
    assert clicked[0][2]["double"] is True


def test_a_semantic_rung_refuses_a_physical_gesture(monkeypatch):
    _no_pointer(monkeypatch)
    report = _deliver(_Wrapper(), method="invoke", button="right")
    assert report["ok"] is False
    assert report["error_code"] == "NO_SEMANTIC_PATH"


def test_a_pixel_miss_is_not_reported_as_success(monkeypatch):
    monkeypatch.setattr("openeyes.backends.uia.click_xy",
                        lambda x, y, **kwargs: True)
    monkeypatch.setattr("openeyes.actuators.win32.cursor_pos",
                        lambda: (99, 99))

    report = _deliver(_Wrapper(invoke_ok=False), method="pixel")

    assert report["ok"] is False
    assert report["landed"] is False
    assert report["error_code"] == "INPUT_UNCONFIRMED"
    assert "may already have been sent" in report["error"]


def test_a_refused_pointer_move_is_definitely_unavailable(monkeypatch):
    monkeypatch.setattr("openeyes.backends.uia.click_xy",
                        lambda x, y, **kwargs: False)
    monkeypatch.setattr("openeyes.actuators.win32.cursor_pos",
                        lambda: (5, 5))

    report = _deliver(_Wrapper(invoke_ok=False), method="pixel")

    assert report["ok"] is False
    assert report["landed"] is False
    assert report["error_code"] == "INPUT_UNAVAILABLE"
    assert "no button event was sent" in report["error"]


def test_a_pixel_exception_is_not_misreported_as_no_semantic_path(
        monkeypatch):
    monkeypatch.setattr(
        "openeyes.backends.uia.click_xy",
        lambda x, y, **kwargs: (_ for _ in ()).throw(
            OSError("mouse_event failed")),
    )

    report = _deliver(_Wrapper(invoke_ok=False), method="pixel")

    assert report["ok"] is False
    assert report["error_code"] == "INPUT_UNCONFIRMED"
    assert "pixel click raised" in report["error"]


def test_a_failed_foreground_takeover_does_not_click(monkeypatch):
    monkeypatch.setattr("openeyes.actuators.win32.focus_window",
                        lambda hwnd: False)
    _no_pointer(monkeypatch)

    report = _deliver(_Wrapper(invoke_ok=False), method="foreground")

    assert report["ok"] is False
    assert report["error_code"] == "BACKGROUND_UNAVAILABLE"
    assert "click not sent" in report["error"]


def test_a_foreground_focus_exception_does_not_click(monkeypatch):
    monkeypatch.setattr(
        "openeyes.actuators.win32.focus_window",
        lambda hwnd: (_ for _ in ()).throw(OSError("focus failed")),
    )
    _no_pointer(monkeypatch)

    report = _deliver(_Wrapper(invoke_ok=False), method="foreground")

    assert report["ok"] is False
    assert report["error_code"] == "BACKGROUND_UNAVAILABLE"
    assert "click not sent" in report["error"]


def test_the_foreground_lease_is_released_when_focus_fails(monkeypatch):
    class _Lease:
        released = False

        def acquire(self):
            return True

        def release(self):
            self.released = True

    lease = _Lease()
    monkeypatch.setattr("openeyes.actuators.win32.focus_window",
                        lambda _hwnd: False)
    _no_pointer(monkeypatch)

    report = _deliver(_Wrapper(invoke_ok=False), method="foreground",
                      lease=lease)

    assert report["ok"] is False
    assert report["error_code"] == "BACKGROUND_UNAVAILABLE"
    assert lease.released is True


def test_a_foreground_click_exception_is_unconfirmed(monkeypatch):
    monkeypatch.setattr("openeyes.actuators.win32.focus_window",
                        lambda hwnd: True)
    monkeypatch.setattr(
        "openeyes.backends.uia.click_xy",
        lambda x, y, **kwargs: (_ for _ in ()).throw(
            OSError("mouse_event failed")),
    )

    report = _deliver(_Wrapper(invoke_ok=False), method="foreground")

    assert report["ok"] is False
    assert report["error_code"] == "INPUT_UNCONFIRMED"
    assert "foreground click raised" in report["error"]


def test_win32_click_does_not_press_when_the_pointer_cannot_move(monkeypatch):
    from openeyes.actuators import win32

    monkeypatch.setattr(win32, "move_to", lambda *a, **k: False)
    monkeypatch.setattr(
        win32.win32api, "mouse_event",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("a stale button event must not be sent")),
    )

    assert win32.click_xy(5, 5, settle_ms=0) is False


def test_foreground_reads_baseline_before_live_resolution_and_click(monkeypatch):
    """The focus cost is measured before the live target is resolved."""
    events = []
    state = {"foreground": 1}

    def foreground_window():
        events.append("foreground")
        return state["foreground"]

    monkeypatch.setattr(
        "openeyes.core.windows.foreground_window", foreground_window)

    def resolve_wrapper(*args, **kwargs):
        events.append("resolve")
        return _Wrapper(invoke_ok=False)

    monkeypatch.setattr(uia, "_resolve_wrapper", resolve_wrapper)
    monkeypatch.setattr(uia, "window_origin", lambda hwnd: (0, 0))

    def focus_window(hwnd):
        events.append("focus")
        state["foreground"] = hwnd
        return True

    monkeypatch.setattr(
        "openeyes.actuators.win32.focus_window", focus_window)

    def click_xy(x, y, **kwargs):
        events.append("click")
        return True

    monkeypatch.setattr(uia, "click_xy", click_xy)
    monkeypatch.setattr(
        "openeyes.actuators.win32.cursor_pos", lambda: (5, 5))

    report = uia.click_element(
        42, automation_id="SaveButton", method="foreground", dry_run=False)

    assert report["ok"] is True
    assert events[:5] == [
        "foreground", "resolve", "focus", "resolve", "click",
    ]


def test_pixel_rechecks_target_after_pointer_moves_before_press(monkeypatch):
    from openeyes.agent.errors import TARGET_CHANGED

    wrapper = _Wrapper(invoke_ok=False)
    calls = {"resolve": 0, "press": 0}

    def resolve():
        calls["resolve"] += 1
        if calls["resolve"] < 2:
            return wrapper
        wrapper.element_info.rectangle = SimpleNamespace(
            left=2, top=0, right=12, bottom=10)
        return wrapper

    def verify(_wrapper):
        return {"ok": True}

    def click(_x, _y, *, before_press, **_kwargs):
        if before_press():
            calls["press"] += 1
            return True
        return False

    monkeypatch.setattr(uia, "window_origin", lambda _hwnd: (0, 0))
    monkeypatch.setattr(uia, "_point_owned_by_window", lambda *_a: True)
    monkeypatch.setattr(
        "openeyes.core.windows.foreground_window", lambda: 42)
    monkeypatch.setattr(uia, "click_xy", click)
    monkeypatch.setattr("openeyes.actuators.win32.cursor_pos", lambda: (5, 5))

    report = uia._deliver(
        wrapper, 42, method="pixel", budget=None, lease=None,
        cx=5, cy=5, control_type="Button", press_ms=0, settle_ms=0,
        report={"ok": False, "error": None, "error_code": None},
        resolve_wrapper=resolve, verify=verify,
    )

    assert report["ok"] is False
    assert report["error_code"] == TARGET_CHANGED
    assert calls["press"] == 0
    assert calls["resolve"] == 2


def test_foreground_click_refuses_if_focus_is_lost_before_press(monkeypatch):
    from openeyes.agent.errors import BACKGROUND_UNAVAILABLE

    state = {"foreground": 1, "resolve": 0, "press": 0}
    wrapper = _Wrapper(invoke_ok=False)

    def resolve():
        state["resolve"] += 1
        if state["resolve"] == 2:
            state["foreground"] = 99
        return wrapper

    def click(_x, _y, *, before_press, **_kwargs):
        state["foreground"] = 99
        if before_press():
            state["press"] += 1
            return True
        return False

    monkeypatch.setattr(uia, "window_origin", lambda _hwnd: (0, 0))
    monkeypatch.setattr(uia, "_point_owned_by_window", lambda *_a: True)
    monkeypatch.setattr(
        "openeyes.core.windows.foreground_window",
        lambda: state["foreground"])
    monkeypatch.setattr(
        "openeyes.actuators.win32.focus_window",
        lambda hwnd: state.update(foreground=hwnd) or True)
    monkeypatch.setattr(uia, "click_xy", click)

    report = uia._deliver(
        wrapper, 42, method="foreground", budget=None, lease=None,
        cx=5, cy=5, control_type="Button", press_ms=0, settle_ms=0,
        report={"ok": False, "error": None, "error_code": None},
        resolve_wrapper=resolve,
    )

    assert report["ok"] is False
    assert report["error_code"] == BACKGROUND_UNAVAILABLE
    assert state["press"] == 0


def test_click_report_keeps_absolute_center_and_adds_local_center(monkeypatch):
    """MCP compatibility keeps center in screen pixels."""

    wrapper = _Wrapper(invoke_ok=False)
    wrapper.element_info.rectangle = SimpleNamespace(
        left=300, top=200, right=310, bottom=210)
    monkeypatch.setattr(uia, "_resolve_wrapper", lambda *a, **k: wrapper)
    monkeypatch.setattr(uia, "window_origin", lambda hwnd: (300, 200))

    report = uia.click_element(42, automation_id="SaveButton", dry_run=True)

    assert report["center"] == (305, 205)
    assert report["screen_point"] == (305, 205)
    assert report["local_center"] == (5, 5)
