"""Spawn a child process without putting a window in front of the user.

Windows, not Python, decides whether a spawned program gets a console.
A console-subsystem child started with default flags is given a console of
its own; when the parent has no console of its own - a GUI host, which is
how OpenEyes is usually driven - that console is hosted by
``OpenConsole.exe`` (Windows Terminal). Terminal opens a window, takes the
foreground, and the user loses whatever they were typing to a program that
was only asked to answer a question.

:func:`no_window_kwargs` is the one place that knows the fix, so no call
site has to remember the flags:

* ``CREATE_NO_WINDOW`` - the child gets no console at all.
* ``STARTUPINFO`` with ``STARTF_USESHOWWINDOW`` and ``wShowWindow=SW_HIDE``
  - the child's *first window* starts hidden.

**Windows only.** The flags do not exist on other platforms, so the helper
returns ``{}`` there and the caller spawns the child exactly as before.

**The two halves are not equally safe.** ``SW_HIDE`` reaches the child's
first *window*, not only its console: a classic Win32 app that calls
``ShowWindow(hwnd, nCmdShow)`` takes ``nCmdShow`` from the startup info
and therefore starts hidden - measured on Windows 11, such a window is
reported invisible, while the same code without the flag is visible. A
GUI child whose first window is the deliverable (the app the user is
meant to see) must keep that window: pass ``hide_first_window=False``,
which suppresses the console and nothing else.
"""
from __future__ import annotations

import os
import subprocess

__all__ = ["no_window_kwargs", "SW_HIDE"]

#: ``SW_HIDE`` - the child's first window starts hidden.
SW_HIDE = 0


def no_window_kwargs(*, hide_first_window: bool = True) -> dict:
    """Return the ``subprocess`` kwargs that spawn a child without a window.

    Windows only; ``{}`` on every other platform, so the result can be
    splatted into a spawn call unchanged.

    Args:
        hide_first_window: Whether the child's first window starts hidden.
            ``True`` (the default) fits a console child, whose only window
            would be a console. ``False`` fits a GUI child whose first
            window has to stay visible - the console is still suppressed,
            only the window is left alone.

    Returns:
        On Windows ``{"creationflags": subprocess.CREATE_NO_WINDOW,
        "startupinfo": si}``, where ``si`` carries ``STARTF_USESHOWWINDOW``
        and ``wShowWindow = SW_HIDE``; with ``hide_first_window=False``
        the ``startupinfo`` key is absent. Elsewhere ``{}``.
    """
    if os.name != "nt":
        return {}
    kwargs: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
    if hide_first_window:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = SW_HIDE
        kwargs["startupinfo"] = si
    return kwargs
