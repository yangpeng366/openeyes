"""Tests for the spawn flags that keep a child process off the user's screen.

Three Windows facts are pinned here, and they were measured on this
machine rather than assumed:

* A console child spawned with default flags under a GUI parent is hosted
  by Windows Terminal, which opens a window and takes the foreground.
  ``CREATE_NO_WINDOW`` is the flag that stops it.
* ``STARTF_USESHOWWINDOW`` + ``wShowWindow=SW_HIDE`` reaches the child's
  *first window*, not only its console: a classic Win32 app that calls
  ``ShowWindow(hwnd, nCmdShow)`` takes ``nCmdShow`` from the startup info
  and starts hidden, while the same code without the flag is visible. A
  GUI child whose first window is the deliverable must therefore not ask
  for it - that is what ``hide_first_window=False`` is for.
* Off Windows the flags do not exist, so the helper must hand back ``{}``
  and leave the spawn exactly as it was.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from openeyes.core.spawn import no_window_kwargs


def _capture_popen(monkeypatch) -> list[dict]:
    """Replace ``subprocess.Popen`` and record the kwargs of every call."""
    calls: list[dict] = []

    class _FakePopen:
        def __init__(self, args, **kwargs):
            self.args = args
            self.kwargs = kwargs
            self.returncode = 0
            self.pid = 1234
            self.stdout = None
            self.stderr = None
            calls.append(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def communicate(self, input=None, timeout=None):
            return "", ""

        def poll(self):
            # Still running: the tunnel waits for a live process, and
            # subprocess.run tolerates a None return code.
            return None

        def terminate(self):
            self.returncode = 0

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    return calls


def _assert_hides_the_first_window(kwargs: dict) -> None:
    """The kwargs carry the full hidden-spawn shape."""
    assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
    startupinfo = kwargs["startupinfo"]
    assert isinstance(startupinfo, subprocess.STARTUPINFO)
    assert startupinfo.dwFlags & subprocess.STARTF_USESHOWWINDOW
    assert startupinfo.wShowWindow == 0


def _assert_console_only(kwargs: dict) -> None:
    """The kwargs suppress the console and leave the first window alone."""
    assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert "startupinfo" not in kwargs


@pytest.mark.skipif(os.name != "nt", reason="the spawn flags are Windows-only")
def test_no_window_kwargs_carries_both_halves_on_windows(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    kwargs = no_window_kwargs()
    _assert_hides_the_first_window(kwargs)


def test_no_window_kwargs_is_empty_off_windows(monkeypatch):
    """Off Windows the flags do not exist, so the spawn is left alone."""
    monkeypatch.setattr(os, "name", "posix")
    assert no_window_kwargs() == {}


@pytest.mark.skipif(os.name != "nt", reason="the spawn flags are Windows-only")
def test_hide_first_window_false_keeps_the_window_visible(monkeypatch):
    """The console-only shape: no console window, but the app still shows."""
    monkeypatch.setattr(os, "name", "nt")
    _assert_console_only(no_window_kwargs(hide_first_window=False))


@pytest.mark.skipif(os.name != "nt", reason="the spawn flags are Windows-only")
def test_lifecycle_tasklist_spawn_carries_the_flags(monkeypatch):
    """The psutil-less fallback runs ``tasklist`` - a console program."""
    from openeyes.backends import lifecycle as backend

    calls = _capture_popen(monkeypatch)
    # Force the fallback: an import that finds None in sys.modules raises.
    monkeypatch.setitem(sys.modules, "psutil", None)

    backend.process_alive("no-such-app-openeyes-probe")

    assert calls, "the tasklist fallback did not spawn anything"
    kwargs = calls[-1]
    _assert_hides_the_first_window(kwargs)
    # The pipes and the exit code are untouched by the flags.
    assert kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.PIPE
    assert kwargs["text"] is True
    # Without a console of its own tasklist answers in the UI language, which
    # is GBK on a Chinese Windows; a strict decode would swallow stdout.
    assert kwargs["errors"] == "replace"


@pytest.mark.skipif(os.name != "nt", reason="the spawn flags are Windows-only")
def test_lifecycle_launch_app_suppresses_the_console_but_not_the_window(monkeypatch):
    """The app's own first window is the deliverable: it must stay visible."""
    from openeyes.backends import lifecycle as backend

    calls = _capture_popen(monkeypatch)

    report = backend.launch_app(exe="C:\\openeyes\\probe\\app.exe")

    assert report["launched"] is True
    _assert_console_only(calls[-1])


@pytest.mark.skipif(os.name != "nt", reason="the spawn flags are Windows-only")
def test_webview2_launch_shell_suppresses_the_console_but_not_the_window(monkeypatch):
    """The shell's own window is the deliverable: it must stay visible."""
    from openeyes.backends import webview2

    calls = _capture_popen(monkeypatch)

    report = webview2.launch_shell("C:\\openeyes\\probe\\shell.exe", wait_s=0)

    assert report["launched"] is True
    _assert_console_only(calls[-1])


@pytest.mark.skipif(os.name != "nt", reason="the spawn flags are Windows-only")
def test_tunnel_spawn_keeps_its_pipes_and_carries_the_flags(monkeypatch):
    """``ssh`` is a console program; the pipes must stay exactly as they were."""
    from openeyes.core import tunnel

    calls = _capture_popen(monkeypatch)
    monkeypatch.setattr(tunnel, "port_is_open", lambda *args, **kwargs: True)

    tunnel.SshTunnel("yp-x240", local_port=19222).start(timeout=2.0)

    kwargs = calls[-1]
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.PIPE
    _assert_hides_the_first_window(kwargs)
