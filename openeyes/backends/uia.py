"""Windows UIA backend — wraps pywinauto + ctypes for screen / detect."""
from __future__ import annotations

import ctypes
import re
import time
from collections.abc import Callable
from typing import Any

from PIL import Image, ImageGrab

from openeyes.core.actuator import click_xy
from openeyes.core.dpi import ensure_dpi_awareness
from openeyes.core.platform import require_windows_dependency
from openeyes.core.schema import BBox, Center, Element, WindowInfo

# The whole module is Windows-only: it reads the accessibility tree through
# pywinauto and talks to user32.  Importing it on another host has to fail
# with a sentence that names the fix, not with a bare ImportError about a
# module the reader has never heard of.
require_windows_dependency("the UIA backend")

from pywinauto import Desktop  # noqa: E402

INTERACTIVE_TYPES = {
    "Button", "Hyperlink", "Edit", "Document", "CheckBox", "RadioButton",
    "ComboBox", "List", "ListItem", "MenuItem", "Menu", "MenuBar",
    "Tab", "TabItem", "Tree", "TreeItem", "DataItem", "Table",
    "SplitButton", "ToggleSwitch", "Slider", "ProgressBar",
    "Image", "Pane", "Window", "Text", "TextBlock",
}

user32 = ctypes.windll.user32


#: How deep the accessibility tree is walked by default.
#:
#: 12 is enough for ordinary Win32 / UWP chrome, but a WebView2 surface
#: (Tauri, Electron, WebView2 apps such as Yuanbao) buries the DOM far
#: deeper: its send button only appears around depth 20. A default that
#: cannot see the control makes every id-anchored lookup miss, so the
#: default is deep enough to reach a web surface.
DEFAULT_MAX_DEPTH = 30


def list_windows() -> list[WindowInfo]:
    import win32gui
    ensure_dpi_awareness()
    out: list[WindowInfo] = []

    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return
        cls = win32gui.GetClassName(hwnd)
        try:
            pid = win32gui.GetWindowThreadProcessId(hwnd)
        except Exception:
            pid = 0
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        out.append(WindowInfo(
            hwnd=hwnd, pid=pid, title=title, class_name=cls,
            x=left, y=top, w=right - left, h=bottom - top,
        ))

    win32gui.EnumWindows(cb, None)
    return out


def capture_screen() -> Image.Image:
    return ImageGrab.grab(all_screens=True)


def capture_window(hwnd: int) -> Image.Image:
    import win32gui
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    return ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


def capture_window_printwindow(hwnd: int) -> Image.Image | None:
    """Ask the window to render itself, even when something covers it.

    ``ImageGrab`` copies whatever is on screen at that rectangle, so an
    overlapping window silently becomes the picture.  ``PrintWindow`` with
    ``PW_RENDERFULLCONTENT`` asks the window to paint into a memory DC; that
    is what Electron / Chromium windows need.  Verified on Trae CN: the real
    SOLO page came back while another app was in front.

    Returns None when the window refuses to paint (some apps do), so the
    caller can fall back to a screen grab.
    """
    import numpy as np
    import win32gui

    ensure_dpi_awareness()
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = int(right - left), int(bottom - top)
    if width <= 0 or height <= 0:
        return None
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hwnd_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bitmap = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
    if not hwnd_dc or not mem_dc or not bitmap:
        return None
    try:
        gdi32.SelectObject(mem_dc, bitmap)
        painted = user32.PrintWindow(hwnd, mem_dc, 2)
        header = _BitmapInfoHeader()
        header.biSize = ctypes.sizeof(_BitmapInfoHeader)
        header.biWidth = width
        header.biHeight = -height  # top-down
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0
        buffer = ctypes.create_string_buffer(width * height * 4)
        lines = gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer,
                                ctypes.byref(header), 0)
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)
    if not painted or not lines:
        return None
    array = np.frombuffer(buffer, dtype=np.uint8).reshape(height, width, 4)
    return Image.fromarray(array[:, :, :3].copy())


def _call(x):
    """pywinauto's rect.left etc. may be int property or callable — normalize."""
    return int(x() if callable(x) else x)


class WindowOriginUnavailable(RuntimeError):
    """The window rectangle could not be read.

    Element coordinates are window-relative by contract, so without the
    window's screen origin the subtraction cannot be done.  Returning
    absolute pixels and calling them relative (or silently subtracting
    (0, 0), which is the same thing) would put every consumer one window
    away; the walk therefore refuses instead.
    """


def window_origin(hwnd: int) -> tuple[int, int] | None:
    """The window's top-left corner in absolute screen pixels.

    UI Automation rectangles are absolute screen pixels, while the element
    schema (``openeyes.core.schema.Element.bbox``) and
    ``openeyes.core.coords`` both define the uia backend's space as
    window-relative.  Reading the corner once per walk is what reconciles
    the two; skipping it makes every consumer that adds the origin back
    (the CLI and ``click_by_selector``) add it twice.

    ``None`` when Windows cannot report the rectangle: callers must treat
    that as "coordinates unavailable", never as an origin of (0, 0).
    """
    try:
        import win32gui

        left, top, _right, _bottom = win32gui.GetWindowRect(int(hwnd))
        return int(left), int(top)
    except Exception:
        return None


def _point_owned_by_window(hwnd: int, x: int, y: int) -> bool:
    """Require the topmost window at a physical click point to be the target."""
    try:
        import win32con
        import win32gui

        hit = int(win32gui.WindowFromPoint((int(x), int(y))) or 0)
        if hit == int(hwnd):
            return True
        return bool(hit and int(win32gui.GetAncestor(
            hit, win32con.GA_ROOT)) == int(hwnd))
    except Exception:
        return False


def _walk(node, depth: int, max_depth: int, out: list[Element],
          ox: int = 0, oy: int = 0, parent_types: list[str] | None = None) -> None:
    """Collect elements below *node*, in window-relative pixels.

    ``ox``/``oy`` are the window origin on screen; every absolute UIA
    rectangle is shifted by them exactly once here.
    """
    if depth > max_depth:
        return
    name = (node.name or "").strip()
    ct = node.control_type or ""
    if (ct in INTERACTIVE_TYPES) or name:
        try:
            left, top, width, height = (_call(node.rectangle.left),
                                        _call(node.rectangle.top),
                                        _call(node.rectangle.width),
                                        _call(node.rectangle.height))
        except Exception:
            return
        out.append(Element(
            backend="uia",
            control_type=ct,
            name=name,
            bbox=BBox(x=left - ox, y=top - oy, w=width, h=height),
            center=Center(x=left - ox + width // 2, y=top - oy + height // 2),
            automation_id=node.automation_id or "",
            class_name=node.class_name or "",
            score=1.0,
            interactive=(ct in INTERACTIVE_TYPES),
            parent_chain=list(parent_types or []),
        ))
    try:
        children = node.children() if callable(node.children) else node.children
    except Exception:
        return
    chain = (parent_types or []) + [ct] if ct else (parent_types or [])
    for c in children:
        _walk(c, depth + 1, max_depth, out, ox, oy, chain)


def detect_elements(hwnd: int, *, restore: bool = False,
                    max_depth: int = DEFAULT_MAX_DEPTH) -> list[Element]:
    """Enumerate UIA elements under the given hwnd.

    On UWP / Windows Store apps, the accessibility tree is empty when the
    window is minimized. Pass ``restore=True`` to call ShowWindow(SW_RESTORE)
    first.
    """
    ensure_dpi_awareness()
    if restore:
        try:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            time.sleep(0.25)
        except Exception:
            pass
    d = Desktop(backend="uia")
    w = d.window(handle=hwnd)
    origin = window_origin(hwnd)
    if origin is None:
        raise WindowOriginUnavailable(
            f"GetWindowRect failed for hwnd={hwnd}; element coordinates "
            "cannot be made window-relative"
        )
    out: list[Element] = []
    _walk(w.element_info, 0, max_depth, out, origin[0], origin[1])
    return out


def find_by_automation_id(hwnd: int, automation_id: str, *,
                          max_depth: int = DEFAULT_MAX_DEPTH) -> Element | None:
    """Return the first element whose automation_id matches.

    The automation id is the stable anchor of a control (e.g. Any VPN's
    keepalive button is ``KeepFreeAliveButton``), while the visible name
    may change every second.
    """
    for e in detect_elements(hwnd, max_depth=max_depth):
        if e.automation_id == automation_id:
            return e
    return None


def _resolve_wrapper(hwnd: int, *, automation_id: str | None = None,
                     name_regex: str | None = None,
                     name_contains: str | None = None,
                     control_type: str | None = None):
    """Resolve a live pywinauto wrapper (needed for the Invoke pattern)."""
    kwargs: dict[str, Any] = {}
    if automation_id:
        kwargs["auto_id"] = automation_id
    if name_regex:
        kwargs["title_re"] = name_regex
    elif name_contains:
        kwargs["title_re"] = re.escape(name_contains)
    if control_type:
        kwargs["control_type"] = control_type
    if not kwargs:
        raise ValueError("need automation_id / name_regex / name_contains")
    d = Desktop(backend="uia")
    return d.window(handle=hwnd).child_window(**kwargs).wrapper_object()


#: The delivery rungs, cheapest first. The ladder walks them in order.
LADDER = ("invoke", "message", "pixel", "foreground")


def _ladder_for(method: str) -> tuple[str, ...]:
    """Which rungs a method may use.

    ``auto`` walks the ladder. The other names pick one rung: a caller
    that asks for a specific delivery gets that delivery or a failure -
    never a different one behind its back.
    """
    name = (method or "auto").lower()
    if name == "auto":
        return ("invoke", "message", "pixel")
    if name in LADDER:
        return (name,)
    return ("invoke", "message", "pixel")


def _post_click(wrapper: Any, control_type: str) -> bool:
    """Ask the control to act through a window message, not the pointer.

    Only a control that owns a window can be asked this way: the message
    goes to its own HWND and the application handles it in its own
    message loop, so the pointer never moves and the window need not be
    in the foreground.
    """
    if (control_type or "").lower() != "button":
        return False
    try:
        handle = int(getattr(wrapper.element_info, "handle", 0) or 0)
    except Exception:
        return False
    if not handle:
        return False
    try:
        import win32con
        import win32gui
        # Posted, not sent: a hung application must not hang us.
        win32gui.PostMessage(handle, win32con.BM_CLICK, 0, 0)
    except Exception:
        return False
    return True


def _deliver(wrapper: Any, hwnd: int, *, method: str, budget: Any,
             lease: Any, cx: int | None, cy: int | None, control_type: str,
             press_ms: int, settle_ms: int, report: dict[str, Any],
             button: str = "left", double: bool = False,
             resolve_wrapper: Callable[[], Any] | None = None,
             verify: Callable[[Any], dict[str, Any]] | None = None,
             focus_titlebar: bool = False,
             lease_held: bool = False) -> dict[str, Any]:
    """Walk the delivery ladder and report what happened.

    The rungs that reach for the user's pointer are paid for from the
    disturbance budget, because a physical click may take the window to
    the front. An explicit request (``method="pixel"``) is an
    authorisation in itself: it is honoured, and it is still counted.
    """
    from openeyes.agent.errors import (
        BACKGROUND_UNAVAILABLE,
        BUDGET_EXCEEDED,
        INPUT_UNAVAILABLE,
        INPUT_UNCONFIRMED,
        LEASE_TIMEOUT,
        NO_SEMANTIC_PATH,
        OBSERVATION_UNAVAILABLE,
    )

    explicit = method in ("pixel", "foreground")
    physical_gesture = button != "left" or double
    if physical_gesture and method in ("invoke", "message"):
        report["error_code"] = NO_SEMANTIC_PATH
        report["error"] = (
            "right-click and double-click need a physical delivery rung"
        )
        return report
    rungs = (("pixel",) if physical_gesture and method == "auto"
             else _ladder_for(method))

    def prepare(current: Any) -> tuple[Any | None, int | None, int | None]:
        nonlocal control_type
        if verify is not None:
            try:
                result = verify(current)
            except Exception as exc:
                result = {
                    "ok": False, "error_code": OBSERVATION_UNAVAILABLE,
                    "error": f"target revalidation raised: {exc}",
                }
            if not result.get("ok"):
                report["error_code"] = (
                    result.get("error_code") or OBSERVATION_UNAVAILABLE)
                report["error"] = (
                    result.get("error") or "target revalidation failed")
                if "trust" in result:
                    report["trust"] = result["trust"]
                return None, None, None
        try:
            info = current.element_info
            rect = info.rectangle
            left = _call(rect.left)
            top = _call(rect.top)
            right = _call(rect.right)
            bottom = _call(rect.bottom)
            point_x, point_y = (left + right) // 2, (top + bottom) // 2
            report["name"] = info.name or ""
            report["automation_id"] = info.automation_id or ""
            report["control_type"] = info.control_type or ""
            control_type = report["control_type"]
            report["center"] = (point_x, point_y)
            report["screen_point"] = (point_x, point_y)
            origin = window_origin(hwnd)
            report["local_center"] = (
                (point_x - origin[0], point_y - origin[1])
                if origin is not None else None)
            return current, point_x, point_y
        except Exception as exc:
            report["error_code"] = OBSERVATION_UNAVAILABLE
            report["error"] = f"could not read the live target rectangle: {exc}"
            return None, None, None

    def resolve_fresh(current: Any) -> tuple[Any | None, int | None, int | None]:
        if resolve_wrapper is None:
            return prepare(current)
        try:
            fresh = resolve_wrapper()
        except Exception as exc:
            report["error_code"] = OBSERVATION_UNAVAILABLE
            report["error"] = f"could not resolve the live target: {exc}"
            return None, None, None
        return prepare(fresh)

    def final_press_check(current: Any, expected_x: int,
                          expected_y: int) -> bool:
        from openeyes.agent.errors import BACKGROUND_UNAVAILABLE, TARGET_CHANGED
        if verify is not None:
            fresh, fresh_x, fresh_y = resolve_fresh(current)
            if fresh is None or fresh_x is None or fresh_y is None:
                return False
            if abs(fresh_x - expected_x) > 1 or abs(fresh_y - expected_y) > 1:
                report["error_code"] = TARGET_CHANGED
                report["error"] = (
                    "the target moved after pointer positioning; no button "
                    "event was sent")
                return False
        try:
            from openeyes.core.windows import foreground_window
            if int(foreground_window() or 0) != int(hwnd):
                report["error_code"] = BACKGROUND_UNAVAILABLE
                report["error"] = (
                    "the target lost foreground before button press; "
                    "no button event was sent")
                return False
        except Exception as exc:
            report["error_code"] = BACKGROUND_UNAVAILABLE
            report["error"] = (
                f"foreground could not be verified before button press: {exc}")
            return False
        if not _point_owned_by_window(hwnd, expected_x, expected_y):
            report["error_code"] = BACKGROUND_UNAVAILABLE
            report["error"] = (
                "the click point is covered by another window; "
                "no button event was sent")
            return False
        return True

    def acquire_physical_lease() -> tuple[Any | None, bool]:
        if lease is not None:
            if lease_held:
                return lease, False
            acquired = lease.acquire()
            return (lease if acquired else None), False
        return None, False

    for rung in rungs:
        if rung == "invoke":
            wrapper, _live_x, _live_y = prepare(wrapper)
            if wrapper is None:
                return report
            try:
                wrapper.invoke()
            except Exception as exc:
                report["error"] = f"invoke failed: {exc}"
                continue
            report["ok"] = True
            report["method"] = "invoke"
            return report

        if rung == "message":
            wrapper, _live_x, _live_y = prepare(wrapper)
            if wrapper is None:
                return report
            if _post_click(wrapper, control_type):
                report["ok"] = True
                report["method"] = "message"
                return report
            report["error"] = ((report["error"] or "")
                                + " | no window message for this control")
            continue

        if rung == "pixel":
            if not explicit and budget is not None and not budget.spend():
                report["error_code"] = (BUDGET_EXCEEDED if budget.exhausted
                                        else BACKGROUND_UNAVAILABLE)
                report["error"] = ((report["error"] or "no semantic path")
                                   + " | the disturbance budget does not allow "
                                     "a physical click")
                return report
            active_lease, _owned_lease = acquire_physical_lease()
            if lease is not None and active_lease is None:
                report["error_code"] = LEASE_TIMEOUT
                report["error"] = ((report["error"] or "")
                                   + " | another agent holds the input lease")
                return report
            try:
                wrapper, cx, cy = resolve_fresh(wrapper)
                if wrapper is None or cx is None or cy is None:
                    return report
                if focus_titlebar:
                    from openeyes.actuators.win32 import focus_window
                    try:
                        focused = focus_window(hwnd)
                    except Exception as exc:
                        report["error_code"] = BACKGROUND_UNAVAILABLE
                        report["error"] = (
                            f"could not take the foreground: {exc}; "
                            "click not sent")
                        return report
                    if not focused:
                        report["error_code"] = BACKGROUND_UNAVAILABLE
                        report["error"] = (
                            "could not take the foreground; click not sent")
                        return report
                    wrapper, cx, cy = resolve_fresh(wrapper)
                    if wrapper is None or cx is None or cy is None:
                        return report
                from openeyes.actuators.win32 import cursor_pos
                delivered = click_xy(
                    cx, cy, button=button, double=double,
                    press_ms=press_ms, settle_ms=settle_ms,
                    before_press=lambda _w=wrapper, _c=cx, _cy=cy: final_press_check(_w, _c, _cy),
                )
                if delivered is False:
                    report["landed"] = False
                    if not report.get("error_code"):
                        report["error_code"] = INPUT_UNAVAILABLE
                        report["error"] = (
                            f"pointer did not land at ({cx}, {cy}); "
                            "no button event was sent"
                        )
                    return report
                pos = cursor_pos()
                report["landed"] = bool(pos is not None
                                        and abs(pos[0] - cx) <= 1
                                        and abs(pos[1] - cy) <= 1)
                if not report["landed"]:
                    report["error_code"] = INPUT_UNCONFIRMED
                    report["error"] = (
                        f"click returned for ({cx}, {cy}) but the pointer "
                        "landing could not be confirmed; a button event "
                        "may already have been sent"
                    )
                    return report
                report["ok"] = True
                report["method"] = "pixel"
                return report
            except Exception as exc:
                report["error_code"] = INPUT_UNCONFIRMED
                report["error"] = ((report["error"] or "")
                                   + f" | pixel click raised: {exc}; a "
                                     "button event may already have been sent")
                return report
            finally:
                if active_lease is not None and not lease_held:
                    active_lease.release()

        if rung == "foreground":
            if not explicit and budget is not None and not budget.spend():
                report["error_code"] = (BUDGET_EXCEEDED if budget.exhausted
                                        else BACKGROUND_UNAVAILABLE)
                report["error"] = (
                    "the disturbance budget does not allow a foreground click")
                return report
            active_lease, _owned_lease = acquire_physical_lease()
            if lease is not None and active_lease is None:
                report["error_code"] = LEASE_TIMEOUT
                report["error"] = "another agent holds the input lease"
                return report
            from openeyes.actuators.win32 import cursor_pos, focus_window
            try:
                try:
                    focused = focus_window(hwnd)
                except Exception as exc:
                    report["error_code"] = BACKGROUND_UNAVAILABLE
                    report["error"] = (
                        f"could not take the foreground: {exc}; click not sent"
                    )
                    return report
                if not focused:
                    report["error_code"] = BACKGROUND_UNAVAILABLE
                    report["error"] = (
                        "could not take the foreground; click not sent")
                    return report
                time.sleep(0.1)
                wrapper, cx, cy = resolve_fresh(wrapper)
                if wrapper is None or cx is None or cy is None:
                    return report
                delivered = click_xy(
                    cx, cy, button=button, double=double,
                    press_ms=press_ms, settle_ms=settle_ms,
                    before_press=lambda _w=wrapper, _c=cx, _cy=cy: final_press_check(_w, _c, _cy),
                )
                if delivered is False:
                    report["landed"] = False
                    if not report.get("error_code"):
                        report["error_code"] = INPUT_UNAVAILABLE
                        report["error"] = (
                            f"pointer did not land at ({cx}, {cy}); "
                            "no button event was sent"
                        )
                    return report
                pos = cursor_pos()
                report["landed"] = bool(pos is not None
                                        and abs(pos[0] - cx) <= 1
                                        and abs(pos[1] - cy) <= 1)
                if not report["landed"]:
                    report["error_code"] = INPUT_UNCONFIRMED
                    report["error"] = (
                        f"click returned for ({cx}, {cy}) but the pointer "
                        "landing could not be confirmed; a button event "
                        "may already have been sent"
                    )
                    return report
                report["ok"] = True
                report["method"] = "foreground"
                return report
            except Exception as exc:
                report["error_code"] = INPUT_UNCONFIRMED
                report["error"] = ((report["error"] or "")
                                   + f" | foreground click raised: {exc}; a "
                                     "button event may already have been sent")
                return report
            finally:
                if active_lease is not None and not lease_held:
                    active_lease.release()

    report["error_code"] = NO_SEMANTIC_PATH
    return report


def click_element(hwnd: int, *, automation_id: str | None = None,
                  name_regex: str | None = None,
                  name_contains: str | None = None,
                  control_type: str | None = None,
                  method: str = "auto", dry_run: bool = True,
                  press_ms: int = 30, settle_ms: int = 80,
                  budget: Any | None = None,
                  lease: Any | None = None, button: str = "left",
                  double: bool = False,
                  verify: Callable[[Any], dict[str, Any]] | None = None,
                  focus_titlebar: bool = False,
                  lease_held: bool = False) -> dict:
    """Click an element, preferring the cheapest delivery path.

    The ladder, cheapest first:

    * ``invoke``   — the UIA Invoke pattern. No pixel maths, no window
      focus, and the user's cursor is never touched.
    * ``message``  — a window message to the control itself. The pointer
      stays where it is and the window need not be in the foreground.
    * ``pixel``    — a synthesized pointer click at the element centre.
    * ``foreground`` — take the window to the front, then click.

    ``method`` picks how far up the ladder the caller is willing to go:

    * ``"auto"``      — walk ``invoke -> message -> pixel``.
    * ``"invoke"`` / ``"message"`` / ``"pixel"`` / ``"foreground"`` — one
      rung only: that delivery, or a failure. Never a different one.

    ``budget`` is an ``openeyes.agent.profile.FocusBudget``. When one is
    given, the rungs that reach for the user's pointer are paid for from
    it: with no budget left the action fails with a structured error
    instead of taking the pointer. Without a budget nothing is gated -
    that is the caller's explicit choice.

    ``lease`` is an ``openeyes.agent.lease.InteractionLease``. When one is
    given, the rungs that reach for the pointer wait for it first, so two
    agents on one desktop take turns instead of fighting over the mouse.

    Returns a report dict: ``ok``, ``method``, ``name``, ``automation_id``,
    ``control_type``, ``center``, ``landed`` (pixel clicks: did the cursor
    arrive?), ``physical_input`` (did the user's pointer get driven?),
    ``cursor_moved``, ``focus_stolen`` (did the focus come to the target?),
    ``error``, ``error_code`` (a structured code, when one applies).

    The last three are what the click cost the human sharing the desktop.
    A delivered action is not a successful one, and a semantic action is
    not a physical one: the report keeps the two apart.
    """
    report: dict[str, Any] = {
        "ok": False, "method": None, "name": "", "automation_id": "",
        "control_type": "", "center": None, "screen_point": None,
        "local_center": None,
        "landed": None,
        "physical_input": False, "cursor_moved": False,
        "focus_stolen": False, "error": None, "error_code": None,
    }
    from openeyes.core.windows import foreground_window
    if lease is None and not lease_held:
        from openeyes.agent.lease import InteractionLease
        lease = InteractionLease()

    foreground_before = foreground_window()

    def finish(done: dict[str, Any]) -> dict[str, Any]:
        """Close the report with what the action cost the user.

        The focus was stolen when it came onto the target from somewhere
        else; the pointer was driven only by a pixel click that actually
        landed. An Invoke never touches either.
        """
        done["focus_stolen"] = bool(hwnd) and foreground_before != hwnd \
            and foreground_window() == hwnd
        done["physical_input"] = bool(done.get("method") in ("pixel", "foreground")
                                      and done.get("landed"))
        done["cursor_moved"] = done["physical_input"]
        return done

    try:
        wrapper = _resolve_wrapper(hwnd, automation_id=automation_id,
                                   name_regex=name_regex,
                                   name_contains=name_contains,
                                   control_type=control_type)
    except Exception as e:
        report["error"] = f"resolve failed: {e}"
        return finish(report)

    info = wrapper.element_info
    report["name"] = info.name or ""
    report["automation_id"] = info.automation_id or ""
    report["control_type"] = info.control_type or ""
    try:
        r = info.rectangle
        cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        report["center"] = (cx, cy)
        report["screen_point"] = (cx, cy)
        origin = window_origin(hwnd)
        if origin is not None:
            report["local_center"] = (cx - origin[0], cy - origin[1])
    except Exception:
        cx = cy = None

    if dry_run:
        report["ok"] = True
        report["method"] = "dry-run"
        return finish(report)

    def resolver():
        return _resolve_wrapper(
            hwnd, automation_id=automation_id, name_regex=name_regex,
            name_contains=name_contains, control_type=control_type)
    return finish(_deliver(wrapper, hwnd, method=method, budget=budget,
                           lease=lease, cx=cx, cy=cy,
                           control_type=report["control_type"],
                           press_ms=press_ms, settle_ms=settle_ms,
                           report=report, button=button, double=double,
                           resolve_wrapper=resolver, verify=verify,
                           focus_titlebar=focus_titlebar,
                           lease_held=lease_held))
