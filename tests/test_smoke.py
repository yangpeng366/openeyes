"""Smoke tests - verify imports + cross-platform safe ops without clicking."""
from __future__ import annotations

import pytest

import openeyes
from openeyes import (
    BBox,
    Center,
    Element,
    ElementState,
    WindowInfo,
    find_elements,
    find_window,
    list_windows,
)


def test_version():
    assert openeyes.__version__ == "0.2.0"


def test_schema_dataclasses_roundtrip():
    e = Element(
        backend="uia",
        control_type="Button",
        name="OK",
        bbox=BBox(x=10, y=20, w=80, h=30),
        center=Center(x=50, y=35),
    )
    d = e.to_dict()
    assert d["backend"] == "uia"
    assert d["control_type"] == "Button"
    assert d["bbox"]["x"] == 10
    assert d["center"]["x"] == 50


def test_list_windows_returns_at_least_one_or_empty():
    wins = list_windows()
    assert isinstance(wins, list)
    for w in wins:
        assert isinstance(w, WindowInfo)
        assert w.title
        assert w.w > 0
        assert w.h > 0


def test_find_window_no_match_returns_empty():
    wins = find_window(title_contains="__definitely_not_a_window__")
    assert wins == []


def test_find_elements_filters():
    elems = [
        Element(backend="uia", control_type="Button", name="Submit",
                bbox=BBox(0, 0, 10, 10), center=Center(5, 5)),
        Element(backend="uia", control_type="Hyperlink", name="Cancel",
                bbox=BBox(0, 0, 10, 10), center=Center(5, 5)),
        Element(backend="uia", control_type="Button", name="OK",
                bbox=BBox(0, 0, 10, 10), center=Center(5, 5)),
    ]
    buttons = find_elements(elems, control_type="Button")
    assert len(buttons) == 2
    submit = find_elements(elems, name_contains="Sub")
    assert len(submit) == 1 and submit[0].name == "Submit"
    exact = find_elements(elems, control_type="Button", name_contains="OK")
    assert len(exact) == 1 and exact[0].name == "OK"


def test_element_state_defaults():
    s = ElementState()
    assert s.enabled and s.visible and not s.focused and not s.selected


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_platform_backend_resolves_or_raises(monkeypatch, platform):
    """Backend dispatch selects supported platforms and rejects unsupported ones."""
    import sys
    monkeypatch.setattr(sys, "platform", platform)
    from openeyes.core import windows

    if platform == "darwin":
        with pytest.raises(NotImplementedError):
            windows.list_windows()
    elif platform == "linux":
        from openeyes.backends import atspi
        monkeypatch.setattr(atspi, "list_windows", lambda: [])
        assert windows.list_windows() == []
    else:
        wins = windows.list_windows()
        assert isinstance(wins, list)


def test_focus_window_returns_bool():
    """focus_window must return a bool so callers can branch on success."""
    from openeyes.actuators.win32 import focus_window
    wins = list_windows()
    if not wins:
        result = focus_window(0)
        assert isinstance(result, bool)
    else:
        result = focus_window(wins[0].hwnd)
        assert isinstance(result, bool)


def test_keepalive_targets_are_keepalive_only():
    """The renewal target must never be the connect button.

    Guards against the auto-reconnect surprise: clicking Secure my connection
    changes network routing, which is out of scope for a keepalive loop.
    Bootstrap must be opt-in.
    """
    import importlib.util
    from pathlib import Path
    script = (Path(__file__).resolve().parents[1]
              / "examples" / "anyvpn_keepalive.py")
    spec = importlib.util.spec_from_file_location(
        "anyvpn_keepalive_test",
        str(script),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    joined = " ".join(mod.RENEWAL_AUTOMATION_IDS).lower()
    assert "connectbutton" not in joined, (
        "RENEWAL_AUTOMATION_IDS must not auto-connect; reconnecting is opt-in"
    )
    assert "secure my connection" not in joined, (
        "RENEWAL_AUTOMATION_IDS must not auto-connect; use --bootstrap"
    )
    # reconnecting only happens with --bootstrap, and never while a
    # keepalive button is present
    assert mod.should_connect(has_keepalive_button=False, bootstrap=False) is False
    assert mod.should_connect(has_keepalive_button=True, bootstrap=True) is False
    assert mod.should_connect(has_keepalive_button=False, bootstrap=True) is True


def test_status_command_exists():
    """eyes status subcommand should be a callable Click command."""
    from openeyes.cli.main import status
    assert callable(status)
def test_click_focus_guard_aborts_when_focus_fails(monkeypatch):
    """third-hand checkFocus parity: never click after foreground verification fails."""
    import sys
    import types

    from click.testing import CliRunner

    import openeyes.cli.main as cli_main
    from openeyes import BBox, Center, Element
    from openeyes.cli.main import cli

    # The invented hwnd has no real UIA tree, so make the pre-click
    # observation deterministic: one benign element gives the trust gate
    # something to read and lets the flow reach the focus guard.
    elem = Element(
        backend="uia", control_type="Button", name="OK",
        bbox=BBox(0, 0, 10, 10), center=Center(5, 5),
    )
    monkeypatch.setattr(cli_main, "detect_elements", lambda *a, **k: [elem])

    # tap() imports focus_window lazily from this module; force the
    # foreground-verification failure the guard is meant to catch.
    fake_win32 = types.ModuleType("openeyes.actuators.win32")
    fake_win32.focus_window = lambda hwnd: False
    monkeypatch.setitem(sys.modules, "openeyes.actuators.win32", fake_win32)

    # Any click attempt is a failure: the guard must stop before delivery.
    clicks = []
    monkeypatch.setattr(
        cli_main, "click_xy",
        lambda *a, **k: clicks.append((a, k)) or True,
    )

    result = CliRunner().invoke(cli, [
        "click", "--window", "123", "--x", "1", "--y", "1",
        "--focus-titlebar", "--go",
    ])
    assert result.exit_code == 4
    assert "not foreground" in result.output
    assert "click not sent" in result.output
    assert clicks == []
