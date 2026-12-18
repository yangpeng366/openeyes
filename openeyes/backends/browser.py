"""One entry point for the structured browser backends.

CDP (Chromium / Edge / Lightpanda) and WebDriver BiDi (Firefox Remote
Agent) expose the same verbs to OpenEyes. This module picks the backend by
protocol so the CLI, the MCP server and the resolve chain only ever name a
protocol, never a transport.
"""
from __future__ import annotations

from typing import Any

from openeyes.core.coords import MissingViewportOrigin, to_screen_point

PROTOCOLS = ("cdp", "bidi")
DEFAULT_PROTOCOL = "cdp"


class ProtocolError(ValueError):
    """Raised when an unknown browser protocol is requested."""


def backend_for(protocol: str = DEFAULT_PROTOCOL):
    """Return the backend module implementing ``protocol``."""
    name = (protocol or DEFAULT_PROTOCOL).strip().lower()
    if name == "cdp":
        from openeyes.backends import cdp
        return cdp
    if name in ("bidi", "webdriverbidi", "webdriver-bidi"):
        from openeyes.backends import bidi
        return bidi
    raise ProtocolError(
        "unknown browser protocol " + repr(protocol)
        + "; expected one of " + ", ".join(PROTOCOLS)
    )


def connect(protocol: str = DEFAULT_PROTOCOL, **kwargs: Any):
    """Open a connection with the requested backend."""
    return backend_for(protocol).connect(**kwargs)


def list_tabs(protocol: str = DEFAULT_PROTOCOL, **kwargs: Any) -> list:
    return backend_for(protocol).list_tabs(**kwargs)


def scan_dom(protocol: str = DEFAULT_PROTOCOL, conn: Any = None, **kwargs: Any) -> list:
    return backend_for(protocol).scan_dom(conn, **kwargs)


def click_center(protocol: str = DEFAULT_PROTOCOL, conn: Any = None,
                 element: Any = None) -> dict:
    """Click the element; the backend's report says which way it went."""
    return backend_for(protocol).click_center(conn, element) or {}


def type_text(protocol: str = DEFAULT_PROTOCOL, conn: Any = None,
              text: str = "", element: Any = None,
              press_enter: bool = False) -> None:
    backend_for(protocol).type_text(conn, text, element=element,
                                    press_enter=press_enter)


def screenshot(protocol: str = DEFAULT_PROTOCOL, conn: Any = None,
               out_path: str = "") -> str:
    return backend_for(protocol).screenshot(conn, out_path)


def exec_js(protocol: str = DEFAULT_PROTOCOL, conn: Any = None,
            expression: str = "", await_promise: bool = False,
            timeout: float = 20.0) -> Any:
    """Run page JavaScript over *protocol* and return the value.

    The caller writes the code; the harness only carries it to the page.
    """
    return backend_for(protocol).exec_js(conn, expression,
                                         await_promise=await_promise,
                                         timeout=timeout)


#: Backends that can measure where the page viewport sits on screen. A
#: backend that cannot is not guessed at: its click path stays in-page
#: (CDP ``Input.dispatchMouseEvent``, BiDi ``origin: "viewport"``), and a
#: caller that needs a physical click must supply the origin itself.
#: ``cdp`` is deliberately not listed: it exposes a ``viewport_origin()`` so
#: the refusal is specific (measured window vs. viewport), but that function
#: always raises - Chromium never states the viewport's screen position.
VIEWPORT_ORIGIN_BACKENDS = ("bidi",)

#: Backends whose ``viewport_origin()`` exists only to refuse, with the
#: evidence of what their protocol does and does not expose.
REFUSING_VIEWPORT_ORIGIN_BACKENDS = ("cdp",)


def context_around(protocol: str = DEFAULT_PROTOCOL, conn: Any = None,
                   element: Any = None) -> dict:
    """What the page says around an element: visible text, raw text, markup.

    The trust gate needs this, because a prompt injection hides next to the
    control it wants clicked rather than on it. A backend that cannot
    answer returns an empty dict rather than a guess - the caller then has
    less to scan, and says so in its own report.
    """
    backend = backend_for(protocol)
    fn = getattr(backend, "context_around", None)
    if fn is None:
        return {}
    try:
        out = fn(conn, element)
    except Exception:
        return {}
    return out if isinstance(out, dict) else {}


def viewport_origin(protocol: str = DEFAULT_PROTOCOL, conn: Any = None,
                    element: Any = None):
    """The viewport's screen corner for *protocol*, or a stated refusal."""
    backend = backend_for(protocol)
    resolver = getattr(backend, "viewport_origin", None)
    if resolver is None:
        raise MissingViewportOrigin(
            f"the {protocol!r} backend has no source for the page viewport's "
            "screen corner; its click path dispatches inside the page "
            "(no screen coordinates involved). Pass viewport_origin=(x, y) "
            "from a source that measured it, or click through the backend."
        )
    return resolver(conn, element)


def screen_point(protocol: str = DEFAULT_PROTOCOL, conn: Any = None,
                 element: Any = None, *, origin=None) -> tuple[int, int]:
    """Absolute screen pixels for *element*, using a measured origin."""
    if origin is None:
        origin = viewport_origin(protocol, conn, element)
    pair = origin.as_tuple() if hasattr(origin, "as_tuple") else origin
    return to_screen_point(element, viewport_origin=pair)
