"""Contract tests for the CLI output contract.

An agent driving ``eyes`` needs a stable shape to parse and a failure it
can act on. These tests pin both:

* ``--json`` works before *and* after the subcommand - a caller should
  not have to remember which order a given verb accepts;
* the JSON is the same data the human view renders;
* a failure exits non-zero and names the cause.
"""
from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from openeyes.cli.main import cli
from openeyes.cli.output import render_table


def _run(*args):
    """Invoke the CLI with stdout and stderr kept apart.

    An agent pipes stdout into a JSON parser, so the human error line on
    stderr must not pollute stdout - that separation is part of the
    contract, and the tests read ``result.stdout`` for that reason.
    """
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


# ------------------------------------------------------------- the switch
def test_json_before_the_subcommand():
    result = _run("--json", "windows", "list")
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert "windows" in payload


def test_json_after_the_subcommand():
    result = _run("windows", "list", "--json")
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert "windows" in payload


def test_both_orders_produce_the_same_shape():
    before = json.loads(_run("--json", "windows", "list").output)
    after = json.loads(_run("windows", "list", "--json").output)
    assert sorted(before) == sorted(after)


def test_without_json_the_human_view_is_a_table():
    result = _run("windows", "list")
    assert result.exit_code == 0
    assert "hwnd" in result.output
    with pytest.raises(json.JSONDecodeError):
        json.loads(result.stdout)


# ------------------------------------------------------------- detect
def test_detect_json_reports_the_window_and_the_count():
    result = _run("--json", "detect", "--window", "1")
    # hwnd 1 does not exist, so this must fail loudly rather than pretend
    assert result.exit_code != 0
    assert "error" in result.stdout.lower()


def test_detect_json_on_a_real_window(monkeypatch):
    from openeyes.core.schema import BBox, Center, Element

    element = Element(backend="uia", control_type="Button", name="OK",
                      bbox=BBox(1, 2, 30, 40), center=Center(16, 22),
                      automation_id="OkButton")
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [element])
    result = _run("--json", "detect", "--window", "42")
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["hwnd"] == 42
    assert payload["count"] == 1
    assert payload["elements"][0]["automation_id"] == "OkButton"


def test_detect_honours_the_automation_id_filter(monkeypatch):
    from openeyes.core.schema import BBox, Center, Element

    elements = [
        Element(backend="uia", control_type="Button", name="a",
                bbox=BBox(0, 0, 10, 10), center=Center(5, 5),
                automation_id="First"),
        Element(backend="uia", control_type="Button", name="b",
                bbox=BBox(0, 0, 10, 10), center=Center(5, 5),
                automation_id="Second"),
    ]
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: elements)
    result = _run("--json", "detect", "--window", "42",
                  "--automation-id", "Second")
    payload = json.loads(result.stdout)
    assert payload["count"] == 1
    assert payload["elements"][0]["automation_id"] == "Second"


# ------------------------------------------------------------- failures
def test_a_failure_names_the_cause_and_exits_non_zero(monkeypatch):
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: (_ for _ in ()).throw(
                            RuntimeError("the window handle is stale")))
    result = _run("--json", "detect", "--window", "999")
    assert result.exit_code == 4
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "stale" in payload["error"]


def test_a_failure_without_json_says_what_went_wrong_on_stderr(monkeypatch):
    """Without --json the human line goes to stderr, and stdout stays empty.

    An agent that asked for JSON must be able to trust that stdout holds
    JSON and nothing else - so the error line may not leak into it.
    """
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: (_ for _ in ()).throw(
                            RuntimeError("the window handle is stale")))
    result = _run("detect", "--window", "999")
    assert result.exit_code == 4
    assert "stale" in result.stderr
    assert result.stdout == ""


def test_click_without_a_target_reports_which_filters_were_used(monkeypatch):
    monkeypatch.setattr("openeyes.cli.main.detect_elements", lambda *a, **k: [])
    result = _run("--json", "click", "--window", "42", "--name-contains", "Save")
    assert result.exit_code == 3
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "Save" in payload["error"]


def test_a_dry_run_click_never_clicks(monkeypatch):
    from openeyes.core.schema import BBox, Center, Element

    element = Element(backend="uia", control_type="Button", name="Save",
                      bbox=BBox(0, 0, 10, 10), center=Center(5, 5),
                      automation_id="SaveButton")
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [element])

    def fail(*a, **k):
        raise AssertionError("a dry-run must not click")

    monkeypatch.setattr("openeyes.cli.main.click_xy", fail)
    result = _run("--json", "click", "--window", "42", "--name-contains", "Save")
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["clicked"] is False
    assert payload["dry_run"] is True
    assert payload["target"]["automation_id"] == "SaveButton"


# ------------------------------------------------------------- table
def test_render_table_prints_headers_and_rows(capsys):
    render_table(["a", "bb"], [["1", "2"]])
    out = capsys.readouterr().out
    assert "a" in out and "bb" in out
    assert "1" in out and "2" in out


def test_render_table_says_none_when_there_is_nothing(capsys):
    render_table(["a"], [])
    assert "none" in capsys.readouterr().out

# ------------------------------------------------------- the delivery path
def _save_element():
    from openeyes.core.schema import BBox, Center, Element

    return Element(backend="uia", control_type="Button", name="Save",
                   bbox=BBox(0, 0, 10, 10), center=Center(5, 5),
                   automation_id="SaveButton")


def test_a_dry_run_reports_the_delivery_path_it_would_use(monkeypatch):
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    result = _run("--json", "click", "--window", "42",
                  "--name-contains", "Save", "--method", "invoke")
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["method"] == "invoke"
    assert payload["physical_input"] is False
    assert payload["focus_stolen"] is False
    assert payload["cursor_moved"] is False


def test_a_dry_run_reports_the_method_it_was_asked_for(monkeypatch):
    """A dry run names the path that was asked for; a real click names the
    path that ran."""
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    result = _run("--json", "click", "--window", "42", "--name-contains", "Save")
    payload = json.loads(result.stdout)
    assert payload["method"] == "auto"
    assert payload["physical_input"] is False


def test_an_invoke_click_leaves_the_pointer_alone(monkeypatch):
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    seen = {}

    def fake_click_element(hwnd, **kwargs):
        seen.update(kwargs)
        return {"ok": True, "method": "invoke", "name": "Save",
                "physical_input": False, "cursor_moved": False,
                "focus_stolen": False}

    monkeypatch.setattr("openeyes.core.selector.click_element",
                        fake_click_element)

    def fail(*a, **k):
        raise AssertionError("an invoke must not move the mouse")

    monkeypatch.setattr("openeyes.cli.main.click_xy", fail)

    result = _run("--json", "click", "--window", "42", "--name-contains", "Save",
                  "--method", "invoke", "--go")
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert seen["method"] == "invoke"
    assert payload["method"] == "invoke"
    assert payload["physical_input"] is False
    assert payload["cursor_moved"] is False


def test_an_invoke_never_downgrades_to_a_physical_click(monkeypatch):
    """A control that cannot be invoked is a failure, not a mouse move."""
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: {"ok": False, "method": None,
                         "error": "invoke failed: no pattern"})

    def fail(*a, **k):
        raise AssertionError("a failed invoke must not move the mouse")

    monkeypatch.setattr("openeyes.cli.main.click_xy", fail)

    result = _run("--json", "click", "--window", "42", "--name-contains", "Save",
                  "--method", "invoke", "--go")
    assert result.exit_code != 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "invoke failed" in payload["error"]


def test_an_invoke_needs_a_selector_target():
    """Coordinates are pixels; there is nothing to invoke."""
    result = _run("--json", "click", "--window", "42", "--x", "5", "--y", "6",
                  "--method", "invoke", "--go")
    assert result.exit_code != 0
    assert "invoke" in result.stderr


def test_a_physical_click_says_it_moved_the_pointer(monkeypatch):
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: _fresh_click_report())

    def fail(*a, **k):
        raise AssertionError("selector clicks must use the live backend")

    monkeypatch.setattr("openeyes.cli.main.click_xy", fail)
    result = _run("--json", "click", "--window", "42", "--name-contains", "Save",
                  "--method", "pixel", "--go")
    payload = json.loads(result.stdout)
    assert payload["method"] == "pixel"
    assert payload["physical_input"] is True
    assert payload["cursor_moved"] is True


def test_a_physical_click_reports_the_focus_it_took(monkeypatch):
    """The focus came onto the target: a cost, and it is reported."""
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: _fresh_click_report(focus_stolen=True))
    result = _run("--json", "click", "--window", "42", "--name-contains", "Save",
                  "--method", "pixel", "--go")
    payload = json.loads(result.stdout)
    assert payload["focus_stolen"] is True


# ------------------------------------------------- the coordinate contract
def test_a_pixel_click_reports_local_and_screen_coordinates(monkeypatch):
    """``center`` is where the element says it is; ``screen_point`` is where
    the pointer actually went. A caller needs both to tell the spaces apart."""
    element = _save_element()
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [element])
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: _fresh_click_report(
            center=(10, 20), screen_point=(310, 220)))

    def fail(*a, **k):
        raise AssertionError("a selector pixel click is re-resolved live")

    monkeypatch.setattr("openeyes.cli.main.click_xy", fail)

    result = _run("--json", "click", "--window", "42",
                  "--name-contains", "Save", "--method", "pixel", "--go")
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["center"] == {"x": 10, "y": 20}
    assert payload["screen_point"] == {"x": 310, "y": 220}
    assert payload["target"]["center"] == {"x": 5, "y": 5}


def test_absolute_coordinates_report_themselves_as_the_screen_point(monkeypatch):
    """``--x/--y`` is absolute already: center and screen_point agree."""
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr("openeyes.cli.main._window_origin", lambda hwnd: (300, 200))
    monkeypatch.setattr("openeyes.cli.main.click_xy", lambda *a, **k: None)
    monkeypatch.setattr("openeyes.cli.main.foreground_window", lambda: 42)

    result = _run("--json", "click", "--window", "42", "--x", "310", "--y", "220",
                  "--method", "pixel", "--go")
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["center"] == {"x": 310, "y": 220}
    assert payload["screen_point"] == {"x": 310, "y": 220}


def test_a_semantic_click_keeps_its_old_shape(monkeypatch):
    """Only the pixel path reports a screen point; the ladder does not move
    the pointer, so it has none to report."""
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: {"ok": True, "method": "invoke", "physical_input": False,
                         "cursor_moved": False, "focus_stolen": False})

    result = _run("--json", "click", "--window", "42",
                  "--name-contains", "Save", "--method", "invoke", "--go")
    payload = json.loads(result.stdout)
    assert payload["method"] == "invoke"
    assert "screen_point" not in payload


# ------------------------------------------------------------- the budget
def test_the_default_budget_forbids_taking_the_foreground(monkeypatch):
    """Zero is the default: the pointer is not yours to move."""
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    seen = {}

    def fake_click_element(hwnd, **kwargs):
        seen.update(kwargs)
        return {"ok": True, "method": "invoke", "physical_input": False,
                "cursor_moved": False, "focus_stolen": False}

    monkeypatch.setattr("openeyes.core.selector.click_element",
                        fake_click_element)
    result = _run("--json", "click", "--window", "42",
                  "--name-contains", "Save", "--go")
    assert result.exit_code == 0
    assert seen["budget"].per_minute == 0
    assert seen["budget"].allows() is False


def test_a_budget_allows_the_physical_rung(monkeypatch):
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    seen = {}

    def fake_click_element(hwnd, **kwargs):
        seen.update(kwargs)
        return {"ok": True, "method": "pixel", "physical_input": True,
                "cursor_moved": True, "focus_stolen": False}

    monkeypatch.setattr("openeyes.core.selector.click_element",
                        fake_click_element)
    result = _run("--json", "click", "--window", "42", "--name-contains", "Save",
                  "--budget", "3", "--go")
    payload = json.loads(result.stdout)
    assert seen["budget"].per_minute == 3
    assert payload["method"] == "pixel"
    assert payload["physical_input"] is True


def test_a_refused_action_reports_a_structured_code(monkeypatch):
    """No budget, no pointer: the caller gets a code, not a moved mouse."""
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: {"ok": False, "method": None,
                         "error": "invoke failed: no pattern | the disturbance "
                                  "budget does not allow a physical click",
                         "error_code": "BACKGROUND_UNAVAILABLE"})

    def fail(*a, **k):
        raise AssertionError("the default must not move the mouse")

    monkeypatch.setattr("openeyes.cli.main.click_xy", fail)

    result = _run("--json", "click", "--window", "42",
                  "--name-contains", "Save", "--go")
    assert result.exit_code != 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error_code"] == "BACKGROUND_UNAVAILABLE"
def _fresh_click_report(*, method="pixel", center=(5, 5),
                        local_center=None,
                        screen_point=(5, 5), physical=True,
                        focus_stolen=False):
    return {
        "ok": True, "method": method, "center": center,
        "local_center": local_center,
        "screen_point": screen_point,
        "physical_input": physical, "cursor_moved": physical,
        "focus_stolen": focus_stolen,
    }


def test_raw_coordinates_ignore_a_matching_element(monkeypatch):
    """The trust gate may inspect an element; it must not move the click."""
    from openeyes.core.schema import BBox, Center, Element

    element = Element(
        backend="uia", control_type="Button", name="Save",
        bbox=BBox(0, 0, 100, 100), center=Center(50, 50),
        automation_id="SaveButton",
    )
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [element])
    monkeypatch.setattr("openeyes.cli.main._window_origin",
                        lambda hwnd: (300, 200))
    monkeypatch.setattr("openeyes.cli.main.foreground_window", lambda: 42)
    clicked = []
    monkeypatch.setattr("openeyes.cli.main.click_xy",
                        lambda x, y, **k: clicked.append((x, y)) or True)
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("raw coordinates must not re-resolve an element")),
    )

    result = _run(
        "--json", "click", "--window", "42", "--x", "310", "--y", "220",
        "--method", "pixel", "--go",
    )

    assert result.exit_code == 0, result.stderr
    assert clicked == [(310, 220)]
    payload = json.loads(result.stdout)
    assert payload["center"] == {"x": 310, "y": 220}
    assert payload["screen_point"] == {"x": 310, "y": 220}


def test_auto_right_double_click_uses_the_live_gesture_path(monkeypatch):
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    seen = {}

    def fake_click_element(hwnd, **kwargs):
        seen.update(kwargs)
        return _fresh_click_report()

    monkeypatch.setattr("openeyes.core.selector.click_element",
                        fake_click_element)

    result = _run(
        "--json", "click", "--window", "42", "--name-contains", "Save",
        "--method", "auto", "--button", "right", "--double",
        "--budget", "1", "--go",
    )

    assert result.exit_code == 0, result.stderr
    assert seen["method"] == "auto"
    assert seen["button"] == "right"
    assert seen["double"] is True


def test_invoke_refuses_a_physical_gesture_before_the_backend(monkeypatch):
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("the backend must not receive this click")),
    )

    result = _run(
        "--json", "click", "--window", "42", "--name-contains", "Save",
        "--method", "invoke", "--button", "right", "--go",
    )

    assert result.exit_code != 0
    assert "cannot deliver" in result.stderr



def test_selector_return_to_origin_restores_the_cursor_after_success(monkeypatch):
    import win32api

    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    events = []

    monkeypatch.setattr(win32api, "GetCursorPos",
                        lambda: events.append("get") or (11, 22))
    monkeypatch.setattr(win32api, "SetCursorPos",
                        lambda point: events.append(("set", point)) or True)

    def fake_click_element(hwnd, **kwargs):
        events.append("click")
        return _fresh_click_report()

    monkeypatch.setattr("openeyes.core.selector.click_element",
                        fake_click_element)

    result = _run(
        "--json", "click", "--window", "42", "--name-contains", "Save",
        "--method", "pixel", "--return-to-origin", "--go",
    )

    assert result.exit_code == 0, result.stderr
    assert events == ["get", "click", ("set", (11, 22)), "get"]


def test_selector_return_to_origin_restores_the_cursor_after_backend_failure(
        monkeypatch):
    import win32api

    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    events = []

    monkeypatch.setattr(win32api, "GetCursorPos",
                        lambda: events.append("get") or (11, 22))
    monkeypatch.setattr(win32api, "SetCursorPos",
                        lambda point: events.append(("set", point)) or True)

    def fake_click_element(hwnd, **kwargs):
        events.append("click")
        return {"ok": False, "method": None,
                "error": "pointer did not land",
                "error_code": "INPUT_UNAVAILABLE"}

    monkeypatch.setattr("openeyes.core.selector.click_element",
                        fake_click_element)

    result = _run(
        "--json", "click", "--window", "42", "--name-contains", "Save",
        "--method", "pixel", "--return-to-origin", "--go",
    )

    assert result.exit_code == 5
    assert events == ["get", "click", ("set", (11, 22)), "get"]
    payload = json.loads(result.stdout)
    assert payload["error_code"] == "INPUT_UNAVAILABLE"


def test_raw_click_refused_by_pointer_movement_is_unavailable(monkeypatch):
    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr("openeyes.cli.main.foreground_window", lambda: 42)
    monkeypatch.setattr("openeyes.cli.main.click_xy", lambda *a, **k: False)

    result = _run(
        "--json", "click", "--window", "42", "--x", "310", "--y", "220",
        "--method", "pixel", "--go",
    )

    assert result.exit_code == 5
    payload = json.loads(result.stdout)
    assert payload["error_code"] == "INPUT_UNAVAILABLE"
    assert "no button event was sent" in payload["error"]


def test_raw_return_to_origin_restores_after_backend_exception(monkeypatch):
    import win32api

    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    events = []
    monkeypatch.setattr(win32api, "GetCursorPos",
                        lambda: events.append("get") or (11, 22))
    monkeypatch.setattr(win32api, "SetCursorPos",
                        lambda point: events.append(("set", point)) or True)
    monkeypatch.setattr("openeyes.cli.main.foreground_window", lambda: 42)

    def fail(*args, **kwargs):
        events.append("click")
        raise OSError("mouse_event failed")

    monkeypatch.setattr("openeyes.cli.main.click_xy", fail)
    result = _run(
        "--json", "click", "--window", "42", "--x", "310", "--y", "220",
        "--method", "pixel", "--return-to-origin", "--go",
    )

    assert result.exit_code == 5
    assert events == ["get", "click", ("set", (11, 22)), "get"]
    payload = json.loads(result.stdout)
    assert payload["error_code"] == "INPUT_UNCONFIRMED"


def test_restore_failure_does_not_mask_the_action_result(monkeypatch):
    """A failed cursor restore is reported alongside, never instead of,
    the click's own ``ok`` / ``error_code`` - for a success and a refusal."""
    import win32api

    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr(win32api, "GetCursorPos", lambda: (11, 22))
    # A refused restore: SetCursorPos returns False.
    monkeypatch.setattr(win32api, "SetCursorPos", lambda point: False)

    # A successful click stays ok=True and gains cursor_restore_error.
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: _fresh_click_report())
    result = _run(
        "--json", "click", "--window", "42", "--name-contains", "Save",
        "--method", "pixel", "--return-to-origin", "--go",
    )
    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert "cursor restoration was refused" in payload["cursor_restore_error"]

    # A refused click keeps its own error_code, with the restore noted.
    monkeypatch.setattr(
        "openeyes.core.selector.click_element",
        lambda *a, **k: {"ok": False, "method": None,
                         "error": "pointer did not land",
                         "error_code": "INPUT_UNAVAILABLE"})
    result = _run(
        "--json", "click", "--window", "42", "--name-contains", "Save",
        "--method", "pixel", "--return-to-origin", "--go",
    )
    assert result.exit_code == 5
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error_code"] == "INPUT_UNAVAILABLE"
    assert "cursor restoration was refused" in payload["cursor_restore_error"]


def test_selector_backend_exception_still_reports_restore_failure(monkeypatch):
    """The action-exception branch attaches the restore error without
    hiding the exception that actually stopped the click."""
    import win32api

    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr(win32api, "GetCursorPos", lambda: (11, 22))
    monkeypatch.setattr(win32api, "SetCursorPos", lambda point: False)

    def boom(*a, **k):
        raise OSError("backend crashed")

    monkeypatch.setattr("openeyes.core.selector.click_element", boom)
    result = _run(
        "--json", "click", "--window", "42", "--name-contains", "Save",
        "--method", "pixel", "--return-to-origin", "--go",
    )
    assert result.exit_code == 4
    payload = json.loads(result.stdout)
    assert "backend crashed" in payload["error"]
    assert "cursor restoration was refused" in payload["cursor_restore_error"]


def test_invalid_raw_coordinates_rejected_before_observation(monkeypatch):
    def observed(*a, **k):
        raise AssertionError("UIA must not be observed for invalid coordinates")

    monkeypatch.setattr("openeyes.cli.main.detect_elements", observed)
    result = _run("--json", "click", "--window", "42", "--x", "5",
                  "--method", "pixel", "--go")
    assert result.exit_code == 2
    assert "--x and --y must be supplied together" in result.stderr


def test_semantic_method_with_raw_coordinates_rejected_before_observation(
        monkeypatch):
    def observed(*a, **k):
        raise AssertionError("UIA must not be observed for a coordinate-only invoke")

    monkeypatch.setattr("openeyes.cli.main.detect_elements", observed)
    result = _run("--json", "click", "--window", "42", "--x", "5", "--y", "6",
                  "--method", "message", "--go")
    assert result.exit_code == 2
    assert "--method message needs a selector target" in result.stderr


def test_focus_rejection_keeps_error_code_when_restore_fails(monkeypatch):
    """A focus refusal stays BACKGROUND_UNAVAILABLE even when the cursor
    cannot be restored; the restore error is attached, not swapped in."""
    import win32api

    monkeypatch.setattr("openeyes.cli.main.detect_elements",
                        lambda *a, **k: [_save_element()])
    monkeypatch.setattr("openeyes.actuators.win32.focus_window",
                        lambda hwnd: False)
    monkeypatch.setattr("openeyes.cli.main.foreground_window", lambda: 42)
    monkeypatch.setattr(win32api, "GetCursorPos", lambda: (11, 22))

    def refuse(point):
        raise OSError("cursor move refused")

    monkeypatch.setattr(win32api, "SetCursorPos", refuse)

    def fail(*a, **k):
        raise AssertionError("a refused focus must not send a click")

    monkeypatch.setattr("openeyes.cli.main.click_xy", fail)

    result = _run(
        "--json", "click", "--window", "42", "--x", "310", "--y", "220",
        "--method", "pixel", "--focus-titlebar", "--return-to-origin", "--go",
    )
    assert result.exit_code == 4
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error_code"] == "BACKGROUND_UNAVAILABLE"
    assert "cursor move refused" in payload["cursor_restore_error"]
