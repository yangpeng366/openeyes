"""Linux desktop discovery and semantic actions through AT-SPI."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from typing import Any

from openeyes.core.schema import BBox, Center, Element, ElementState, WindowInfo

_WINDOW_ROLES = {"dialog", "frame", "window"}
_CONTROL_TYPES = {
    "button": "Button",
    "check box": "CheckBox",
    "combo box": "ComboBox",
    "link": "Hyperlink",
    "list item": "ListItem",
    "menu item": "MenuItem",
    "page tab": "TabItem",
    "push button": "Button",
    "radio button": "RadioButton",
    "slider": "Slider",
    "spin button": "Spinner",
    "table cell": "DataItem",
    "text": "Text",
    "toggle button": "Button",
    "tree item": "TreeItem",
}


def _pyatspi():
    try:
        import pyatspi
    except ImportError as exc:
        raise ImportError(
            "Linux desktop automation needs the Ubuntu AT-SPI bindings: "
            "sudo apt install python3-pyatspi. A virtual environment must "
            "use --system-site-packages to see this system package."
        ) from exc
    return pyatspi


def _desktop():
    return _pyatspi().Registry.getDesktop(0)


def _children(node: Any) -> list[Any]:
    try:
        return [node.getChildAtIndex(i) for i in range(node.childCount)]
    except Exception:
        return []


def _role(node: Any) -> str:
    try:
        return str(node.getRoleName() or "").strip().casefold()
    except Exception:
        return ""


def _has_state(node: Any, state_name: str) -> bool:
    try:
        state = getattr(_pyatspi(), state_name)
        return bool(node.getState().contains(state))
    except Exception:
        return False


def _is_visible(node: Any) -> bool:
    return (_has_state(node, "STATE_VISIBLE")
            or _has_state(node, "STATE_SHOWING"))


def _bounds(node: Any) -> tuple[int, int, int, int]:
    try:
        x, y, width, height = node.queryComponent().getExtents(
            _pyatspi().XY_SCREEN)
        return int(x), int(y), max(0, int(width)), max(0, int(height))
    except Exception:
        return 0, 0, 0, 0


def _window_id(node: Any) -> int:
    try:
        pid = int(node.get_process_id())
    except Exception:
        pid = 0
    try:
        path = str(node.path)
    except Exception:
        path = ""
    identity = f"{pid}:{path or getattr(node, 'name', '')}"
    value = int.from_bytes(
        hashlib.sha256(identity.encode("utf-8")).digest()[:8], "big"
    ) & ((1 << 63) - 1)
    return value or 1


def _top_level_windows() -> list[tuple[Any, Any]]:
    found = []
    for app in _children(_desktop()):
        for window in _children(app):
            if _role(window) in _WINDOW_ROLES and _is_visible(window):
                found.append((app, window))
    return found


def _find_window(hwnd: int) -> tuple[Any, Any]:
    for app, window in _top_level_windows():
        if _window_id(window) == int(hwnd):
            return app, window
    raise LookupError(f"AT-SPI window id {hwnd} is not present")


def _window_info(app: Any, window: Any) -> WindowInfo:
    try:
        pid = int(window.get_process_id())
    except Exception:
        try:
            pid = int(app.get_process_id())
        except Exception:
            pid = 0
    x, y, width, height = _bounds(window)
    return WindowInfo(
        hwnd=_window_id(window),
        pid=pid,
        title=str(window.name or app.name or ""),
        class_name=str(app.name or _role(window)),
        x=x,
        y=y,
        w=width,
        h=height,
    )


def list_windows() -> list[WindowInfo]:
    """Return visible AT-SPI top-level windows with stable per-window ids."""
    return [_window_info(app, window)
            for app, window in _top_level_windows()]


def _text_value(node: Any) -> str:
    if _has_state(node, "STATE_PROTECTED"):
        return ""
    try:
        text = node.queryText()
        return str(text.getText(0, max(0, int(text.characterCount))) or "")
    except Exception:
        return ""


def _element(node: Any, window_origin: tuple[int, int],
             parent_chain: list[str]) -> Element | None:
    role = _role(node)
    editable = _has_state(node, "STATE_EDITABLE")
    control_type = "Edit" if editable else _CONTROL_TYPES.get(role)
    if control_type is None:
        return None
    if not _is_visible(node):
        return None
    left, top, width, height = _bounds(node)
    x = left - window_origin[0]
    y = top - window_origin[1]
    value = _text_value(node) if editable else ""
    try:
        automation_id = str(node.get_accessible_id() or "")
    except Exception:
        automation_id = ""
    return Element(
        backend="atspi",
        control_type=control_type,
        name=str(node.name or "").strip(),
        bbox=BBox(x, y, width, height),
        center=Center(x + width // 2, y + height // 2),
        automation_id=automation_id,
        class_name=role,
        interactive=True,
        state=ElementState(
            enabled=(
                _has_state(node, "STATE_ENABLED")
                or _has_state(node, "STATE_SENSITIVE")
            ),
            visible=True,
            focused=_has_state(node, "STATE_FOCUSED"),
            selected=_has_state(node, "STATE_SELECTED"),
        ),
        parent_chain=parent_chain,
        value=value,
    )


def _records(hwnd: int, max_depth: int = 12) -> list[tuple[Element, Any]]:
    _app, window = _find_window(hwnd)
    origin_x, origin_y, _width, _height = _bounds(window)
    records: list[tuple[Element, Any]] = []

    def walk(node: Any, depth: int, parents: list[str]) -> None:
        if depth > max_depth:
            return
        role = _role(node)
        item = _element(node, (origin_x, origin_y), parents)
        if item is not None:
            records.append((item, node))
        next_parents = parents + ([role] if role else [])
        for child in _children(node):
            walk(child, depth + 1, next_parents)

    for child in _children(window):
        walk(child, 1, ["window"])
    return records


def detect_elements(hwnd: int, *, restore: bool = False,
                    max_depth: int = 12) -> list[Element]:
    """Read visible interactive controls from one top-level window."""
    del restore
    return [element for element, _node in _records(hwnd, max_depth)]


def _matches(element: Element, *, name_contains: str | None = None,
             name_regex: str | None = None, control_type: str | None = None,
             automation_id: str | None = None) -> bool:
    if automation_id and element.automation_id != automation_id:
        return False
    if name_contains and name_contains.casefold() not in element.name.casefold():
        return False
    if name_regex and not re.search(name_regex, element.name, re.IGNORECASE):
        return False
    return not (
        control_type
        and element.control_type.casefold() != control_type.casefold()
    )


def selector_guard(hwnd: int, expected: Element, *,
                   live: Any | None = None) -> dict[str, Any]:
    """Re-read a selector and reject disappearance, ambiguity or rebinding."""
    from openeyes.agent.errors import OBSERVATION_UNAVAILABLE, TARGET_CHANGED
    from openeyes.core.selector import same_target

    try:
        elements = detect_elements(hwnd)
    except Exception as exc:
        return {
            "ok": False,
            "error_code": OBSERVATION_UNAVAILABLE,
            "error": f"could not re-read AT-SPI window {hwnd}: {exc}",
        }
    if expected.automation_id:
        candidates = [item for item in elements
                      if item.automation_id == expected.automation_id]
    elif expected.name:
        candidates = [item for item in elements if item.name == expected.name]
    else:
        candidates = []
    if len(candidates) != 1:
        return {
            "ok": False,
            "error_code": TARGET_CHANGED,
            "error": (
                "the live AT-SPI selector is missing or ambiguous "
                f"(matches={len(candidates)})"
            ),
        }
    target = candidates[0]
    matches, reason = same_target(expected, target)
    if not matches:
        return {
            "ok": False,
            "error_code": TARGET_CHANGED,
            "error": f"the live AT-SPI selector changed: {reason}",
        }
    if isinstance(live, Element):
        matches, reason = same_target(target, live)
        if not matches:
            return {
                "ok": False,
                "error_code": TARGET_CHANGED,
                "error": f"the observed AT-SPI element changed: {reason}",
            }
    return {"ok": True, "target": target, "elements": elements}


def _action_interface(node: Any) -> Any:
    try:
        return node.queryAction()
    except Exception:
        return None


def click_element(hwnd: int, *, name_contains: str | None = None,
                  name_regex: str | None = None,
                  control_type: str | None = None,
                  automation_id: str | None = None,
                  method: str = "auto", dry_run: bool = True,
                  button: str = "left", double: bool = False,
                  expected: Element | None = None,
                  verify: Callable[[Any], dict[str, Any]] | None = None,
                  **_unused: Any) -> dict[str, Any]:
    """Activate one unique accessible control without moving the pointer."""
    from openeyes.agent.errors import TARGET_CHANGED
    from openeyes.core.selector import same_target

    if method not in {"auto", "invoke"}:
        return {
            "ok": False,
            "error_code": "BACKGROUND_UNAVAILABLE",
            "error": f"AT-SPI cannot deliver click method {method!r}",
        }
    if button != "left" or double:
        return {
            "ok": False,
            "error_code": "BACKGROUND_UNAVAILABLE",
            "error": "AT-SPI actions support only a single left activation",
        }
    try:
        records = _records(hwnd)
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "OBSERVATION_UNAVAILABLE",
            "error": str(exc),
        }
    matches = [
        (element, node) for element, node in records
        if _matches(
            element,
            name_contains=name_contains,
            name_regex=name_regex,
            control_type=control_type,
            automation_id=automation_id,
        )
    ]
    if expected is not None:
        if expected.automation_id:
            matches = [(element, node) for element, node in records
                       if element.automation_id == expected.automation_id]
        elif expected.name:
            matches = [(element, node) for element, node in records
                       if element.name == expected.name]
    if len(matches) != 1:
        return {
            "ok": False,
            "error_code": TARGET_CHANGED,
            "error": (
                "AT-SPI selector must match exactly one control "
                f"(matches={len(matches)})"
            ),
        }
    target, node = matches[0]
    if expected is not None:
        same, reason = same_target(expected, target)
        if not same:
            return {
                "ok": False,
                "error_code": TARGET_CHANGED,
                "error": f"the AT-SPI target changed: {reason}",
            }
    if not target.state.enabled or not target.state.visible:
        return {
            "ok": False,
            "error_code": "TARGET_CHANGED",
            "error": "the AT-SPI target is not enabled and visible",
        }
    if verify is not None:
        checked = verify(target)
        if not checked.get("ok"):
            return checked
        target = checked.get("target", target)
        try:
            records = _records(hwnd)
        except Exception as exc:
            return {
                "ok": False,
                "error_code": "OBSERVATION_UNAVAILABLE",
                "error": str(exc),
            }
        current = [(element, current_node) for element, current_node in records
                   if _matches(
                       element,
                       automation_id=target.automation_id or None,
                       name_contains=None if target.automation_id else target.name,
                       control_type=target.control_type,
                   )]
        if len(current) != 1:
            return {
                "ok": False,
                "error_code": TARGET_CHANGED,
                "error": "the AT-SPI target changed before activation",
            }
        target, node = current[0]
        checked = verify(target)
        if not checked.get("ok"):
            return checked
    if dry_run:
        return {
            "ok": True,
            "clicked": False,
            "dry_run": True,
            "method": "atspi",
            "physical_input": False,
        }
    if not target.state.enabled:
        return {
            "ok": False,
            "error_code": TARGET_CHANGED,
            "error": "the AT-SPI target is disabled",
        }
    action = _action_interface(node)
    if action is None:
        return {
            "ok": False,
            "error_code": "INVOKE_UNAVAILABLE",
            "error": "the AT-SPI target exposes no action interface",
        }
    try:
        names = [str(action.getName(i)).casefold()
                 for i in range(action.nActions)]
        index = next(
            i for i, name in enumerate(names)
            if name in {"click", "press", "activate", "default.activate"}
            or name.endswith(".activate")
        )
    except Exception:
        return {
            "ok": False,
            "error_code": "INVOKE_UNAVAILABLE",
            "error": "the AT-SPI target exposes no activation action",
        }
    try:
        activated = bool(action.doAction(index))
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "INVOKE_UNAVAILABLE",
            "error": f"AT-SPI activation failed: {exc}",
        }
    if not activated:
        return {
            "ok": False,
            "error_code": "INVOKE_UNAVAILABLE",
            "error": "the application refused the AT-SPI activation",
        }
    return {
        "ok": True,
        "clicked": True,
        "dry_run": False,
        "method": "atspi",
        "physical_input": False,
        "focus_stolen": False,
        "cursor_moved": False,
        "target": target.to_dict(),
    }
