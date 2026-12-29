"""

Drive any Chromium browser over its remote-debugging WebSocket. Mirrors the
shape of openeyes.backends.uia so the rest of OpenEyes stays
backend-agnostic. The DOM probe is used so LLM never has to read pixels.

"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import websocket

from openeyes.backends.dom_probe import (
    CONTEXT_JS,
    FIND_BY_SELECTOR_JS,
    control_type_map,
    dom_js,
    make_element,
    selector_for,
)
from openeyes.core.coords import MissingViewportOrigin
from openeyes.core.schema import BBox, Center, Element
from openeyes.core.viewport import cdp_origin_message

# Connection constants
CDP_DEFAULT_PORT = 9222
CDP_LOCALHOST = "127.0.0.1"

EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
LINUX_BROWSER_COMMANDS = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "brave-browser",
)
MACOS_BROWSER_APPS = (
    ("Microsoft Edge.app", "Microsoft Edge"),
    ("Google Chrome.app", "Google Chrome"),
    ("Chromium.app", "Chromium"),
    ("Brave Browser.app", "Brave Browser"),
)


def _env_path(var: str, default: Path) -> Path:
    """Read a directory from the environment, tolerating a stripped env.

    Sandboxes, CI runners and some launchers inherit an environment where
    LOCALAPPDATA / TEMP are absent. `Path(None)` raises TypeError at import
    time, which used to take down every consumer of this module (including
    the MCP server) before it could run a single command.
    """
    raw = (os.environ.get(var) or "").strip()
    return Path(raw) if raw else default


def _browser_data_root() -> Path:
    """Return the native Chromium user-data root for this platform."""
    if os.name == "nt":
        return _env_path("LOCALAPPDATA", Path.home() / "AppData" / "Local")
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return _env_path("XDG_CONFIG_HOME", Path.home() / ".config")


def _macos_browser_candidates() -> tuple[Path, ...]:
    """Return executable paths inside common Chromium-family app bundles."""
    roots = (Path("/Applications"), Path.home() / "Applications")
    return tuple(
        root / app / "Contents" / "MacOS" / executable
        for root in roots
        for app, executable in MACOS_BROWSER_APPS
    )


def _browser_candidates(*, windows: bool | None = None,
                        platform_name: str | None = None) -> tuple[str | Path, ...]:
    """Return browser candidates for the requested host platform."""
    windows = os.name == "nt" if windows is None else windows
    platform_name = sys.platform if platform_name is None else platform_name
    if windows:
        return EDGE_CANDIDATES
    if platform_name == "darwin":
        return (*_macos_browser_candidates(), *LINUX_BROWSER_COMMANDS)
    return LINUX_BROWSER_COMMANDS


if os.name == "nt":
    EDGE_USER_DATA_LIVE = (
        _browser_data_root() / "Microsoft" / "Edge" / "User Data"
    )
elif sys.platform == "darwin":
    EDGE_USER_DATA_LIVE = _browser_data_root() / "Microsoft Edge"
else:
    EDGE_USER_DATA_LIVE = _browser_data_root() / "google-chrome"

DEFAULT_USER_DIR = _env_path("TEMP", Path(tempfile.gettempdir())) / "openeyes-edge"
if os.name != "nt":
    DEFAULT_USER_DIR = Path(tempfile.gettempdir()) / "openeyes-browser"


class CDPError(RuntimeError):
    """Raised when CDP returns an error or the socket breaks."""


def _edge_exe() -> str:
    override = os.environ.get("EDGE_EXE")
    if override:
        path = Path(override).expanduser()
        if path.is_file():
            return str(path)
        raise CDPError("EDGE_EXE does not point to a file: " + override)
    for cand in _browser_candidates():
        found = shutil.which(cand)
        if found:
            return found
        if Path(cand).is_file():
            return str(cand)
    family = "Edge" if os.name == "nt" else "Chrome / Chromium / Edge"
    raise CDPError(
        f"{family} not found. Set EDGE_EXE env or install a Chromium browser."
    )


def _http_get_json(url: str, timeout: float = 5.0) -> Any:
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", errors="replace")
        if not raw.strip():
            return None
        if raw.startswith("\ufeff"):
            raw = raw.lstrip("\ufeff")
        return json.loads(raw)

# ===== Connection wrapper =====


class CDPConnection:
    """A single CDP WebSocket connection to one DevTools target."""

    def __init__(self, ws_url: str, *, timeout: float = 30.0) -> None:
        self.ws_url = ws_url
        self._id = 0
        self._ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)

    def call(self, method: str, params=None, timeout: float = 20.0) -> Any:
        self._id += 1
        msg_id = self._id
        self._ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        self._ws.settimeout(timeout)
        while True:
            raw = self._ws.recv()
            if not raw:
                raise CDPError("empty recv for " + method)
            obj = json.loads(raw)
            if obj.get("id") == msg_id:
                if "error" in obj:
                    raise CDPError(method + ": " + str(obj["error"]))
                return obj.get("result", {})

    def evaluate(self, expression: str, await_promise: bool = False, timeout: float = 20.0) -> Any:
        out = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": await_promise}, timeout=timeout)
        result = out.get("result", {})
        if "exceptionDetails" in out:
            text = out["exceptionDetails"].get("text", "unknown")
            raise CDPError("Runtime.evaluate failed: " + text)
        return result.get("value")

    def navigate(self, url: str, wait_ms: int = 600) -> None:
        self.call("Page.enable")
        self.call("Page.navigate", {"url": url})
        time.sleep(wait_ms / 1000.0)

    def current_url(self) -> str:
        v = self.evaluate("location.href")
        return v if isinstance(v, str) else ""

    def page_title(self) -> str:
        v = self.evaluate("document.title")
        return v if isinstance(v, str) else ""

# ===== Discovery / connection =====


def list_targets(port: int = CDP_DEFAULT_PORT):
    base_url = "http://" + CDP_LOCALHOST + ":" + str(port)
    for path in ("/json/list", "/json"):
        try:
            targets = _http_get_json(base_url + path)
        except HTTPError as exc:
            if exc.code in {404, 405}:
                continue
            raise
        if isinstance(targets, list) and targets:
            return targets
    return []


def list_tabs(port: int = CDP_DEFAULT_PORT):
    return [t for t in list_targets(port) if t.get("type") == "page"]


def connect(port: int = CDP_DEFAULT_PORT, url_contains=None, tab_index: int = 0, timeout: float = 30.0):
    """Open a WebSocket to a running Chromium debug port."""
    pages = list_tabs(port)
    if not pages:
        raise CDPError("no page targets on port " + str(port))
    chosen = None
    if url_contains:
        for p in pages:
            if url_contains in (p.get("url") or ""):
                chosen = p
                break
        if chosen is None:
            raise CDPError(
                "no page target matched url_contains="
                + repr(url_contains)
                + "; available URLs: "
                + ", ".join(repr(p.get("url") or "") for p in pages)
            )
    if chosen is None:
        chosen = pages[max(0, min(tab_index, len(pages) - 1))]
    ws = chosen.get("webSocketDebuggerUrl")
    if not ws:
        raise CDPError("target has no webSocketDebuggerUrl")
    if ws.startswith("ws://127.0.0.1/") or ws.startswith("ws://localhost/"):
        ws = ws.replace("ws://127.0.0.1/", "ws://127.0.0.1:" + str(port) + "/", 1)
        ws = ws.replace("ws://localhost/", "ws://127.0.0.1:" + str(port) + "/", 1)
    return CDPConnection(ws, timeout=timeout)

# ===== Edge launcher =====


_PROFILE_SEED_FILES = (
    "Preferences", "Secure Preferences", "Cookies", "Login Data",
    "Web Data", "History",
)
_PROFILE_SEED_DIRS = (
    "Network", "Local Storage", "Session Storage", "IndexedDB",
)


def _copy_file(src, dst) -> bool:
    try:
        if not src.exists():
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return True
    except OSError:
        return False


def _copy_dir(src, dst) -> bool:
    if not src.exists():
        return False
    try:
        dst.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst, dirs_exist_ok=True)
        return True
    except OSError:
        return False


def seed_user_data(target, profile: str = "Default") -> None:
    """Copy live Edge session slices into a temp userDataDir."""
    target.mkdir(parents=True, exist_ok=True)
    _copy_file(EDGE_USER_DATA_LIVE / "Local State", target / "Local State")
    src_prof = EDGE_USER_DATA_LIVE / profile
    dst_prof = target / profile
    if src_prof.exists():
        dst_prof.mkdir(parents=True, exist_ok=True)
        for name in _PROFILE_SEED_FILES:
            _copy_file(src_prof / name, dst_prof / name)
        for name in _PROFILE_SEED_DIRS:
            _copy_dir(src_prof / name, dst_prof / name)


_SINGLETON_LOCK_NAMES = ("SingletonLock", "SingletonCookie", "SingletonSocket")


def _profile_is_disposable(profile_dir: Path) -> bool:
    """True when profile_dir lives under the system TEMP tree (safe to scrub).

    Only disposable profile dirs (the default temp user-data-dir or anything
    under %TEMP%) are ever touched by the stale-lock fallback; the live Edge
    profile is never modified.
    """
    try:
        temp = os.environ.get("TEMP") or os.environ.get("TMP") or ""
        if not temp:
            return False
        temp_root = Path(temp).resolve()
        resolved = profile_dir.resolve()
        return resolved == temp_root or temp_root in resolved.parents
    except OSError:
        return False


def _stale_singleton_locks(profile_dir: Path) -> list:
    """Return the Chromium singleton lock names present in profile_dir."""
    out = []
    for name in _SINGLETON_LOCK_NAMES:
        lock = profile_dir / name
        try:
            if lock.is_symlink() or lock.exists():
                out.append(name)
        except OSError:
            pass
    return out


def _clear_singleton_locks(profile_dir: Path) -> list:
    """Remove stale Chromium singleton lock files from a disposable profile dir."""
    removed = []
    for name in _SINGLETON_LOCK_NAMES:
        lock = profile_dir / name
        try:
            if lock.is_symlink() or lock.exists():
                lock.unlink()
                removed.append(name)
        except OSError:
            pass
    return removed


def _read_stderr_tail(path, max_chars=300) -> str:
    """Best-effort short tail of a captured Edge stderr temp file.

    Only read after the spawned process has exited so the file is quiescent;
    never used to block a live process. Returns "" on any I/O trouble.
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return ""
    if not data:
        return ""
    try:
        text = data.decode("utf-8", errors="replace").strip()
    except Exception:
        return ""
    if len(text) > max_chars:
        text = "..." + text[-max_chars:]
    return text


def _diagnose_launch(proc, port, profile_dir, last_err, *, proc_exited, exit_code=None, stderr_tail="") -> str:
    """Build a bounded diagnostic string for a failed CDP launch."""
    parts = ["port=" + str(port)]
    parts.append("process=" + ("exited" if proc_exited else "alive"))
    if proc_exited and exit_code is not None:
        parts.append("exit_code=" + str(exit_code))
    if last_err is not None:
        parts.append("last_error=" + repr(last_err))
    if stderr_tail:
        parts.append("stderr_tail=" + stderr_tail)
    locks = _stale_singleton_locks(profile_dir)
    if locks:
        parts.append("stale_locks=" + ",".join(locks))
    return "; ".join(parts)


def launch_edge(*, port: int = CDP_DEFAULT_PORT, url=None, profile_dir=None, seed: bool = True, headless: bool = False, wait_ms: int = 4500, retries: int = 1) -> dict:
    """Launch a dedicated Edge with remote debugging enabled.

    On failure the raised CDPError carries a bounded diagnostic (process
    state, exit code, captured stderr tail, last connection error, and any stale Chromium singleton locks in
    the profile dir) so a failed launch on a dedicated port (e.g. 9333) can
    be diagnosed without a second tool. When the spawned process exits early
    and the profile dir is disposable (under %TEMP%), a single bounded retry
    clears stale singleton locks before re-launching, so a crashed prior
    launch does not wedge the requested port. Disposable cleanup is
    preserved: only lock files inside the temp profile dir are touched, and
    the spawned process is best-effort terminated when it never opened CDP.
    """
    profile_dir = Path(profile_dir or DEFAULT_USER_DIR)
    attempts = 1 + max(0, retries)
    last_msg = "Edge did not expose CDP within " + str(wait_ms) + "ms"
    for attempt in range(attempts):
        if attempt > 0 and _profile_is_disposable(profile_dir):
            _clear_singleton_locks(profile_dir)
        if seed:
            seed_user_data(profile_dir)
        profile_dir.mkdir(parents=True, exist_ok=True)
        args = [
            _edge_exe(),
            "--remote-debugging-port=" + str(port),
            "--remote-allow-origins=*",
            "--user-data-dir=" + str(profile_dir),
            "--profile-directory=Default",
            "--no-first-run", "--no-default-browser-check",
            "--ignore-certificate-errors",
            "--disable-features=Translate,InfinitePrefetch",
            "--no-sandbox",
        ]
        if headless:
            args.append("--headless=new")
        if url:
            args.append(url)
        # Capture Edge's own stderr to a temp file so an early-exit failure
        # (process=exited) can surface *why* Edge quit, not just that it did.
        # noqa comment: the handle stays open - Popen writes into it
        err_fh = tempfile.NamedTemporaryFile(  # noqa: SIM115
            delete=False, suffix="-openeyes-edge.err", prefix="oe-")
        err_path = err_fh.name
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=err_fh, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        deadline = time.time() + max(5.0, wait_ms / 1000.0)
        last_err = None
        tail = ""
        try:
            while time.time() < deadline:
                try:
                    list_tabs(port)
                    return {"port": port, "pid": proc.pid, "profile_dir": str(profile_dir)}
                except Exception as e:
                    last_err = e
                    time.sleep(0.4)
        finally:
            with contextlib.suppress(Exception):
                err_fh.close()
            tail = _read_stderr_tail(err_path)
            with contextlib.suppress(OSError):
                os.unlink(err_path)
        rc = proc.poll()
        proc_exited = rc is not None
        diag = _diagnose_launch(proc, port, profile_dir, last_err, proc_exited=proc_exited, exit_code=rc, stderr_tail=tail)
        try:
            if not proc_exited:
                proc.terminate()
                proc.wait(timeout=2.0)
        except Exception:
            pass
        last_msg = "Edge did not expose CDP within " + str(wait_ms) + "ms [" + diag + "]"
        # Bounded fallback: retry only when the process exited early (the
        # classic singleton-reuse / stale-lock failure) and the profile dir
        # is disposable. A still-alive process that simply never opened CDP
        # is left to the diagnostic, not a retry.
        if attempt + 1 < attempts and proc_exited and _profile_is_disposable(profile_dir):
            continue
        raise CDPError(last_msg)
    raise CDPError(last_msg)
#: The DOM probe lives in :mod:`openeyes.backends.dom_probe` so the CDP and
#: BiDi backends agree on what an interactive element is. Both report
#: viewport coordinates - where the element is on the screen - so a caller
#: that switches protocols sees the same numbers, and those are the numbers
#: a pointer action needs. (The CDP backend used to report document
#: coordinates, scroll included; the page position and the screen position
#: are as far apart as the scroll, and the two backends disagreed.)
_DOM_JS = dom_js("viewport")


def _make_element(raw: dict) -> Element:
    return make_element(raw, backend="cdp")


def _js_control_type_map(raw: dict) -> str:
    """Same labels as the JS probe - keeps tests independent of JS."""
    return control_type_map(raw)


def scan_dom(conn, *, filter_url_contains=None, limit: int = 500) -> list:
    raw = conn.evaluate(_DOM_JS)
    if not isinstance(raw, list):
        return []
    out = []
    for r in raw[:limit]:
        r2 = dict(r)
        r2["control_type"] = _js_control_type_map(r)
        out.append(_make_element(r2))
    return out

# ===== Viewport origin (deliberately not answered) =====

#: What Chromium will say about the *window*. ``screenX``/``screenY`` are
#: the window's left/top in CSS pixels relative to the screen, ``outerWidth``
#: /``outerHeight`` its size, ``innerWidth``/``innerHeight`` the viewport's
#: size. The protocol has no field for the offset between the window edge and
#: the page viewport, so this probe cannot produce the viewport's corner - it
#: only collects what the page *did* say, for the refusal message.
VIEWPORT_ORIGIN_JS = """(function() {
  var vv = window.visualViewport;
  return {
    screenX: (typeof window.screenX === "number") ? window.screenX : null,
    screenY: (typeof window.screenY === "number") ? window.screenY : null,
    outerWidth: (typeof window.outerWidth === "number") ? window.outerWidth : null,
    outerHeight: (typeof window.outerHeight === "number") ? window.outerHeight : null,
    innerWidth: (typeof window.innerWidth === "number") ? window.innerWidth : null,
    innerHeight: (typeof window.innerHeight === "number") ? window.innerHeight : null,
    dpr: (typeof window.devicePixelRatio === "number") ? window.devicePixelRatio : null,
    vvOffsetTop: vv ? vv.offsetTop : null,
    fullscreen: !!(document.fullscreenElement || document.webkitFullscreenElement),
    displayModeFullscreen: window.matchMedia
      ? window.matchMedia("(display-mode: fullscreen)").matches : false
  };
})()"""


def window_bounds(conn) -> dict | None:
    """Best-effort ``Browser.getWindowBounds``, for diagnostics only.

    A page-level session is often refused with ``Browser window not found``
    (measured on Edge 152), so this returns ``None`` rather than raising: the
    refusal that follows does not depend on it.
    """
    try:
        info = conn.call("Browser.getWindowForTarget", {}, timeout=5.0)
        window_id = info.get("windowId") if isinstance(info, dict) else None
        if window_id is None:
            return None
        bounds = conn.call("Browser.getWindowBounds",
                           {"windowId": window_id}, timeout=5.0)
    except (CDPError, AttributeError, TypeError):
        return None
    got = bounds.get("bounds") if isinstance(bounds, dict) else None
    return got if isinstance(got, dict) else None


def viewport_origin(conn, element=None):
    """Refuse: Chromium reports the window, never the viewport's corner.

    Every CDP field that looks like a candidate is the *window's*: the page
    reports ``screenX``/``screenY`` for it, and ``innerWidth``/``innerHeight``
    only size the viewport. Measured against pixels (see
    :mod:`openeyes.core.viewport` and ``docs/architecture.md``), the viewport
    sat 15 px right of and 105 px below the window's top-left, while
    ``outerHeight - innerHeight`` predicted 120 px - so subtracting that
    difference is the estimate tier this project refuses.

    ``Input.dispatchMouseEvent`` (the click path this backend already uses)
    takes viewport-relative coordinates and needs no screen origin, which is
    why refusing here costs a caller nothing but a wrong click.
    """
    report = None
    detail = ""
    try:
        report = conn.evaluate(VIEWPORT_ORIGIN_JS, timeout=5.0)
    except CDPError as exc:
        detail = "Runtime.evaluate failed: " + str(exc)
    raise MissingViewportOrigin(
        cdp_origin_message(report, bounds=window_bounds(conn), detail=detail)
    )


# ===== Actuation (CDP Input domain) =====

def _evaluate_click_js(conn, template: str, sel: str, x: int, y: int) -> dict:
    """Run one click probe in the page and return its answer (or nothing)."""
    expr = (template
            .replace("arguments[0]", repr(sel))
            .replace("arguments[1]", str(int(x)))
            .replace("arguments[2]", str(int(y))))
    try:
        out = conn.evaluate(expr)
    except CDPError:
        return {}
    return out if isinstance(out, dict) else {}


def click_center(conn, element: Element) -> dict:
    """Click the element's centre; fall back to a DOM click if it is covered.

    A page can put a transparent scrim over a control: the element is
    there, the scan reports it, and a coordinate click lands on the scrim
    instead of the control. Then the click is made on the element itself,
    and the report says so - a click that did not go through the pointer is
    not the same thing as one that did, and the caller has to be able to
    tell the two apart.

    The report says which way it went: ``method`` is "mouse" or "dom",
    with the covering element and the reason when it was not a mouse click.
    """
    cx, cy = element.center.x, element.center.y
    sel = selector_for(element)
    probe = _evaluate_click_js(conn, _HIT_TEST_JS, sel, cx, cy)
    if probe.get("covered"):
        outcome = _evaluate_click_js(conn, _DOM_CLICK_JS, sel, cx, cy)
        return {"method": "dom", "clicked": bool(outcome.get("ok")),
                "covered_by": probe.get("covered_by", ""),
                "reason": probe.get("reason", "")}
    # The click goes to the point where the element is on the screen. The
    # scan reports viewport coordinates now; the hit test re-reads the
    # element's live centre, so a page that scrolled between the scan and
    # the click still lands on the control.
    px = probe.get("vx", cx)
    py = probe.get("vy", cy)
    common = {"x": float(px), "y": float(py), "button": "left", "clickCount": 1, "buttons": 1}
    conn.call("Input.dispatchMouseEvent", {"type": "mousePressed", **common})
    time.sleep(0.02)
    conn.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": float(px), "y": float(py), "button": "left", "clickCount": 1, "buttons": 0})
    return {"method": "mouse", "clicked": True, "covered_by": "",
            "reason": probe.get("reason", "")}


def click_xy(conn, x: int, y: int) -> None:
    click_center(conn, Element(backend="cdp", control_type="Point", name="", bbox=BBox(x - 5, y - 5, 10, 10), center=Center(x, y)))


#: Focus by selector. The element is found the way the DOM probe found it -
#: through open shadow roots and same-origin frames - so a control inside
#: either can be focused the same way a light-DOM one is. A cross-origin
#: frame answers null for its contentDocument and is left alone: the page
#: cannot reach into it either.
_FOCUS_JS_TMPL = """(function(sel, wantX, wantY) {
  var __openeyes = """ + FIND_BY_SELECTOR_JS + """;
  var hit = __openeyes.find(sel, wantX, wantY);
  if (!hit) return {ok:false, msg:"no element"};
  var el = hit.el;
  try { el.focus(); } catch (e) {}
  if (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable) {
    try { el.setSelectionRange && el.setSelectionRange(el.value ? el.value.length : 0, el.value ? el.value.length : 0); } catch (e) {}
  }
  return {ok:true, tag: el.tagName.toLowerCase()};
})(arguments[0], arguments[1], arguments[2])"""

#: Hit test the click point. The point is the element's own centre, so the
#: test needs no page offsets; and the element is found the way the probe
#: found it, so the test runs in the document the element lives in - the
#: top one, or a same-origin frame.
_HIT_TEST_JS = """(function(sel, wantX, wantY) {
  var __openeyes = """ + FIND_BY_SELECTOR_JS + """;
  var hit = __openeyes.find(sel, wantX, wantY);
  if (!hit) return {found: false, covered: false, covered_by: "", reason: "the element is not in the page any more"};
  var el = hit.el;
  var r = el.getBoundingClientRect();
  var top = null;
  try { top = hit.doc.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); } catch (e) { top = null; }
  // The point to click: the element's centre where it is on the screen,
  // read live - the same viewport space the scan reports.
  var vx = hit.vx, vy = hit.vy;
  if (!top) return {found: true, covered: true, covered_by: "(nothing)", reason: "nothing is at the element's centre", vx: vx, vy: vy};
  if (top === el || (el.contains && el.contains(top))) {
    return {found: true, covered: false, covered_by: "", reason: "", vx: vx, vy: vy};
  }
  return {found: true, covered: true, covered_by: __openeyes.label(top),
          reason: "the element's centre is covered by " + __openeyes.label(top),
          vx: vx, vy: vy};
})(arguments[0], arguments[1], arguments[2])"""

#: Click the element itself, in the page's own JavaScript. This is the
#: fallback for a covered element: a coordinate click would land on
#: whatever is on top, and the caller has to be told that is what happened.
_DOM_CLICK_JS = """(function(sel, wantX, wantY) {
  var __openeyes = """ + FIND_BY_SELECTOR_JS + """;
  var hit = __openeyes.find(sel, wantX, wantY);
  if (!hit) return {ok: false, reason: "the element is not in the page any more"};
  try { hit.el.click(); } catch (e) { return {ok: false, reason: "the element refused the click: " + e}; }
  return {ok: true, reason: ""};
})(arguments[0], arguments[1], arguments[2])"""


def focus_element(conn, element: Element) -> bool:
    sel = selector_for(element)
    expr = (_FOCUS_JS_TMPL
            .replace("arguments[0]", repr(sel))
            .replace("arguments[1]", str(int(element.center.x)))
            .replace("arguments[2]", str(int(element.center.y))))
    out = conn.evaluate(expr)
    return bool(isinstance(out, dict) and out.get("ok"))


def type_text(conn, text: str, element=None, press_enter: bool = False) -> None:
    if element is not None:
        if not focus_element(conn, element):
            raise CDPError("could not focus element: " + repr(element.name))
        # Best-effort clear of text-like controls. Inside a shadow root the
        # active element is the host, and inside a frame it is the frame
        # element, so dig for the focused control itself.
        conn.evaluate(
            "(function(){"
            "var e=document.activeElement;"
            "for(var i=0;i<8&&e;i++){"
            "if(e.shadowRoot&&e.shadowRoot.activeElement){e=e.shadowRoot.activeElement;continue;}"
            "var t=e.tagName?e.tagName.toLowerCase():\"\";"
            "if(t===\"iframe\"||t===\"frame\"){"
            "var d=null;try{d=e.contentDocument;}catch(err){d=null;}"
            "if(d&&d.activeElement){e=d.activeElement;continue;}"
            "}"
            "break;"
            "}"
            "if(e&&(e.value!==undefined)){e.value=\"\";}"
            "return true;})()")
    conn.call("Input.insertText", {"text": text})
    if press_enter:
        conn.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
        conn.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})


def scroll(conn, dx: int = 0, dy: int = 200) -> None:
    common = {"x": 200, "y": 200, "button": "middle", "clickCount": 1, "buttons": 0}
    conn.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "deltaX": dx, "deltaY": dy, **common})


def screenshot(conn, out_path: str) -> str:
    data = conn.call("Page.captureScreenshot", {"format": "png"})
    png = base64.b64decode(data["data"])
    p = Path(out_path).absolute()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(png)
    return str(p)


def exec_js(conn, expression: str, await_promise: bool = False,
            timeout: float = 20.0) -> Any:
    """Run *expression* inside the page and return its value.

    The code-first escape hatch.  A fixed verb set can only express what
    somebody modelled; a loop, a conditional, or a widget the harness
    never saw cannot be expressed at all.  Handing the caller the page's
    own JavaScript keeps that decision with the caller.

    The value comes back by value (no remote object handle), so a caller
    can keep the result as plain JSON.
    """
    return conn.evaluate(expression, await_promise=await_promise,
                         timeout=timeout)
def context_around(conn, element: Element) -> dict:
    """What the page says around an element - visible text, raw text, markup.

    The trust gate needs the context, not the label: a prompt injection
    hides next to the button it wants clicked, and often not on it. The raw
    text carries the parts a human never sees (display:none, comments),
    because that is where the attack lives.
    """
    cx, cy = element.center.x, element.center.y
    sel = selector_for(element)
    expr = (CONTEXT_JS
            .replace("arguments[0]", repr(sel))
            .replace("arguments[1]", str(int(cx)))
            .replace("arguments[2]", str(int(cy))))
    try:
        out = conn.evaluate(expr)
    except CDPError:
        return {}
    return out if isinstance(out, dict) else {}


