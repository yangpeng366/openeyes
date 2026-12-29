"""What this host can and cannot do.

OpenEyes is a Windows desktop tool first: the accessibility tree and the
Win32 input path are what make it a computer-use layer at all.  The parts
that are *not* Windows - the prompt-injection gate, the browser/CDP
backends, the CLI, the MCP server - are plain Python and run on any host
that has Python.

This module is the one place that knows the difference, so that a caller
on Linux gets a sentence naming what is missing instead of an
``ImportError`` about ``pywinauto``.

Two rules shape it:

* **Do not fake a platform.**  There is no Linux UIA backend, so nothing
  pretends there is one; the desktop surfaces say they are unavailable
  instead of returning an empty list that reads like "no windows".
* **Say what to do about it.**  Every message names the pip extra that
  carries the missing dependency, because the reader is usually an agent
  that can fix it with one command.
"""
from __future__ import annotations

import sys

#: The desktop surfaces - accessibility tree, Win32 input - are Windows-only
#: today.  The browser and trust surfaces are not.
IS_WINDOWS = sys.platform.startswith("win")

#: The pip extra that carries the Windows-only dependencies.
WINDOWS_EXTRA = "windows"

#: The Windows-only dependencies, and what each one is for.
_WINDOWS_DEPENDENCIES = (
    ("pywinauto", "the accessibility-tree backend"),
    ("win32api", "the Win32 input actuator"),
)

class UnsupportedPlatform(NotImplementedError):
    """A feature this host does not have.

    It derives from :class:`NotImplementedError` because the platform
    backends have always raised that for a missing platform, so existing
    handlers keep working.
    """


def platform_name() -> str:
    """A short name for the host: ``windows``, ``macos`` or ``linux``."""
    if IS_WINDOWS:
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def missing_windows_dependencies() -> list[str]:
    """Which of the Windows-only dependencies are not installed here."""
    if not IS_WINDOWS:
        return [name for name, _purpose in _WINDOWS_DEPENDENCIES]
    missing = []
    for name, _purpose in _WINDOWS_DEPENDENCIES:
        try:
            if name == "win32api":
                import win32api  # noqa: F401
            else:
                import pywinauto  # noqa: F401
        except ImportError:
            missing.append(name)
    return missing


def windows_dependencies_available() -> bool:
    """Whether the Windows-only dependencies are importable."""
    return not missing_windows_dependencies()


def windows_only_message(feature: str) -> str:
    """The one sentence that explains a Windows-only feature.

    Two cases, two sentences: the host is wrong, or the host is right and
    the dependencies are missing.  Both name the extra to install.
    """
    if not IS_WINDOWS:
        return (
            f"{feature} is Windows-only; this host is {platform_name()}. "
            f"The browser backends (CDP / BiDi) and the trust gate "
            f"('eyes trust screen') run everywhere."
        )
    missing = missing_windows_dependencies()
    names = ", ".join(missing)
    return (
        f"{feature} needs the Windows-only dependencies ({names}), "
        f"which are not installed here: "
        f"pip install 'openeyes[{WINDOWS_EXTRA}]'"
    )


def require_windows(feature: str) -> None:
    """Refuse a Windows-only feature, with a message that names the fix.

    Callers that can still do something else - the browser backends, the
    trust gate - never call this; only the desktop surfaces do.
    """
    if not IS_WINDOWS:
        raise UnsupportedPlatform(windows_only_message(feature))
    missing = missing_windows_dependencies()
    if missing:
        raise ImportError(windows_only_message(feature))


def require_windows_dependency(feature: str) -> None:
    """Guard a module whose *whole body* is Windows-only.

    The Windows actuators and backends do their ``import win32gui`` at
    module scope, so the import itself has to fail - there is no partial
    version of these modules.  The message says which extra to install.
    """
    if not IS_WINDOWS or missing_windows_dependencies():
        raise ImportError(windows_only_message(feature))


def install_hint() -> str:
    """The one-line install command a reader can paste."""
    return (
        "pip install openeyes"
        if IS_WINDOWS
        else f"pip install openeyes (Windows desktop extra: "
             f"pip install 'openeyes[{WINDOWS_EXTRA}]')"
    )
