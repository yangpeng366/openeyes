"""Linux AT-SPI backend contracts, exercised with a small fake tree."""
from __future__ import annotations

import sys
from types import SimpleNamespace

from openeyes.backends import atspi
from openeyes.core.schema import Element


class _States:
    def __init__(self, names):
        self.names = set(names)

    def contains(self, name):
        return name in self.names


class _Action:
    def __init__(self, names):
        self.names = names
        self.calls = []
        self.nActions = len(names)

    def getName(self, index):
        return self.names[index]

    def doAction(self, index):
        self.calls.append(index)
        return True


class _Editable:
    def __init__(self, owner):
        self.owner = owner

    def insertText(self, offset, value, length):
        assert length == len(value)
        current = self.owner.value
        self.owner.value = current[:offset] + value + current[offset:]
        return True


class _Text:
    def __init__(self, owner):
        self.owner = owner
        self.caretOffset = owner.caret

    @property
    def characterCount(self):
        return len(self.owner.value)

    def getText(self, start, end):
        return self.owner.value[start:end]


class _Node:
    def __init__(self, role, name="", *, pid=123, path="", bounds=(0, 0, 0, 0),
                 states=("STATE_VISIBLE", "STATE_SHOWING", "STATE_ENABLED"),
                 children=(), actions=(), value="", caret=0, accessible_id=""):
        self.role = role
        self.name = name
        self.pid = pid
        self.path = path
        self.bounds = bounds
        self.states = _States(states)
        self.children = list(children)
        self.actions = _Action(list(actions))
        self.value = value
        self.caret = caret
        self.accessible_id = accessible_id
        self.childCount = len(self.children)

    def getRoleName(self):
        return self.role

    def get_process_id(self):
        return self.pid

    def getState(self):
        return self.states

    def getChildAtIndex(self, index):
        return self.children[index]

    def get_accessible_id(self):
        return self.accessible_id

    def queryComponent(self):
        return self

    def getExtents(self, coord_type):
        del coord_type
        return self.bounds

    def queryAction(self):
        if not self.actions.names:
            raise RuntimeError("no actions")
        return self.actions

    def queryText(self):
        return _Text(self)

    def queryEditableText(self):
        if "STATE_EDITABLE" not in self.states.names:
            raise RuntimeError("not editable")
        return _Editable(self)


def _install_tree(monkeypatch, *, focused=True):
    entry_states = ["STATE_VISIBLE", "STATE_SHOWING", "STATE_ENABLED",
                    "STATE_EDITABLE"]
    if focused:
        entry_states.append("STATE_FOCUSED")
    entry = _Node(
        "text", "Test input", path="/app/entry", bounds=(30, 55, 140, 28),
        states=entry_states, actions=("activate",), value="", caret=0,
    )
    button = _Node(
        "push button", "Submit", path="/app/submit",
        bounds=(190, 100, 60, 30), actions=("click",),
        states=("STATE_VISIBLE", "STATE_SHOWING", "STATE_SENSITIVE"),
    )
    panel = _Node(
        "panel", path="/app/panel", bounds=(10, 30, 280, 190),
        children=(entry, button),
    )
    window = _Node(
        "dialog", "Smoke dialog", path="/app/window",
        bounds=(10, 20, 300, 240), children=(panel,),
    )
    app = _Node("application", "test-app", children=(window,))
    desktop = _Node("desktop", children=(app,))
    fake = SimpleNamespace(
        Registry=SimpleNamespace(getDesktop=lambda _index: desktop),
        XY_SCREEN=0,
        STATE_VISIBLE="STATE_VISIBLE",
        STATE_SHOWING="STATE_SHOWING",
        STATE_ENABLED="STATE_ENABLED",
        STATE_SENSITIVE="STATE_SENSITIVE",
        STATE_FOCUSED="STATE_FOCUSED",
        STATE_SELECTED="STATE_SELECTED",
        STATE_EDITABLE="STATE_EDITABLE",
        STATE_PROTECTED="STATE_PROTECTED",
    )
    monkeypatch.setitem(sys.modules, "pyatspi", fake)
    return window, entry, button, desktop


def test_list_and_detect_accessible_window(monkeypatch):
    _install_tree(monkeypatch)

    windows = atspi.list_windows()
    assert len(windows) == 1
    assert windows[0].title == "Smoke dialog"
    assert windows[0].pid == 123

    elements = atspi.detect_elements(windows[0].hwnd)
    assert [(item.control_type, item.name) for item in elements] == [
        ("Edit", "Test input"),
        ("Button", "Submit"),
    ]
    assert elements[1].state.enabled
    assert elements[0].bbox.x == 20
    assert elements[0].bbox.y == 35
    assert elements[0].state.focused


def test_text_value_reads_character_count_instead_of_negative_end(monkeypatch):
    _window, entry_node, _button, _desktop = _install_tree(monkeypatch)
    entry_node.value = "accessible text"
    entry = atspi.detect_elements(atspi.list_windows()[0].hwnd)[0]
    assert entry.value == "accessible text"


def test_click_revalidates_and_activates_unique_control(monkeypatch):
    window, _entry, button, _desktop = _install_tree(
        monkeypatch, focused=False)
    window_id = atspi.list_windows()[0].hwnd
    target = next(
        item for item in atspi.detect_elements(window_id)
        if item.name == "Submit"
    )
    checks = []

    def verify(live):
        checks.append(live)
        return atspi.selector_guard(window_id, target, live=live)

    report = atspi.click_element(
        window_id, expected=target, name_contains="Submit", verify=verify,
        dry_run=False,
    )
    assert report["ok"]
    assert report["method"] == "atspi"
    assert not report["physical_input"]
    assert len(checks) == 2
    assert button.actions.calls == [0]


def test_click_refuses_ambiguous_selector(monkeypatch):
    _install_tree(monkeypatch, focused=False)
    window_id = atspi.list_windows()[0].hwnd
    report = atspi.click_element(window_id, name_regex=".")
    assert not report["ok"]
    assert report["error_code"] == "TARGET_CHANGED"


def test_type_text_inserts_at_focused_accessible_caret(monkeypatch):
    _install_tree(monkeypatch)
    from openeyes.actuators.atspi import type_text

    type_text("Ubuntu")
    entry = atspi.detect_elements(atspi.list_windows()[0].hwnd)[0]
    assert entry.value == "Ubuntu"


def test_type_text_requires_focused_editable_control(monkeypatch):
    _install_tree(monkeypatch, focused=False)
    from openeyes.actuators.atspi import type_text

    try:
        type_text("no target")
    except ValueError as exc:
        assert "focused editable AT-SPI" in str(exc)
    else:
        raise AssertionError("typing without a focused field must fail")


def test_atspi_selector_guard_detects_changed_window(monkeypatch):
    _install_tree(monkeypatch, focused=False)
    window_id = atspi.list_windows()[0].hwnd
    target = next(
        item for item in atspi.detect_elements(window_id)
        if item.name == "Submit"
    )
    changed = Element(
        backend=target.backend,
        control_type=target.control_type,
        name="Different",
        bbox=target.bbox,
        center=target.center,
        class_name=target.class_name,
    )
    report = atspi.selector_guard(window_id, changed)
    assert not report["ok"]
