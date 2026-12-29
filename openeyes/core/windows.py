"""List / find top-level windows."""
from __future__ import annotations

import re
import sys

from openeyes.core.platform import IS_WINDOWS, UnsupportedPlatform
from openeyes.core.schema import WindowInfo


def list_windows() -> list[WindowInfo]:
    """Enumerate all visible top-level windows."""
    backend = _platform_backend()
    return backend.list_windows()


def find_window(*, title_contains: str | None = None,
                class_name: str | None = None,
                regex: str | None = None) -> list[WindowInfo]:
    """Filter windows by title / class / regex."""
    wins = list_windows()
    out: list[WindowInfo] = []
    for w in wins:
        if title_contains and title_contains.lower() not in w.title.lower():
            continue
        if class_name and class_name.lower() not in w.class_name.lower():
            continue
        if regex and not re.search(regex, w.title, re.IGNORECASE):
            continue
        out.append(w)
    return out


def foreground_window() -> int:
    """The hwnd that currently holds the foreground, or 0 when unknown.

    Read-only: it observes the desktop, it never takes the focus. The
    accounting for "did the automation steal the focus" needs the focus
    before and after an action, and both readings have to come from one
    place - otherwise two tools count the same disturbance differently.
    """
    if not IS_WINDOWS:
        return 0
    try:
        import win32gui
        return int(win32gui.GetForegroundWindow())
    except Exception:
        return 0


def _platform_backend():
    """Lazy import to avoid pulling platform deps on every import."""
    if sys.platform.startswith("win"):
        from openeyes.backends import uia as uia_backend
        return uia_backend
    if sys.platform == "darwin":
        try:
            from openeyes.backends import ax as ax_backend  # type: ignore
            return ax_backend
        except ImportError as exc:
            raise NotImplementedError("macOS AX backend not yet implemented") from exc
    if sys.platform.startswith("linux"):
        try:
            from openeyes.backends import atspi as atspi_backend  # type: ignore
            return atspi_backend
        except ImportError as exc:
            raise NotImplementedError("Linux AT-SPI backend not yet implemented") from exc
    raise UnsupportedPlatform(
        f"window enumeration is not implemented for {sys.platform}"
    )
