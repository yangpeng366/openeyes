"""
OpenEyes MCP server — exposes core primitives as MCP tools.

Tools (24):
    list_windows()             -> [{hwnd, title, ...}, ...]
    capture_window(hwnd, out?, dry_run?) -> {path, size, captured}
    detect_elements(hwnd, restore?, depth?, name_contains?, control_type?, regex?)
                                -> [{backend, control_type, name, bbox, center, ...}, ...]
    click(hwnd?, x?, y?, name_contains?, control_type?, regex?,
          button?, double?, method?, budget?, dry_run?)
                                -> {clicked, center, target, method, error_code}
    grid(hwnd, row, col, rows?, cols?, dry_run?) -> {center: {x,y}}
    hotkey(combo, dry_run?)     -> {sent: bool, combo: str}
    type_text(text, interval?, dry_run?) -> {sent_chars: int}
    browser_launch(dry_run?)    -> {port, pid, profile_dir, launched}
    browser_tabs()              -> [{id, title, url, type}]
    browser_scan()              -> [{backend, control_type, name, bbox, center, hint, ...}]
    browser_click(--hint|--idx|--name-contains, --go?)
                                -> {clicked: bool, center: {x,y}, target: Element,
                                   method?: 'mouse'|'dom', covered_by?, note?}
    browser_type(--text, --hint|--idx|--name-contains?, dry_run?)
                                -> {sent_chars: int, into: str, press_enter: bool}
    browser_shot(--out, dry_run?) -> {path: str, captured: bool}
    browser_exec(--code|--code-file, --url-contains?, --go?)
                                -> {executed: bool, result: Any, code_sha1: str}
    click_by_id(hwnd, automation_id, method?, budget?, dry_run?)
                                -> {ok, method, name, center, landed, error}
    act_and_verify(hwnd, automation_id, expect, method?, budget?, retries?,
                   timeout?)
                                -> {ok, attempts, observed, elapsed, error}
    native_surfaces(app, cli_names?, schemes?, exe_names?)
                                -> {found, surfaces: [{kind, target, command}], ...}
    resolve_elements(hwnd?, port?, url_contains?, detections_path?)
                                -> {used_backend, attempts: [...], elements: [...]}
    vision_detect(detections_path?|--detections, origin_x?, origin_y?, score?)
                                -> [{backend, control_type, name, bbox, center, ...}, ...]
    app_ensure(title_contains?, class_name?, process_name?, exe?, aumid?,
              timeout?, dry_run?)
                                -> {ok, state, action, hwnd, pid, ...}
    record_replay(trajectory_path, live?, retries?, timeout?, interval?)
                                -> {ok, dry_run, actions, summary, failed_steps, ...}
    anchor_probe(hwnd, names[], app?, store?, threshold?, scale_product?,
                 color_theme?, roi_pad?)
                                -> {ok, matched, missing, ambiguous, unreadable, state, frame}
    anchor_wait(hwnd, names[], until?, timeout?, interval?, app?, store?, ...)
                                -> {ok, satisfied, polls, elapsed_s, frame_changes, last}

Run:
    eyes-mcp
    # or
    python -m openeyes.mcp.server

All side-effecting tools default to dry_run=true. Set dry_run=false to execute.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from openeyes.agent.errors import INPUT_UNAVAILABLE, INPUT_UNCONFIRMED
from openeyes.backends import browser as browser_api
from openeyes.backends import cdp as browser_backend
from openeyes.core.actuator import click_xy, send_hotkey, type_text
from openeyes.core.capture import capture_screen, capture_window
from openeyes.core.hints import assign_hints
from openeyes.core.safety import is_foreground_window, validate_text_entry
from openeyes.core.selector import detect_elements, find_elements
from openeyes.core.trust import authorize_action
from openeyes.core.windows import find_window

server = Server("openeyes")


def _to_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _browser_protocol(arguments: dict) -> str:
    """Read the browser wire protocol without changing the CDP default."""
    return str(arguments.get("protocol", "cdp")).strip().lower()


def _browser_backend(arguments: dict):
    """Return the selected browser backend.

    Keep the module-level CDP alias for compatibility with existing tests and
    integrations that monkeypatch it; only an explicit ``protocol=bidi``
    selects Firefox Remote Agent.
    """
    protocol = _browser_protocol(arguments)
    if protocol == "cdp":
        return browser_backend
    return browser_api.backend_for(protocol)


def _browser_connection_options(arguments: dict) -> dict[str, str]:
    """Pass a forwarded Firefox Host header without changing CDP calls."""
    if _browser_protocol(arguments) == "bidi":
        host_header = arguments.get("host_header")
        if host_header:
            return {"host_header": str(host_header)}
    return {}


def _close_browser_connection(protocol: str, conn: Any) -> None:
    """End a BiDi session while leaving the user's browser process alive."""
    if protocol == "bidi" and conn is not None:
        close = getattr(conn, "close", None)
        if close:
            close()

def _load_detections(arguments: dict) -> tuple[Any, str | None]:
    """Read screen-parsing detections from a file path or inline JSON.

    Returns ``(payload, error)``; ``error`` is None on success.
    """
    path = arguments.get("detections_path")
    if path:
        try:
            return json.loads(Path(path).read_text(encoding="utf-8-sig")), None
        except OSError as exc:
            return None, f"cannot read detections file {path!r}: {exc}"
        except json.JSONDecodeError as exc:
            return None, f"invalid detection JSON in {path!r}: {exc}"
    inline = arguments.get("detections")
    if inline:
        try:
            return json.loads(inline), None
        except json.JSONDecodeError as exc:
            return None, f"invalid inline detection JSON: {exc}"
    return None, "need detections_path or detections"


def _match_elements(hwnd: int, selector: dict) -> list:
    """Elements of a window matching a selector dict.

    A selector may carry ``automation_id`` (the stable anchor), plus
    ``name_contains`` / ``control_type`` / ``regex``.
    """
    if not selector:
        return []
    elems = detect_elements(hwnd, restore=True)
    return find_elements(
        elems,
        automation_id=selector.get("automation_id"),
        name_contains=selector.get("name_contains"),
        control_type=selector.get("control_type"),
        regex=selector.get("regex"),
    )


def _live_action_guard(hwnd: int, target: Any):
    """Re-resolve a target and re-run the trust gate on the live UIA tree."""
    from openeyes.core.selector import selector_guard

    def verify_live(wrapper: Any) -> dict[str, Any]:
        checked = selector_guard(hwnd, target, live=wrapper)
        if not checked.get("ok"):
            return checked
        observed = "\n".join(
            (element.name or "").strip()
            for element in checked["elements"]
            if (element.name or "").strip()
        )
        decision = authorize_action(
            action="click",
            target=checked["target"].name,
            context=observed,
        )
        checked["trust"] = decision.to_dict()
        if decision.blocked or decision.needs_approval:
            checked.update(
                ok=False,
                error_code="TRUST_BLOCKED",
                error=("the fresh trust gate refused this click: "
                       + "; ".join(decision.reasons)),
            )
        return checked

    return verify_live


def _focus_budget(arguments: dict) -> Any:
    """The disturbance budget for one tool call.

    ``budget`` counts how many times this call may drive the user's
    pointer. It defaults to zero, so a host that says nothing about the
    desktop gets the semantic rungs only: a click that needs the pointer
    fails with a structured error instead of taking it quietly.
    """
    from openeyes.agent.profile import FocusBudget

    try:
        return FocusBudget(int(arguments.get("budget", 0)))
    except (TypeError, ValueError):
        return FocusBudget(0)


def _observe(hwnd: int, expect: dict) -> dict:
    """Read the live state an expectation talks about.

    Returns ``{"satisfied": bool, "detail": str, "evidence": {...}}``. The
    evidence names what was actually seen, so a miss can be explained
    instead of merely reported.
    """
    if not isinstance(expect, dict) or not expect:
        return {"satisfied": False,
                "detail": "empty expectation: it needs element_appears, "
                          "element_vanishes or label_matches",
                "evidence": {}}

    appears = expect.get("element_appears")
    vanishes = expect.get("element_vanishes")
    label = expect.get("label_matches")

    if appears:
        hits = _match_elements(hwnd, appears)
        return {
            "satisfied": bool(hits),
            "detail": ("element appeared" if hits else
                       "element did not appear"),
            "evidence": {"selector": appears,
                         "names": [e.name for e in hits[:5]]},
        }

    if vanishes:
        hits = _match_elements(hwnd, vanishes)
        return {
            "satisfied": not hits,
            "detail": ("element vanished" if not hits else
                       "element is still there"),
            "evidence": {"selector": vanishes,
                         "names": [e.name for e in hits[:5]]},
        }

    if label:
        selector = {k: v for k, v in label.items() if k != "regex"}
        pattern = label.get("regex")
        hits = _match_elements(hwnd, selector)
        names = [e.name or "" for e in hits]
        matched = [n for n in names
                   if pattern is None or re.search(pattern, n, re.IGNORECASE)]
        return {
            "satisfied": bool(matched),
            "detail": ("label matched" if matched else
                       "label did not match"),
            "evidence": {"selector": selector, "regex": pattern,
                         "names": names[:5], "matched": matched[:5]},
        }

    return {"satisfied": False,
            "detail": "expectation needs element_appears, element_vanishes "
                      "or label_matches",
            "evidence": {}}


def _list_tools_decorator():
    """Keep the old decorator API working while mcp 2.x uses registrations."""
    decorator = getattr(server, "list_tools", None)
    return decorator() if decorator is not None else (lambda fn: fn)


def _call_tool_decorator():
    """Keep the old decorator API working while mcp 2.x uses registrations."""
    decorator = getattr(server, "call_tool", None)
    return decorator() if decorator is not None else (lambda fn: fn)


@_list_tools_decorator()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="list_windows",
            description="List all visible top-level windows. "
                        "Optional filters: title_contains / class_name / regex.",
            inputSchema={
                "type": "object",
                "properties": {
                    "title_contains": {"type": "string"},
                    "class_name": {"type": "string"},
                    "regex": {"type": "string"},
                },
            },
        ),
        Tool(
            name="capture_window",
            description="Capture a window (or the full screen if hwnd=0) to PNG.",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer", "default": 0},
                    "out": {"type": "string", "description": "output PNG path"},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["out"],
            },
        ),
        Tool(
            name="detect_elements",
            description="Enumerate interactive elements in a window via the platform "
                        "accessibility tree. Returns AI-friendly JSON with bbox/center.",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer"},
                    "restore": {"type": "boolean", "default": False,
                                "description": "call ShowWindow(SW_RESTORE) first (UWP)"},
                    "depth": {"type": "integer", "default": 30},
                    "name_contains": {"type": "string"},
                    "control_type": {"type": "string"},
                    "regex": {"type": "string"},
                    "max_results": {"type": "integer", "default": 200},
                },
                "required": ["hwnd"],
            },
        ),
        Tool(
            name="click",
            description="Click by coordinates OR by element selector. "
                        "Default dry_run=true (returns target without clicking).",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer"},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "name_contains": {"type": "string"},
                    "control_type": {"type": "string"},
                    "regex": {"type": "string"},
                    "button": {"type": "string", "enum": ["left", "right", "middle"],
                               "default": "left"},
                    "double": {"type": "boolean", "default": False},
                    "method": {"type": "string",
                               "enum": ["auto", "invoke", "message", "pixel",
                                        "foreground"],
                               "default": "auto",
                               "description": "how the click is delivered: "
                                              "auto walks invoke -> message -> "
                                              "pixel and stops at the first rung "
                                              "that works; pixel/foreground ask "
                                              "for the pointer out loud"},
                    "budget": {"type": "integer", "default": 0,
                               "description": "how many times this call may "
                                              "drive the user's pointer (0 = "
                                              "never, the default). Semantic "
                                              "rungs are free; only the pixel "
                                              "rung is paid for"},
                    "dry_run": {"type": "boolean", "default": True},
                },
            },
        ),
        Tool(
            name="grid",
            description="Click the center of a Vimium-style grid cell on the window.",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer"},
                    "row": {"type": "integer", "minimum": 1},
                    "col": {"type": "integer", "minimum": 1},
                    "rows": {"type": "integer", "default": 3},
                    "cols": {"type": "integer", "default": 3},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["hwnd", "row", "col"],
            },
        ),
        Tool(
            name="hotkey",
            description="Press a hotkey chord, e.g. 'ctrl+a' or 'alt+F4'.",
            inputSchema={
                "type": "object",
                "properties": {
                    "combo": {"type": "string"},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["combo"],
            },
        ),
        Tool(
            name="type_text",
            description="Type a literal string verbatim. Characters are sent as "
                        "Unicode packets, so an active Chinese IME cannot swallow "
                        "a URL into pinyin composition.",
            inputSchema={
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "interval": {"type": "number", "default": 0.0},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["text"],
            },
        ),        Tool(
            name="browser_launch",
            description="Launch a dedicated Edge with --remote-debugging-port=PORT. "
                        "Returns {port, pid, profile_dir}. Reuse --profile-dir to "
                        "keep cookies across scripts.",
            inputSchema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "default": "about:blank"},
                    "port": {"type": "integer", "default": 9222},
                    "profile_dir": {"type": "string",
                        "description": "reuse a temp profile dir to keep cookies"},
                    "seed": {"type": "boolean", "default": True},
                    "headless": {"type": "boolean", "default": False},
                    "dry_run": {"type": "boolean", "default": True},
                    "backend": {"type": "string", "enum": ["edge", "lightpanda"],
                        "default": "edge",
                        "description": "edge = persistent cookies (default); lightpanda = WSL2+Docker, ~123 MB RAM, no persistent profile."},
                },
            },
        ),
        Tool(
            name="browser_tabs",
            description="List browser page targets on the configured port. "
                        "Use protocol=bidi for Firefox Remote Agent.",
            inputSchema={
                "type": "object",
                "properties": {
                    "port": {"type": "integer", "default": 9222},
                    "protocol": {"type": "string", "enum": ["cdp", "bidi"],
                                 "default": "cdp"},
                    "host_header": {"type": "string",
                                    "description": "BiDi Host header; use localhost:9222 through SSH forwarding"},
                },
            },
        ),
        Tool(
            name="browser_scan",
            description="DOM probe the active page; returns interactive elements "
                        "with Vimium-style letter hints. Each entry carries "
                        "backend/control_type/name/bbox/center/hint. Use "
                        "protocol=bidi for Firefox Remote Agent.",
            inputSchema={
                "type": "object",
                "properties": {
                    "port": {"type": "integer", "default": 9222},
                    "protocol": {"type": "string", "enum": ["cdp", "bidi"],
                                 "default": "cdp"},
                    "host_header": {"type": "string",
                                    "description": "BiDi Host header; use localhost:9222 through SSH forwarding"},
                    "url": {"type": "string",
                            "description": "navigate first (default: skip)"},
                    "url_contains": {"type": "string"},
                    "name_contains": {"type": "string"},
                    "control_type": {"type": "string"},
                    "max_results": {"type": "integer", "default": 200},
                },
            },
        ),
        Tool(
            name="browser_click",
            description="Click a single element resolved by --hint, --idx, or "
                        "--name-contains. Default dry_run=true; set go=true to "
                        "actually click.",
            inputSchema={
                "type": "object",
                "properties": {
                    "port": {"type": "integer", "default": 9222},
                    "protocol": {"type": "string", "enum": ["cdp", "bidi"],
                                 "default": "cdp"},
                    "host_header": {"type": "string",
                                    "description": "BiDi Host header; use localhost:9222 through SSH forwarding"},
                    "hint": {"type": "string",
                             "description": "Vimium-style letter (a, s, aa, ..)"},
                    "idx": {"type": "integer"},
                    "name_contains": {"type": "string"},
                    "control_type": {"type": "string"},
                    "url_contains": {"type": "string"},
                    "go": {"type": "boolean", "default": False},

                },
            },
        ),
        Tool(
            name="browser_type",
            description="Type text into a focused/input element. Optionally "
                        "pass --hint / --idx / --name-contains to focus a "
                        "specific element first. press_enter=true submits.",
            inputSchema={
                "type": "object",
                "properties": {
                    "port": {"type": "integer", "default": 9222},
                    "protocol": {"type": "string", "enum": ["cdp", "bidi"],
                                 "default": "cdp"},
                    "host_header": {"type": "string",
                                    "description": "BiDi Host header; use localhost:9222 through SSH forwarding"},
                    "text": {"type": "string"},
                    "hint": {"type": "string"},
                    "idx": {"type": "integer"},
                    "name_contains": {"type": "string"},
                    "control_type": {"type": "string"},
                    "source_text": {
                        "type": "string",
                        "description": "user text that authorizes text",
                    },
                    "url_contains": {"type": "string"},
                    "press_enter": {"type": "boolean", "default": False},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["text"],
            },
        ),
        Tool(
            name="browser_exec",
            description="Run page JavaScript and return its value. The "
                        "code-first escape hatch: pass code (or code_file) "
                        "and the page runs it, so a loop, a condition or an "
                        "unmodelled widget is still expressible. Default "
                        "dry_run=true; set go=true to run it, and dry_run=true "
                        "forces a dry run even when go is true.",
            inputSchema={
                "type": "object",
                "properties": {
                    "port": {"type": "integer", "default": 9222},
                    "protocol": {"type": "string", "enum": ["cdp", "bidi"],
                                 "default": "cdp"},
                    "host_header": {"type": "string",
                                    "description": "BiDi Host header; use localhost:9222 through SSH forwarding"},
                    "code": {"type": "string",
                              "description": "JavaScript to run in the page"},
                    "code_file": {"type": "string",
                                 "description": "read the JavaScript from a file"},
                    "url_contains": {"type": "string"},
                    "await_promise": {"type": "boolean", "default": False},
                    "timeout": {"type": "number", "default": 20.0},
                    "go": {"type": "boolean", "default": False},
                    "dry_run": {"type": "boolean", "default": True},
                },
            },
        ),
        Tool(
            name="browser_shot",
            description="Capture the page viewport as PNG. Pass "
                        "--url-contains to scope capture to one page target.",
            inputSchema={
                "type": "object",
                "properties": {
                    "port": {"type": "integer", "default": 9222},
                    "protocol": {"type": "string", "enum": ["cdp", "bidi"],
                                 "default": "cdp"},
                    "host_header": {"type": "string",
                                    "description": "BiDi Host header; use localhost:9222 through SSH forwarding"},
                    "out": {"type": "string"},
                    "url_contains": {"type": "string"},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["out"],
            },
        ),
        Tool(
            name="resolve_elements",
            description="Walk the structured-first backend chain (uia -> cdp -> vision) "
                        "and return the first non-empty element set, which tier answered, "
                        "and why the earlier tiers fell through. Read-only.",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer",
                             "description": "native window handle; enables the uia tier"},
                    "port": {"type": "integer", "default": 9222,
                             "description": "CDP port; 0 skips the cdp tier"},
                    "url_contains": {"type": "string"},
                    "detections_path": {"type": "string",
                                        "description": "screen-parsing detection JSON; enables the vision tier"},
                    "origin_x": {"type": "integer", "default": 0,
                                 "description": "window top-left inside the image, X; subtracted to reach window-relative coords"},
                    "origin_y": {"type": "integer", "default": 0,
                                 "description": "window top-left inside the image, Y; subtracted to reach window-relative coords"},
                    "max_results": {"type": "integer", "default": 200},
                },
            },
        ),
        Tool(
            name="vision_detect",
            description="Parse screen-parsing detections (OmniParser v2 compatible) into "
                        "AI-friendly elements with bbox/center. Read-only; no model runs "
                        "on this host.",
            inputSchema={
                "type": "object",
                "properties": {
                    "detections_path": {"type": "string",
                                        "description": "path to a detection JSON file"},
                    "detections": {"type": "string",
                                   "description": "inline detection JSON (used when detections_path is absent)"},
                    "origin_x": {"type": "integer", "default": 0,
                                 "description": "window top-left inside the image, X; subtracted to reach window-relative coords"},
                    "origin_y": {"type": "integer", "default": 0,
                                 "description": "window top-left inside the image, Y; subtracted to reach window-relative coords"},
                    "score": {"type": "number", "default": 0.9},
                    "max_results": {"type": "integer", "default": 200},
                },
            },
        ),
        Tool(
            name="app_ensure",
            description="Ensure an app is alive and usable, then prove it. "
                        "Reports whether the app is running, window-gone or not "
                        "running; restores a hidden window without stealing focus, "
                        "or launches it (exe / Store AUMID) and waits until it is "
                        "actually usable. ok is true only when usability was "
                        "observed, not merely when a launch was issued.",
            inputSchema={
                "type": "object",
                "properties": {
                    "title_contains": {"type": "string",
                                        "description": "substring of the window title"},
                    "class_name": {"type": "string"},
                    "process_name": {"type": "string",
                                       "description": "process name, with or without .exe"},
                    "exe": {"type": "string",
                            "description": "executable to start when the app is gone"},
                    "aumid": {"type": "string",
                            "description": "Store app id, e.g. Family!App"},
                    "timeout": {"type": "number", "default": 30.0},
                    "dry_run": {"type": "boolean", "default": True},
                },
            },
        ),
        Tool(
            name="click_by_id",
            description="Click an element addressed by its stable automation_id. "
                        "Use this instead of click-by-name when the visible label "
                        "changes (a live countdown, a spinner): the automation id "
                        "is the anchor that does not move. Prefers the UIA Invoke "
                        "pattern, so it needs no pixel maths, does not move the "
                        "user's cursor and does not steal focus. "
                        "Default dry_run=true (resolves the target, clicks nothing).",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer"},
                    "automation_id": {"type": "string"},
                    "control_type": {"type": "string"},
                    "method": {"type": "string",
                               "enum": ["auto", "invoke", "message", "pixel",
                                        "foreground"],
                               "default": "auto",
                               "description": "auto tries Invoke first, then a "
                                              "window message, then a pixel "
                                              "click paid for from budget"},
                    "budget": {"type": "integer", "default": 0,
                               "description": "how many times this call may "
                                              "drive the user's pointer (0 = "
                                              "never, the default)"},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["hwnd", "automation_id"],
            },
        ),
        Tool(
            name="act_and_verify",
            description="Act, then prove the act worked. Runs an action and "
                        "reports ok=true ONLY when the expected state was "
                        "observed - never merely because the action was "
                        "delivered. The expectation is read from the live "
                        "accessibility tree (an element that must appear or "
                        "vanish, or a control whose label must match), so a "
                        "click that changed nothing is a miss, not a success.",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer"},
                    "automation_id": {"type": "string",
                                      "description": "the element to act on"},
                    "control_type": {"type": "string"},
                    "name_regex": {"type": "string",
                                   "description": "fallback selector when the "
                                                  "automation_id is absent"},
                    "method": {"type": "string", "enum": ["auto", "invoke", "pixel"],
                               "default": "auto"},
                    "expect": {
                        "type": "object",
                        "description": "the state to observe after the action",
                        "properties": {
                            "element_appears": {
                                "type": "object",
                                "description": "an element that must exist afterwards",
                                "properties": {
                                    "automation_id": {"type": "string"},
                                    "name_contains": {"type": "string"},
                                    "control_type": {"type": "string"},
                                },
                            },
                            "element_vanishes": {
                                "type": "object",
                                "description": "an element that must be gone afterwards",
                                "properties": {
                                    "automation_id": {"type": "string"},
                                    "name_contains": {"type": "string"},
                                    "control_type": {"type": "string"},
                                },
                            },
                            "label_matches": {
                                "type": "object",
                                "description": "a control whose visible label must "
                                               "match this regex afterwards",
                                "properties": {
                                    "automation_id": {"type": "string"},
                                    "name_contains": {"type": "string"},
                                    "regex": {"type": "string"},
                                },
                            },
                        },
                    },
                    "budget": {"type": "integer", "default": 0,
                               "description": "how many times a retry may "
                                              "drive the user's pointer (0 = "
                                              "never, the default). Retries "
                                              "stay on the semantic rungs "
                                              "unless this allows more"},
                    "retries": {"type": "integer", "default": 3},
                    "timeout": {"type": "number", "default": 5.0},
                    "interval": {"type": "number", "default": 0.2},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["hwnd", "expect"],
            },
        ),
        Tool(
            name="native_surfaces",
            description="Report the native ways an application can be driven: "
                        "a command line it ships, a URL scheme it registers, a "
                        "registered executable, or a Store AUMID. These are "
                        "cheaper and more deterministic than driving the "
                        "window, so look here before clicking. Read-only.",
            inputSchema={
                "type": "object",
                "properties": {
                    "app": {"type": "string",
                            "description": "the application display name"},
                    "cli_names": {"type": "array", "items": {"type": "string"},
                                  "description": "CLI names to look for"},
                    "schemes": {"type": "array", "items": {"type": "string"},
                                "description": "URL schemes to look for"},
                    "exe_names": {"type": "array", "items": {"type": "string"},
                                  "description": "App Paths entries to look for"},
                },
                "required": ["app"],
            },
        ),
        Tool(
            name="anchor_probe",
            description="Judge several OpenCV template anchors against ONE "
                        "window frame. Read-only, no clicking. Returns "
                        "matched / ambiguous / missing / unreadable, a "
                        "per-anchor state map and the frame sha256, so a "
                        "running-vs-idle decision comes from one capture "
                        "instead of N racing ones. A minimized window "
                        "returns WINDOW_MINIMIZED instead of an all-missing "
                        "verdict.",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer"},
                    "names": {"type": "array", "items": {"type": "string"},
                              "description": "anchor names stored in the app profile"},
                    "app": {"type": "string"},
                    "store": {"type": "string",
                              "description": "anchor store root (default ~/.codex-home/anchors)"},
                    "threshold": {"type": "number", "default": 0.8},
                    "scale_product": {"type": "number",
                                      "description": "render scale of the capture; omit to infer from window DPI"},
                    "color_theme": {"type": "string", "enum": ["light", "dark"]},
                    "roi_pad": {"type": "integer",
                                "description": "search only the stored rect plus this pad; "
                                               "~20x faster, assumes the control has not moved"}
                },
                "required": ["hwnd", "names"]
            },
        ),
        Tool(
            name="anchor_wait",
            description="Poll anchor_probe until every named anchor is "
                        "present (until=present, the default) or all are "
                        "gone (until=absent). Read-only; it never resends a "
                        "task. Timeout is a verdict (ANCHOR_TIMEOUT), not "
                        "an exception. Ambiguous counts as visible. With "
                        "roi_pad the receipt carries a rolled-up roi line "
                        "(pad / applied / widened / reasons) beside last, on "
                        "a timeout too, so a failed poll says whether its "
                        "search area was narrowed.",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer"},
                    "names": {"type": "array", "items": {"type": "string"}},
                    "until": {"type": "string", "enum": ["present", "absent"],
                              "default": "present"},
                    "timeout": {"type": "number", "default": 60.0},
                    "interval": {"type": "number", "default": 0.5},
                    "app": {"type": "string"},
                    "store": {"type": "string"},
                    "threshold": {"type": "number", "default": 0.8},
                    "scale_product": {"type": "number"},
                    "color_theme": {"type": "string", "enum": ["light", "dark"]},
                    "roi_pad": {"type": "integer",
                                "description": "narrow each poll to the stored rect "
                                               "plus this pad; the receipt then "
                                               "carries roi, and names that could "
                                               "not be narrowed are counted in "
                                               "roi.reasons"}
                },
                "required": ["hwnd", "names"]
            },
        ),
        Tool(
            name="scene_describe",
            description="Describe a window as text: elements with names and "
                        "coordinates plus a text digest. Use it when the "
                        "target has no usable accessibility tree (Electron / "
                        "canvas apps) or when you cannot look at a picture. "
                        "Every bbox/center is window-relative physical "
                        "pixels in the grid window.size describes, so a "
                        "center is a valid click point inside the window; "
                        "the text digest prints the window's screen origin "
                        "(@x,y), so absolute = origin + center, added once. "
                        "source=uia reads the accessibility tree only and "
                        "never runs OCR; source=ocr reads pixels only; auto "
                        "blends both. capture.verified=false means the frame "
                        "could not be proven to be this window, so its OCR "
                        "and OpenCV results were suppressed; a failed read "
                        "carries error_code and reason (INVALID_SOURCE, "
                        "INVALID_REGION, CAPTURE_FAILED, OCR_UNAVAILABLE, "
                        "UIA_EMPTY, SCENE_FILTERED_EMPTY, UNVERIFIED_FRAME). "
                        "Read-only: it never clicks or types, "
                        "and the window may sit behind other windows.",
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer"},
                    "source": {"type": "string",
                              "enum": ["auto", "uia", "ocr"],
                              "default": "auto",
                              "description": "uia = accessibility tree "
                                             "only: no OCR, no capture, no "
                                             "OpenCV shapes"},
                    "max_items": {"type": "integer", "default": 250},
                    "include_shapes": {"type": "boolean", "default": True,
                                       "description": "also report controls "
                                                      "that carry no text; needs "
                                                      "a pixel tier (auto/ocr), "
                                                      "since source=uia reads "
                                                      "no pixels"},
                },
                "required": ["hwnd"],
            },
        ),
        Tool(
            name="record_replay",
            description="Replay a recorded trajectory (JSONL) and report, per "
                        "step, whether it was verified / unverified / failed. "
                        "live=false (the default) sends no input: the actions "
                        "come back as 'planned'. live=true delivers real "
                        "keyboard and mouse input and judges each step against "
                        "the expectation recorded in the trajectory. 'sent' "
                        "only means delivered - it is not proof of effect, and "
                        "a step with no recorded expectation stays "
                        "'unverified'. Failed steps keep their reason and "
                        "error in actions[] and in failed_steps[], together "
                        "with the step's 'activation' receipt (null when no "
                        "activation was attempted) and its 'sent' flag: "
                        "'sent' true means the input was delivered even "
                        "though the effect was never observed, 'sent' false "
                        "means it never left the process at all. "
                        "A step that delivered is never sent to the "
                        "desktop twice - only a step that never delivered "
                        "falls back to the next rung of the strategy "
                        "ladder, so a submit button cannot be clicked "
                        "twice. "
                        "summary.delivered / "
                        "not_delivered count actions by that same 'sent' "
                        "flag, and summary.refused_activation counts steps "
                        "whose window refused focus - those were never sent "
                        "at all, which 'failed' alone cannot distinguish. A "
                        "dry run reports delivered/not_delivered as null, "
                        "not 0: nothing was attempted.",
            inputSchema={
                "type": "object",
                "properties": {
                    "trajectory_path": {
                        "type": "string",
                        "description": "path to a trajectory.jsonl "
                                       "(header + one step per line)",
                    },
                    "live": {
                        "type": "boolean",
                        "default": False,
                        "description": "false = plan only and send nothing; "
                                       "true = send real input and verify",
                    },
                    "activate": {
                        "type": "boolean",
                        "default": False,
                        "description": "live only: bring each step's window "
                                       "to the foreground before delivering. "
                                       "Real input lands on whatever is in "
                                       "front, so without it a background "
                                       "target fails. Steals focus. Ignored "
                                       "when live=false: a dry run never "
                                       "moves a window.",
                    },
                    "retries": {"type": "integer", "default": 2,
                                "description": "attempts per step when the "
                                               "expectation is judged"},
                    "timeout": {"type": "number", "default": 2.0,
                                "description": "seconds to wait for the "
                                               "expectation to hold"},
                    "interval": {"type": "number", "default": 0.1,
                                 "description": "seconds between probes"},
                },
                "required": ["trajectory_path"],
            },
        ),

    ]


@_call_tool_decorator()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    try:
        if name == "list_windows":
            wins = find_window(
                title_contains=arguments.get("title_contains"),
                class_name=arguments.get("class_name"),
                regex=arguments.get("regex"),
            )
            payload = [w.to_dict() for w in wins]
            return [TextContent(type="text", text=_to_json(payload))]

        if name == "capture_window":
            hwnd = arguments.get("hwnd", 0)
            out = arguments["out"]
            dry_run = arguments.get("dry_run", True)
            if dry_run:
                return [TextContent(type="text", text=_to_json({
                    "captured": False,
                    "dry_run": True,
                    "path": out,
                    "window": hwnd,
                }))]
            img = capture_window(hwnd) if hwnd else capture_screen()
            img.save(out, "PNG")
            return [TextContent(type="text", text=_to_json(
                {"captured": True, "dry_run": False, "path": out,
                 "window": hwnd, "size": list(img.size)}))]

        if name == "detect_elements":
            hwnd = arguments["hwnd"]
            elems = detect_elements(
                hwnd,
                restore=arguments.get("restore", False),
                max_depth=arguments.get("depth", 30),
            )
            elems = find_elements(
                elems,
                name_contains=arguments.get("name_contains"),
                control_type=arguments.get("control_type"),
                regex=arguments.get("regex"),
            )
            elems = elems[: arguments.get("max_results", 200)]
            return [TextContent(type="text", text=_to_json(
                [e.to_dict() for e in elems]))]

        if name == "click":
            from openeyes.core.selector import click_element

            dry_run = arguments.get("dry_run", True)
            budget = _focus_budget(arguments)
            if arguments.get("x") is not None and arguments.get("y") is not None:
                # Coordinates are an explicit physical request: the caller
                # named the pixel, so there is no silent escalation to gate.
                cx, cy = arguments["x"], arguments["y"]
                if not dry_run:
                    guard_hwnd = arguments.get("hwnd")
                    if guard_hwnd and not is_foreground_window(guard_hwnd):
                        return [TextContent(type="text", text=_to_json({
                            "error": "focus guard: target window is not foreground",
                            "hwnd": guard_hwnd,
                            "tool": name,
                        }))]
                    guard_hwnd = arguments.get("hwnd")
                    if guard_hwnd:
                        try:
                            seen = detect_elements(guard_hwnd, restore=False)
                        except Exception as exc:
                            return [TextContent(type="text", text=_to_json({
                                "clicked": False,
                                "error": (
                                    f"could not inspect hwnd={guard_hwnd}: "
                                    f"{exc}"),
                                "error_code": "OBSERVATION_UNAVAILABLE",
                                "tool": name,
                            }))]
                        if not seen:
                            return [TextContent(type="text", text=_to_json({
                                "clicked": False,
                                "error": (
                                    f"the live UIA tree is empty for "
                                    f"hwnd={guard_hwnd}"),
                                "error_code": "OBSERVATION_UNAVAILABLE",
                                "tool": name,
                            }))]
                        observed = "\n".join(
                            (el.name or "").strip() for el in seen
                            if (el.name or "").strip()
                        )
                        decision = authorize_action(
                            action="click", target="", context=observed,
                        )
                        if decision.blocked or decision.needs_approval:
                            return [TextContent(type="text", text=_to_json({
                                "error": ("the trust gate refused this "
                                          "click: "
                                          + "; ".join(decision.reasons)),
                                "error_code": "TRUST_BLOCKED",
                                "tool": name,
                                "trust": decision.to_dict(),
                            }))]
                    from openeyes.agent.lease import InteractionLease
                    lease = InteractionLease()
                    if not lease.acquire():
                        return [TextContent(type="text", text=_to_json({
                            "clicked": False,
                            "error": "another agent holds the input lease",
                            "error_code": "LEASE_TIMEOUT",
                            "tool": name,
                        }))]
                    guard_error = {}

                    def before_press():
                        if not guard_hwnd:
                            return True
                        if not is_foreground_window(guard_hwnd):
                            guard_error.update(
                                error_code="BACKGROUND_UNAVAILABLE",
                                error=(
                                    "target lost foreground before button press"),
                            )
                            return False
                        from openeyes.backends.uia import _point_owned_by_window
                        if not _point_owned_by_window(guard_hwnd, cx, cy):
                            guard_error.update(
                                error_code="BACKGROUND_UNAVAILABLE",
                                error="click point is covered by another window",
                            )
                            return False
                        return True

                    try:
                        delivered = click_xy(
                            cx, cy, button=arguments.get("button", "left"),
                            double=arguments.get("double", False),
                            before_press=before_press,
                        )
                    except Exception as exc:
                        return [TextContent(type="text", text=_to_json({
                            "clicked": False,
                            "error": (
                                "click delivery raised after an attempt: "
                                f"{exc}"
                            ),
                            "error_code": INPUT_UNCONFIRMED,
                            "tool": name,
                        }))]
                    finally:
                        lease.release()
                    if delivered is False:
                        return [TextContent(type="text", text=_to_json({
                            "clicked": False,
                            "error": guard_error.get("error") or (
                                f"pointer did not land at ({cx}, {cy}); "
                                "no button event was sent"),
                            "error_code": guard_error.get(
                                "error_code", INPUT_UNAVAILABLE),
                            "tool": name,
                        }))]
                return [TextContent(type="text", text=_to_json({
                    "clicked": not dry_run,
                    "center": {"x": cx, "y": cy},
                    "target": None,
                }))]

            hwnd = arguments.get("hwnd")
            if not hwnd:
                return [TextContent(type="text", text=_to_json(
                    {"error": "need x/y or hwnd"}))]
            if not any(arguments.get(key) for key in
                       ("name_contains", "control_type", "regex")):
                # No selector used to mean "the first element", which is
                # a click nobody asked for. Fail closed instead.
                return [TextContent(type="text", text=_to_json({
                    "error": ("need x/y, or hwnd plus a selector "
                              "(name_contains / control_type / regex)"),
                    "tool": name,
                }))]

            try:
                seen = detect_elements(hwnd, restore=False)
            except Exception as exc:
                return [TextContent(type="text", text=_to_json({
                    "clicked": False,
                    "error": f"could not read hwnd={hwnd}: {exc}",
                    "error_code": "OBSERVATION_UNAVAILABLE",
                    "tool": name,
                }))]
            picked = find_elements(
                seen,
                name_contains=arguments.get("name_contains"),
                control_type=arguments.get("control_type"),
                regex=arguments.get("regex"),
            )
            if len(picked) != 1:
                return [TextContent(type="text", text=_to_json({
                    "clicked": False,
                    "error": (
                        "selector must match exactly one element "
                        f"(matches={len(picked)})"),
                    "error_code": "TARGET_CHANGED",
                    "tool": name,
                }))]
            target = picked[0]

            verify_live = _live_action_guard(hwnd, target)

            # The trust gate is repeated against the same fresh observation
            # that proves the selector still names the original control.
            if not dry_run:
                observed = "\n".join(
                    (el.name or "").strip() for el in seen
                    if (el.name or "").strip()
                )
                decision = authorize_action(
                    action="click", target=target.name, context=observed,
                )
                if decision.blocked or decision.needs_approval:
                    return [TextContent(type="text", text=_to_json({
                        "error": ("the trust gate refused this click: "
                                  + "; ".join(decision.reasons)),
                        "error_code": "TRUST_BLOCKED",
                        "tool": name,
                        "trust": decision.to_dict(),
                    }))]

            # A selector goes through the same ladder as click_by_id:
            # invoke first, then message, then a pixel click paid for from
            # the budget. The hit test is left to the backend so there is
            # one resolver, not two.
            report = click_element(
                hwnd,
                name_contains=arguments.get("name_contains"),
                control_type=arguments.get("control_type"),
                name_regex=arguments.get("regex"),
                method=arguments.get("method", "auto"),
                dry_run=dry_run,
                budget=budget,
                button=arguments.get("button", "left"),
                double=arguments.get("double", False),
                expected=target,
                verify=verify_live,
            )
            return [TextContent(type="text", text=_to_json({
                "clicked": bool(report.get("ok")) and not dry_run,
                # Preserve the historical MCP center (absolute screen pixels)
                # while exposing the fresh window-relative click point.
                "center": report.get("screen_point") or report.get("center"),
                "local_center": report.get("local_center"),
                "screen_point": report.get("screen_point"),
                "target": {
                    "name": report.get("name"),
                    "automation_id": report.get("automation_id"),
                    "control_type": report.get("control_type"),
                },
                "method": report.get("method"),
                "physical_input": report.get("physical_input"),
                "focus_stolen": report.get("focus_stolen"),
                "error": report.get("error"),
                "error_code": report.get("error_code"),
                "trust": report.get("trust"),
            }))]

        if name == "native_surfaces":
            from openeyes.core.native import discover
            app = arguments.get("app")
            if not app:
                return [TextContent(type="text", text=_to_json(
                    {"error": "need app", "tool": name}))]
            try:
                report = discover(
                    app,
                    cli_names=arguments.get("cli_names") or None,
                    schemes=arguments.get("schemes") or None,
                    exe_names=arguments.get("exe_names") or None,
                )
            except Exception as exc:
                return [TextContent(type="text", text=_to_json(
                    {"error": str(exc), "tool": name, "app": app}))]
            return [TextContent(type="text", text=_to_json(report.to_dict()))]

        if name == "click_by_id":
            from openeyes.core.selector import click_element
            hwnd = arguments["hwnd"]
            automation_id = str(arguments.get("automation_id") or "").strip()
            if not automation_id:
                return [TextContent(type="text", text=_to_json({
                    "ok": False,
                    "error": "automation_id must not be empty",
                    "error_code": "TARGET_CHANGED",
                    "tool": name,
                }))]
            try:
                seen = detect_elements(hwnd, restore=False)
            except Exception as exc:
                return [TextContent(type="text", text=_to_json({
                    "ok": False,
                    "error": f"could not read hwnd={hwnd}: {exc}",
                    "error_code": "OBSERVATION_UNAVAILABLE",
                    "tool": name,
                }))]
            matches = find_elements(
                seen,
                automation_id=automation_id,
                control_type=arguments.get("control_type"),
            )
            if len(matches) != 1:
                return [TextContent(type="text", text=_to_json({
                    "ok": False,
                    "error": (
                        "automation_id must match exactly one element "
                        f"(matches={len(matches)})"),
                    "error_code": "TARGET_CHANGED",
                    "tool": name,
                }))]
            target = matches[0]
            dry_run = arguments.get("dry_run", True)
            report = click_element(
                hwnd,
                automation_id=automation_id,
                control_type=arguments.get("control_type"),
                method=arguments.get("method", "auto"),
                dry_run=dry_run,
                budget=_focus_budget(arguments),
                expected=target,
                verify=None if dry_run else _live_action_guard(hwnd, target),
            )
            return [TextContent(type="text", text=_to_json(report))]

        if name == "act_and_verify":
            from openeyes.core.selector import click_element
            from openeyes.core.verify import act_until

            hwnd = arguments["hwnd"]
            expect = arguments.get("expect") or {}
            dry_run = arguments.get("dry_run", True)
            method = arguments.get("method", "auto")
            automation_id = arguments.get("automation_id")
            control_type = arguments.get("control_type")
            name_regex = arguments.get("name_regex")

            valid_expectation = isinstance(expect, dict) and any(
                expect.get(key) for key in (
                    "element_appears", "element_vanishes", "label_matches"
                )
            )
            if not valid_expectation:
                observed = _observe(hwnd, expect)
                return [TextContent(type="text", text=_to_json({
                    "ok": False,
                    "dry_run": dry_run,
                    "attempts": 0,
                    "result": None,
                    "error": observed["detail"],
                    "observed": observed,
                }))]
            if not automation_id and not name_regex:
                return [TextContent(type="text", text=_to_json({
                    "ok": False,
                    "dry_run": dry_run,
                    "attempts": 0,
                    "resolved": False,
                    "error": "need automation_id or name_regex to select the action target",
                    "error_code": "TARGET_CHANGED",
                }))]

            selector = {"control_type": control_type}
            if automation_id:
                selector["automation_id"] = automation_id
            elif name_regex:
                selector["regex"] = name_regex
            try:
                hits = _match_elements(hwnd, selector)
            except Exception as exc:
                return [TextContent(type="text", text=_to_json({
                    "ok": False,
                    "dry_run": dry_run,
                    "attempts": 0,
                    "resolved": False,
                    "error": f"could not read hwnd={hwnd}: {exc}",
                    "error_code": "OBSERVATION_UNAVAILABLE",
                }))]
            if len(hits) != 1:
                return [TextContent(type="text", text=_to_json({
                    "ok": False,
                    "dry_run": dry_run,
                    "attempts": 0,
                    "resolved": False,
                    "target": None,
                    "error": (
                        "action selector must match exactly one element "
                        f"(matches={len(hits)})"),
                    "error_code": "TARGET_CHANGED",
                }))]
            target = hits[0]
            if dry_run:
                # A dry run resolves the target and reports the plan; it must
                # not click and must not claim the action took effect.
                return [TextContent(type="text", text=_to_json({
                    "ok": False,
                    "dry_run": True,
                    "attempts": 0,
                    "target": target.to_dict(),
                    "resolved": True,
                    "expect": expect,
                    "detail": "would act, then verify the expected state",
                }))]

            state = {"method": method, "budget": _focus_budget(arguments)}
            verify_live = _live_action_guard(hwnd, target)

            def act():
                return click_element(
                    hwnd,
                    automation_id=target.automation_id or None,
                    name_regex=(name_regex if not target.automation_id else None),
                    control_type=control_type,
                    method=state["method"],
                    dry_run=False,
                    budget=state["budget"],
                    expected=target,
                    verify=verify_live,
                )

            def observe():
                return _observe(hwnd, expect)["satisfied"]

            def on_retry(attempt, _result):
                # The pixel rung drives the user's pointer. Retries climb to
                # it only when the disturbance budget pays for it; otherwise
                # they alternate the semantic rungs and never take the
                # desktop away from the person using it.
                if state["method"] != "pixel" and state["budget"].allows():
                    state["method"] = "pixel"
                else:
                    state["method"] = ("message" if state["method"] != "message"
                                       else "invoke")

            def retry_if(_attempt, result):
                return not (
                    isinstance(result, dict)
                    and result.get("error_code") == INPUT_UNCONFIRMED
                )

            outcome = act_until(act, observe,
                                retries=int(arguments.get("retries", 3)),
                                timeout=float(arguments.get("timeout", 5.0)),
                                interval=float(arguments.get("interval", 0.2)),
                                on_retry=on_retry, retry_if=retry_if)
            observed = _observe(hwnd, expect)
            payload = {
                "ok": bool(outcome["ok"]),
                "attempts": outcome["attempts"],
                "result": outcome["result"],
                "elapsed": outcome["elapsed"],
                "error": outcome["error"],
                "observed": observed,
            }
            return [TextContent(type="text", text=_to_json(payload))]

        if name == "grid":
            import win32gui
            hwnd = arguments["hwnd"]
            row = arguments["row"]
            col = arguments["col"]
            rows = arguments.get("rows", 3)
            cols = arguments.get("cols", 3)
            dry_run = arguments.get("dry_run", True)
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            cell_w = (right - left) / cols
            cell_h = (bottom - top) / rows
            cx = int(left + (col - 0.5) * cell_w)
            cy = int(top + (row - 0.5) * cell_h)
            if not dry_run:
                click_xy(cx, cy)
            return [TextContent(type="text", text=_to_json({
                "clicked": not dry_run,
                "center": {"x": cx, "y": cy},
                "row": row, "col": col, "rows": rows, "cols": cols,
            }))]

        if name == "hotkey":
            combo = arguments["combo"]
            keys = [k.strip() for k in combo.split("+") if k.strip()]
            dry_run = arguments.get("dry_run", True)
            if dry_run:
                return [TextContent(type="text", text=_to_json({
                    "sent": False,
                    "dry_run": True,
                    "combo": combo,
                    "keys": keys,
                }))]
            send_hotkey(*keys)
            return [TextContent(type="text", text=_to_json(
                {"sent": True, "dry_run": False, "combo": combo}))]

        if name == "type_text":
            text = arguments["text"]
            interval = arguments.get("interval", 0.0)
            dry_run = arguments.get("dry_run", True)
            if dry_run:
                return [TextContent(type="text", text=_to_json({
                    "sent": False,
                    "sent_chars": 0,
                    "would_send_chars": len(text),
                    "dry_run": True,
                }))]
            decision = authorize_action(action="type_text", context=text)
            if decision.blocked or decision.needs_approval:
                return [TextContent(type="text", text=_to_json({
                    "error": ("the trust gate refused to type this text: "
                              + "; ".join(decision.reasons)),
                    "error_code": "TRUST_BLOCKED",
                    "tool": name,
                    "trust": decision.to_dict(),
                }))]
            type_text(text, interval=interval)
            return [TextContent(type="text", text=_to_json(
                {"sent": True, "sent_chars": len(text), "dry_run": False}))]

        if name == "browser_launch":
            from pathlib import Path
            dry_run = arguments.get("dry_run", True)
            port = arguments.get("port", 9222)
            url = arguments.get("url", "about:blank")
            profile_dir = arguments.get("profile_dir")
            seed = arguments.get("seed", True)
            headless = arguments.get("headless", False)
            backend = arguments.get("backend", "edge")
            if dry_run:
                return [TextContent(type="text", text=_to_json({
                    "launched": False,
                    "dry_run": True,
                    "port": port,
                    "url": url,
                    "profile_dir": profile_dir,
                    "seed": seed,
                    "headless": headless,
                    "backend": backend,
                }))]
            if backend == "lightpanda":
                from openeyes.backends import lightpanda as lp_backend
                info = lp_backend.launch_lightpanda(port=port, url=url)
                info = {**info, "launched": True, "dry_run": False}
                return [TextContent(type="text", text=_to_json(info))]
            info = browser_backend.launch_edge(
                port=port,
                url=url,
                profile_dir=(Path(profile_dir) if profile_dir else None),
                seed=seed,
                headless=headless,
            )
            info = {**info, "launched": True, "dry_run": False}
            return [TextContent(type="text", text=_to_json(info))]

        if name == "browser_tabs":
            protocol = _browser_protocol(arguments)
            backend = _browser_backend(arguments)
            try:
                tabs = backend.list_tabs(
                    arguments.get("port", 9222),
                    **_browser_connection_options(arguments),
                )
            except Exception as e:
                return [TextContent(type="text", text=_to_json(
                    {"error": str(e), "protocol": protocol}))]
            short = [{"id": t.get("id"), "title": t.get("title"),
                      "url": t.get("url"), "type": t.get("type")}
                     for t in tabs]
            return [TextContent(type="text", text=_to_json(short))]

        if name == "browser_scan":
            protocol = _browser_protocol(arguments)
            backend = _browser_backend(arguments)
            conn = None
            try:
                conn = backend.connect(
                    port=arguments.get("port", 9222),
                    url_contains=arguments.get("url_contains"),
                    **_browser_connection_options(arguments),
                )
                if arguments.get("url"):
                    conn.navigate(arguments["url"])
                    time.sleep(0.6)
                elems = backend.scan_dom(conn)
                assign_hints(elems)
                if arguments.get("name_contains"):
                    elems = [e for e in elems
                             if arguments["name_contains"].lower() in (e.name or "").lower()]
                if arguments.get("control_type"):
                    elems = [e for e in elems
                             if e.control_type == arguments["control_type"]]
                elems = elems[:arguments.get("max_results", 200)]
                return [TextContent(type="text", text=_to_json(
                    [e.to_dict() for e in elems]))]
            except Exception as e:
                return [TextContent(type="text", text=_to_json(
                    {"error": str(e), "tool": name}))]
            finally:
                _close_browser_connection(protocol, conn)

        if name == "browser_click":
            protocol = _browser_protocol(arguments)
            backend = _browser_backend(arguments)
            conn = None
            try:
                conn = backend.connect(
                    port=arguments.get("port", 9222),
                    url_contains=arguments.get("url_contains"),
                    **_browser_connection_options(arguments),
                )
                elems = backend.scan_dom(conn)
                assign_hints(elems)
                chosen = None
                if arguments.get("hint"):
                    for e in elems:
                        if e.hint and e.hint.lower() == arguments["hint"].lower():
                            chosen = e
                            break
                elif arguments.get("idx") is not None:
                    i = arguments["idx"]
                    if 0 <= i < len(elems):
                        chosen = elems[i]
                elif arguments.get("name_contains"):
                    for e in elems:
                        if arguments["name_contains"].lower() in (e.name or "").lower():
                            chosen = e
                            break
                elif arguments.get("control_type"):
                    for e in elems:
                        if e.control_type == arguments["control_type"]:
                            chosen = e
                            break
                if not chosen:
                    # A stale hint or a typo must not click the first
                    # element on the page. The CLI already fails here.
                    return [TextContent(type="text", text=_to_json(
                        {"error": "no element matched the selector",
                         "tool": name}))]
                go = arguments.get("go", False)
                if not go:
                    return [TextContent(type="text", text=_to_json({
                        "clicked": False,
                        "would_click": True,
                        "center": {"x": chosen.center.x, "y": chosen.center.y},
                        "target": chosen.to_dict(),
                    }))]
                context_fn = getattr(backend, "context_around", None)
                try:
                    context = (context_fn(conn, chosen)
                               if context_fn else {}) or {}
                except Exception:
                    context = {}
                decision = authorize_action(
                    action="click",
                    target=chosen.name,
                    context="\n".join([context.get("visible", ""),
                                       context.get("raw", "")]),
                    markup=context.get("html", ""),
                )
                if decision.blocked or decision.needs_approval:
                    return [TextContent(type="text", text=_to_json({
                        "error": ("the trust gate refused this click: "
                                  + "; ".join(decision.reasons)),
                        "error_code": "TRUST_BLOCKED",
                        "tool": name,
                        "trust": decision.to_dict(),
                    }))]
                report = backend.click_center(conn, chosen) or {}
                answer = {
                    "clicked": True,
                    "center": {"x": chosen.center.x, "y": chosen.center.y},
                    "target": chosen.to_dict(),
                }
                if report.get("method"):
                    answer["method"] = report["method"]
                if report.get("covered_by"):
                    answer["covered_by"] = report["covered_by"]
                if report.get("reason"):
                    answer["note"] = report["reason"]
                return [TextContent(type="text", text=_to_json(answer))]
            except Exception as e:
                return [TextContent(type="text", text=_to_json(
                    {"error": str(e), "tool": name}))]
            finally:
                _close_browser_connection(protocol, conn)

        if name == "browser_type":
            protocol = _browser_protocol(arguments)
            backend = _browser_backend(arguments)
            conn = None
            try:
                dry_run = arguments.get("dry_run", True)
                text = arguments["text"]
                url_contains = arguments.get("url_contains")
                press_enter = bool(arguments.get("press_enter", False))
                source_text = arguments.get("source_text")
                has_target = any(arguments.get(k) is not None for k in
                                 ("hint", "idx", "name_contains", "control_type"))
                if dry_run and not has_target:
                    target_url = None
                    if url_contains:
                        conn = backend.connect(
                            port=arguments.get("port", 9222),
                            url_contains=url_contains,
                            **_browser_connection_options(arguments),
                        )
                        target_url = conn.current_url()
                    payload = {
                        "sent": False,
                        "sent_chars": 0,
                        "would_send_chars": len(text),
                        "into": "(focused)",
                        "press_enter": press_enter,
                        "dry_run": True,
                    }
                    if url_contains:
                        payload["target_url"] = target_url
                    return [TextContent(type="text", text=_to_json(payload))]
                conn = backend.connect(
                    port=arguments.get("port", 9222),
                    url_contains=url_contains,
                    **_browser_connection_options(arguments),
                )
                target_url = conn.current_url() if url_contains else None
                chosen = None
                if has_target:
                    elems = backend.scan_dom(conn)
                    assign_hints(elems)
                    if arguments.get("hint"):
                        for e in elems:
                            if e.hint and e.hint.lower() == arguments["hint"].lower():
                                chosen = e
                                break
                    elif arguments.get("idx") is not None:
                        i = arguments["idx"]
                        if 0 <= i < len(elems):
                            chosen = elems[i]
                    elif arguments.get("name_contains"):
                        for e in elems:
                            if arguments["name_contains"].lower() in (e.name or "").lower():
                                chosen = e
                                break
                    elif arguments.get("control_type"):
                        for e in elems:
                            if e.control_type == arguments["control_type"]:
                                chosen = e
                                break
                if has_target and chosen is None:
                    return [TextContent(type="text", text=_to_json({
                        "error": "no element matched the selector",
                        "sent": False,
                        "tool": name,
                    }))]
                if not dry_run:
                    if chosen is None:
                        focused = next(
                            (e for e in backend.scan_dom(conn)
                             if e.state.focused),
                            None,
                        )
                        validate_text_entry(
                            text, focused, source_text=source_text)
                    else:
                        validate_text_entry(
                            text, chosen, source_text=source_text)
                    backend.type_text(
                        conn, text, element=chosen, press_enter=press_enter,
                    )
                return [TextContent(type="text", text=_to_json({
                    "sent": not dry_run,
                    "sent_chars": 0 if dry_run else len(text),
                    "would_send_chars": len(text) if dry_run else None,
                    "into": chosen.name if chosen else "(focused)",
                    "press_enter": press_enter,
                    "dry_run": dry_run,
                    "target": chosen.to_dict() if chosen else None,
                    **({"target_url": target_url} if url_contains else {})
                }))]
            except Exception as e:
                return [TextContent(type="text", text=_to_json(
                    {"error": str(e), "tool": name}))]
            finally:
                _close_browser_connection(protocol, conn)

        if name == "browser_exec":
            protocol = _browser_protocol(arguments)
            backend = _browser_backend(arguments)
            conn = None
            try:
                source = arguments.get("code")
                code_file = arguments.get("code_file")
                if bool(source) == bool(code_file):
                    return [TextContent(type="text", text=_to_json({
                        "error": "give exactly one of code or code_file",
                        "tool": name,
                    }))]
                if code_file:
                    path = Path(code_file)
                    if not path.is_file():
                        return [TextContent(type="text", text=_to_json({
                            "error": f"no such file: {code_file}",
                            "tool": name,
                        }))]
                    source = path.read_text(encoding="utf-8-sig")
                if not source.strip():
                    return [TextContent(type="text", text=_to_json({
                        "error": "the page JavaScript is empty",
                        "tool": name,
                    }))]
                digest = hashlib.sha1(source.encode("utf-8")).hexdigest()
                preview = " ".join(source.split())[:200]
                target_url = ""
                go = bool(arguments.get("go", False))
                if arguments.get("dry_run") is True:
                    go = False
                if go or arguments.get("url_contains"):
                    conn = backend.connect(
                        port=arguments.get("port", 9222),
                        url_contains=arguments.get("url_contains"),
                        **_browser_connection_options(arguments),
                    )
                    target_url = conn.current_url()
                if not go:
                    return [TextContent(type="text", text=_to_json({
                        "executed": False,
                        "dry_run": True,
                        "would_execute": True,
                        "code_chars": len(source),
                        "code_sha1": digest,
                        "preview": preview,
                        "target_url": target_url,
                    }))]
                value = backend.exec_js(
                    conn, source,
                    await_promise=bool(arguments.get("await_promise", False)),
                    timeout=float(arguments.get("timeout", 20.0)),
                )
                return [TextContent(type="text", text=_to_json({
                    "executed": True,
                    "dry_run": False,
                    "code_chars": len(source),
                    "code_sha1": digest,
                    "preview": preview,
                    "target_url": target_url,
                    "result": value,
                }))]
            except Exception as e:
                return [TextContent(type="text", text=_to_json(
                    {"error": str(e), "tool": name}))]
            finally:
                _close_browser_connection(protocol, conn)

        if name == "browser_shot":
            protocol = _browser_protocol(arguments)
            backend = _browser_backend(arguments)
            conn = None
            try:
                out = arguments["out"]
                url_contains = arguments.get("url_contains")
                target_url = None
                if arguments.get("dry_run", True):
                    if url_contains:
                        conn = backend.connect(
                            port=arguments.get("port", 9222),
                            url_contains=url_contains,
                            **_browser_connection_options(arguments),
                        )
                        target_url = conn.current_url()
                    payload = {
                        "captured": False,
                        "dry_run": True,
                        "path": out,
                    }
                    if url_contains:
                        payload["target_url"] = target_url
                    return [TextContent(type="text", text=_to_json(payload))]
                conn = backend.connect(
                    port=arguments.get("port", 9222),
                    url_contains=url_contains,
                    **_browser_connection_options(arguments),
                )
                path = backend.screenshot(conn, out)
                return [TextContent(type="text", text=_to_json({
                    "captured": True,
                    "dry_run": False,
                    "path": path,
                }))]
            except Exception as e:
                return [TextContent(type="text", text=_to_json(
                    {"error": str(e), "tool": name}))]
            finally:
                _close_browser_connection(protocol, conn)
        if name == "vision_detect":
            from openeyes.backends.vision import elements_from_detections
            raw, err = _load_detections(arguments)
            if err is not None:
                return [TextContent(type="text", text=_to_json(
                    {"error": err, "tool": name}))]
            elems = elements_from_detections(
                raw,
                origin=(arguments.get("origin_x", 0), arguments.get("origin_y", 0)),
                score=arguments.get("score", 0.9),
            )
            elems = elems[: arguments.get("max_results", 200)]
            return [TextContent(type="text", text=_to_json(
                [e.to_dict() for e in elems]))]

        if name == "resolve_elements":
            from openeyes.backends.vision import elements_from_detections
            from openeyes.core.resolve import resolve_elements as resolve_chain
            vision_elements = None
            if arguments.get("detections_path"):
                raw, err = _load_detections(arguments)
                if err is not None:
                    return [TextContent(type="text", text=_to_json(
                        {"error": err, "tool": name}))]
                vision_elements = elements_from_detections(
                    raw,
                    origin=(arguments.get("origin_x", 0), arguments.get("origin_y", 0)),
                )
            result = resolve_chain(
                hwnd=arguments.get("hwnd") or None,
                port=arguments.get("port", 9222) or None,
                url_contains=arguments.get("url_contains"),
                vision_elements=vision_elements,
            )
            payload = result.to_dict()
            payload["elements"] = payload["elements"][: arguments.get("max_results", 200)]
            return [TextContent(type="text", text=_to_json(payload))]

        if name == "app_ensure":
            from openeyes.core.lifecycle import ensure_app
            result = ensure_app(
                title_contains=arguments.get("title_contains"),
                class_name=arguments.get("class_name"),
                process_name=arguments.get("process_name"),
                exe=arguments.get("exe"),
                aumid=arguments.get("aumid"),
                timeout=float(arguments.get("timeout", 30.0)),
                dry_run=bool(arguments.get("dry_run", True)),
            )
            payload = result.to_dict()
            payload["dry_run"] = bool(arguments.get("dry_run", True))
            return [TextContent(type="text", text=_to_json(payload))]

        if name == "record_replay":
            from openeyes.mcp.replay_tool import record_replay_payload

            return [TextContent(type="text", text=_to_json(
                record_replay_payload(arguments)))]

        if name == "anchor_probe":
            from openeyes.backends import anchor as anchor_api

            receipt = anchor_api.probe_anchors(
                int(arguments["hwnd"]),
                arguments.get("store") or str(anchor_api.default_store()),
                arguments["names"],
                app=arguments.get("app"),
                threshold=float(arguments.get("threshold", 0.80)),
                scale_product=arguments.get("scale_product"),
                color_theme=arguments.get("color_theme"),
                roi_pad=arguments.get("roi_pad"),
            )
            return [TextContent(type="text", text=_to_json(receipt))]

        if name == "anchor_wait":
            from openeyes.backends import anchor as anchor_api

            receipt = anchor_api.wait_anchors(
                int(arguments["hwnd"]),
                arguments.get("store") or str(anchor_api.default_store()),
                arguments["names"],
                until=str(arguments.get("until", "present")),
                timeout=float(arguments.get("timeout", 60.0)),
                interval=float(arguments.get("interval", 0.5)),
                app=arguments.get("app"),
                threshold=float(arguments.get("threshold", 0.80)),
                scale_product=arguments.get("scale_product"),
                color_theme=arguments.get("color_theme"),
                roi_pad=arguments.get("roi_pad"),
            )
            return [TextContent(type="text", text=_to_json(receipt))]

        if name == "scene_describe":
            from openeyes.core.scene import describe_window
            from openeyes.core.scene_text import render_scene

            scene = describe_window(
                int(arguments["hwnd"]),
                source=str(arguments.get("source", "auto")),
                include_shapes=bool(arguments.get("include_shapes", True)),
                max_items=int(arguments.get("max_items", 250)),
            )
            scene["text_digest"] = render_scene(scene)
            return [TextContent(type="text", text=_to_json(scene))]

        return [TextContent(type="text", text=_to_json(
            {"error": f"unknown tool: {name}"}))]
    except Exception as e:
        return [TextContent(type="text", text=_to_json(
            {"error": str(e), "tool": name, "args": arguments}))]


if not hasattr(server, "list_tools"):
    async def _modern_list_tools(_ctx, _params: PaginatedRequestParams | None):
        return ListToolsResult(tools=await list_tools())


    async def _modern_call_tool(_ctx, params: CallToolRequestParams):
        return CallToolResult(
            content=await call_tool(params.name, params.arguments or {}),
        )


    server.add_request_handler(
        "tools/list", PaginatedRequestParams, _modern_list_tools)
    server.add_request_handler(
        "tools/call", CallToolRequestParams, _modern_call_tool)


async def _run() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream,
                         server.create_initialization_options())


def main() -> int:
    """Console entrypoint: eyes-mcp."""
    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
