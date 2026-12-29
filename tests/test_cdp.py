"""Tests for the CDP backend. WebSocket calls are mocked; no real browser needed."""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest

from openeyes.backends import cdp as cdpmod
from openeyes.core.coords import MissingViewportOrigin

# ---------------------------------------------------------------------------
# _make_element + scan_dom parsing
# ---------------------------------------------------------------------------

def test_make_element_parses_raw_dict():
    raw = {
        "tag": "button",
        "role": "",
        "type": "submit",
        "name": "Reset",
        "automation_id": "btnReset",
        "class_name": "btn primary",
        "bbox": {"x": 100, "y": 200, "w": 80, "h": 30},
        "center": {"x": 140, "y": 215},
        "parent_chain": ["form", "div"],
        "enabled": True,
        "visible": True,
        "focused": False,
        "value": "hello",
    }
    raw["control_type"] = cdpmod._js_control_type_map(raw)
    e = cdpmod._make_element(raw)
    assert e.backend == "cdp"
    assert e.control_type == "Button"
    assert e.name == "Reset"
    assert e.bbox.w == 80 and e.bbox.h == 30
    assert e.center.x == 140 and e.center.y == 215
    assert e.parent_chain == ["form", "div"]
    assert e.value == "hello"
    assert e.state.enabled and e.state.visible and not e.state.focused


def test_control_type_map_for_common_inputs():
    def case(tag, role="", type_="") -> str:
        return cdpmod._js_control_type_map({"tag": tag, "role": role, "type": type_})
    assert case("a") == "Hyperlink"
    assert case("a", "link") == "Hyperlink"
    assert case("button") == "Button"
    assert case("input", type_="submit") == "Button"
    assert case("input") == "Edit"
    assert case("input", type_="checkbox") == "CheckBox"
    assert case("input", type_="radio") == "RadioButton"
    assert case("textarea") == "Edit"
    assert case("select") == "ComboBox"
    assert case("div", role="checkbox") == "CheckBox"
    assert case("div", role="tab") == "Tab"
    assert case("div", role="menuitem") == "MenuItem"


def test_scan_dom_parses_js_result_into_elements():
    fake = cdpmod.CDPConnection.__new__(cdpmod.CDPConnection)
    fake._ws = MagicMock()
    fake._id = 0

    # The probe script itself filters zero-area + hidden elements before
    # returning; the JS result we mock here is what would survive that step.
    js_result = [
        {"tag": "button", "name": "OK", "role": "", "type": "",
         "bbox": {"x": 10, "y": 10, "w": 80, "h": 24},
         "center": {"x": 50, "y": 22}, "automation_id": "okBtn",
         "class_name": "btn", "parent_chain": [],
         "enabled": True, "visible": True, "focused": False,
         "text": "OK", "selector": "button"},
        {"tag": "a", "name": "More info", "role": "", "type": "",
         "bbox": {"x": 100, "y": 100, "w": 100, "h": 30},
         "center": {"x": 150, "y": 115}, "automation_id": "",
         "class_name": "", "parent_chain": [],
         "enabled": True, "visible": True, "focused": False,
         "text": "More information...", "selector": "a"},
    ]

    def fake_call(method, params=None, timeout=20.0):
        if method == "Runtime.evaluate":
            return {"result": {"value": js_result}}
        raise AssertionError(method)

    fake.call = fake_call
    out = cdpmod.scan_dom(fake, limit=10)
    assert len(out) == 2
    assert out[0].control_type == "Button" and out[0].name == "OK"
    assert out[0].automation_id == "okBtn"
    assert out[1].control_type == "Hyperlink"


def test_scan_dom_returns_empty_on_non_list():
    fake = MagicMock()
    fake.call = MagicMock(return_value={"result": {"value": "not a list"}})
    out = cdpmod.scan_dom(fake)
    assert out == []


# ---------------------------------------------------------------------------
# list_tabs / connect (HTTP + WebSocket discovery)
# ---------------------------------------------------------------------------

def test_http_get_json_leaves_host_header_to_url():
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b"[]"
    with patch.object(cdpmod.urllib.request, "urlopen", return_value=response) as open_url:
        assert cdpmod._http_get_json("http://127.0.0.1:9222/json/list") == []
    request = open_url.call_args.args[0]
    assert request.get_header("Host") is None


def test_list_targets_uses_chromium_json_list_endpoint_first():
    pages = [{"type": "page", "id": "1", "url": "about:blank"}]
    with patch.object(cdpmod, "_http_get_json", return_value=pages) as get_json:
        assert cdpmod.list_targets(9222) == pages
    get_json.assert_called_once_with("http://127.0.0.1:9222/json/list")


def test_list_targets_falls_back_when_json_list_is_not_supported():
    pages = [{"type": "page", "id": "1", "url": "about:blank"}]
    missing = HTTPError("http://127.0.0.1:9222/json/list", 404, "not found", {}, None)
    with patch.object(cdpmod, "_http_get_json", side_effect=[missing, pages]) as get_json:
        assert cdpmod.list_targets(9222) == pages
    assert [call.args[0] for call in get_json.call_args_list] == [
        "http://127.0.0.1:9222/json/list",
        "http://127.0.0.1:9222/json",
    ]


def test_list_tabs_filters_service_workers():
    pages = [
        {"type": "page", "id": "1", "url": "https://example.com",
         "title": "Example", "webSocketDebuggerUrl": "ws://1"},
        {"type": "service_worker", "id": "2", "url": "sw.js",
         "title": "", "webSocketDebuggerUrl": "ws://2"},
    ]
    with patch.object(cdpmod, "_http_get_json", return_value=pages) as m:
        got = cdpmod.list_tabs(9222)
    assert m.call_count == 1
    assert [t["id"] for t in got] == ["1"]


def test_connect_picks_first_page_when_no_filter():
    pages = [
        {"type": "page", "id": "1", "url": "https://a",
         "webSocketDebuggerUrl": "ws://x"},
        {"type": "page", "id": "2", "url": "https://b",
         "webSocketDebuggerUrl": "ws://y"},
    ]
    fake = MagicMock()
    fake.recv = MagicMock(return_value=json.dumps({"id": 1, "result": {}}))
    fake.settimeout = MagicMock()
    with patch.object(cdpmod, "_http_get_json", return_value=pages), \
         patch.object(cdpmod.websocket, "create_connection", return_value=fake):
        conn = cdpmod.connect(port=9222)
    assert conn.ws_url == "ws://x"


def test_connect_url_filter_picks_matching_tab():
    pages = [
        {"type": "page", "id": "1", "url": "https://other",
         "webSocketDebuggerUrl": "ws://x"},
        {"type": "page", "id": "2", "url": "https://target",
         "webSocketDebuggerUrl": "ws://y"},
    ]
    fake = MagicMock()
    fake.recv = MagicMock(return_value=json.dumps({"id": 1, "result": {}}))
    fake.settimeout = MagicMock()
    with patch.object(cdpmod, "_http_get_json", return_value=pages), \
         patch.object(cdpmod.websocket, "create_connection", return_value=fake):
        conn = cdpmod.connect(port=9222, url_contains="target")
    assert conn.ws_url == "ws://y"

def test_connect_url_filter_rejects_when_no_tab_matches():
    pages = [
        {"type": "page", "id": "1", "url": "https://other",
         "webSocketDebuggerUrl": "ws://x"},
        {"type": "page", "id": "2", "url": "https://another",
         "webSocketDebuggerUrl": "ws://y"},
    ]
    with patch.object(cdpmod, "_http_get_json", return_value=pages), \
         pytest.raises(cdpmod.CDPError, match="no page target matched url_contains='target'"):
        cdpmod.connect(port=9222, url_contains="target")


# ---------------------------------------------------------------------------
# click_center / type_text / focus_element
# ---------------------------------------------------------------------------

def test_click_center_sends_two_events_at_center():
    fake = MagicMock()
    fake.recv = MagicMock(side_effect=[
        json.dumps({"id": 1, "result": {"result": {"value": {
            "found": True, "covered": False, "covered_by": "", "reason": ""}}}}),
        json.dumps({"id": 2, "result": {}}),
        json.dumps({"id": 3, "result": {}}),
    ])
    fake.settimeout = MagicMock()
    from openeyes.core.schema import BBox, Center, Element
    e = Element(backend="cdp", control_type="Button", name="x",
                bbox=BBox(95, 195, 10, 10), center=Center(100, 200))
    conn = cdpmod.CDPConnection.__new__(cdpmod.CDPConnection)
    conn.ws_url = "ws://x"
    conn._id = 0
    conn._ws = fake
    report = cdpmod.click_center(conn, e)
    assert fake.send.call_count == 3
    payloads = [json.loads(c.args[0]) for c in fake.send.call_args_list]
    # The hit test comes first: the point has to be checked before a click
    # is sent to it.
    assert payloads[0]["method"] == "Runtime.evaluate"
    assert payloads[1]["method"] == "Input.dispatchMouseEvent"
    assert payloads[1]["params"]["type"] == "mousePressed"
    assert payloads[1]["params"]["x"] == 100
    assert payloads[2]["params"]["type"] == "mouseReleased"
    assert report["method"] == "mouse"


def test_a_covered_element_is_clicked_directly_and_the_cover_is_named():
    """A scrim over a control must not swallow the click."""
    conn = MagicMock()
    conn.evaluate = MagicMock(side_effect=[
        {"found": True, "covered": True, "covered_by": "div#scrim",
         "reason": "the element's centre is covered by div#scrim"},
        {"ok": True, "reason": ""},
    ])
    from openeyes.core.schema import BBox, Center, Element
    e = Element(backend="cdp", control_type="Hyperlink", name="overlay-link",
                bbox=BBox(12, 100, 60, 20), center=Center(42, 110),
                automation_id="overlay-link")
    report = cdpmod.click_center(conn, e)
    methods = [c.args[0] for c in conn.call.call_args_list]
    assert "Input.dispatchMouseEvent" not in methods
    assert report["method"] == "dom"
    assert report["covered_by"] == "div#scrim"
    assert report["clicked"] is True
    # The second evaluation is the click on the element itself.
    assert "click()" in conn.evaluate.call_args_list[1].args[0]


def test_the_click_goes_to_the_point_where_the_element_is_on_the_screen():
    """A scrolled page: the reported centre is on the page, not on screen."""
    conn = MagicMock()
    conn.evaluate = MagicMock(return_value={"found": True, "covered": False,
                                            "covered_by": "", "reason": "",
                                            "vx": 300, "vy": 120})
    from openeyes.core.schema import BBox, Center, Element
    e = Element(backend="cdp", control_type="Button", name="x",
                bbox=BBox(295, 495, 10, 10), center=Center(300, 500))
    report = cdpmod.click_center(conn, e)
    sent = conn.call.call_args_list[0].args[1]
    assert sent["x"] == 300
    assert sent["y"] == 120
    assert report["method"] == "mouse"


def test_a_hit_test_that_cannot_answer_still_clicks_through_the_pointer():
    """A probe that fails must not turn into a click that does nothing."""
    conn = MagicMock()
    conn.evaluate = MagicMock(side_effect=cdpmod.CDPError("boom"))
    from openeyes.core.schema import BBox, Center, Element
    e = Element(backend="cdp", control_type="Button", name="x",
                bbox=BBox(95, 195, 10, 10), center=Center(100, 200))
    report = cdpmod.click_center(conn, e)
    methods = [c.args[0] for c in conn.call.call_args_list]
    assert methods.count("Input.dispatchMouseEvent") == 2
    assert report["method"] == "mouse"


def test_type_text_uses_insertText_so_unicode_survives():
    conn = MagicMock()
    cdpmod.type_text(conn, "hello 你好")
    methods = [c.args[0] for c in conn.call.call_args_list]
    assert "Input.insertText" in methods
    # The full UTF-8 string was forwarded in the second positional argument.
    texts = [c.args[1].get("text") for c in conn.call.call_args_list]
    assert "hello 你好" in texts


def test_type_text_press_enter_sends_key_down_then_key_up():
    conn = MagicMock()
    cdpmod.type_text(conn, "abc", press_enter=True)
    methods = [c.args[0] for c in conn.call.call_args_list]
    assert methods.count("Input.dispatchKeyEvent") == 2
    assert "Input.insertText" in methods


def test_focus_element_returns_true_when_focused():
    conn = MagicMock()
    conn.evaluate = MagicMock(return_value={"ok": True, "tag": "input"})
    from openeyes.core.schema import BBox, Center, Element
    e = Element(backend="cdp", control_type="Edit", name="q",
                automation_id="q", class_name="",
                bbox=BBox(0, 0, 10, 10), center=Center(5, 5))
    assert cdpmod.focus_element(conn, e) is True


def test_focus_element_returns_false_on_no_match():
    conn = MagicMock()
    conn.evaluate = MagicMock(return_value={"ok": False, "msg": "no"})
    from openeyes.core.schema import BBox, Center, Element
    e = Element(backend="cdp", control_type="Edit", name="q",
                bbox=BBox(0, 0, 10, 10), center=Center(5, 5))
    assert cdpmod.focus_element(conn, e) is False


# ---------------------------------------------------------------------------
# DOM probe payload is well-formed
# ---------------------------------------------------------------------------

def test_dom_js_is_single_function_expression():
    js = cdpmod._DOM_JS.strip()
    assert js.startswith("(function")
    assert "return out" in js
    assert "querySelectorAll" in js


def test_edge_exe_finds_one_of_known_paths(monkeypatch, tmp_path):
    """At least one of the candidate Edge paths should resolve when Edge is
    actually installed. On machines without Edge the helper raises CDPError.
    """
    import os
    if os.name != "nt":
        pytest.skip("Windows Edge installation candidates only")
    paths = list(cdpmod.EDGE_CANDIDATES)
    if not any(os.path.exists(p) for p in paths):
        with pytest.raises(cdpmod.CDPError):
            cdpmod._edge_exe()
    else:
        e = cdpmod._edge_exe()
        assert e.lower().endswith("msedge.exe") or e.lower().endswith("chrome.exe")


def test_edge_exe_honors_environment_override(monkeypatch, tmp_path):
    edge = tmp_path / "custom-edge.exe"
    edge.write_bytes(b"placeholder")
    monkeypatch.setenv("EDGE_EXE", str(edge))

    assert cdpmod._edge_exe() == str(edge)


def test_edge_exe_rejects_missing_environment_override(monkeypatch, tmp_path):
    missing = tmp_path / "missing-edge.exe"
    monkeypatch.setenv("EDGE_EXE", str(missing))

    with pytest.raises(cdpmod.CDPError, match="EDGE_EXE does not point to a file"):
        cdpmod._edge_exe()


def test_edge_exe_finds_chromium_on_linux(monkeypatch):
    monkeypatch.delenv("EDGE_EXE", raising=False)
    browser = "/usr/bin/google-chrome"
    monkeypatch.setattr(cdpmod, "_browser_candidates", lambda: (browser,))
    monkeypatch.setattr(cdpmod.shutil, "which", lambda name: browser)

    assert cdpmod._edge_exe() == browser


def test_edge_exe_finds_chromium_app_bundle_on_macos(monkeypatch):
    monkeypatch.delenv("EDGE_EXE", raising=False)
    candidates = cdpmod._browser_candidates(windows=False, platform_name="darwin")
    edge_bundle = next(
        str(candidate).replace("\\", "/") for candidate in candidates
        if str(candidate).replace("\\", "/").endswith(
            "/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
    )
    monkeypatch.setattr(cdpmod, "_browser_candidates", lambda: (edge_bundle,))
    monkeypatch.setattr(cdpmod.shutil, "which", lambda _candidate: edge_bundle)

    assert cdpmod._edge_exe() == edge_bundle


# ---------------------------------------------------------------------------
# launch_edge: bounded diagnostic + stale-lock fallback
# ---------------------------------------------------------------------------

class _FakeProc:
    def __init__(self, *, exited: bool, pid: int = 24001):
        self._exited = exited
        self.pid = pid
        self.terminate = MagicMock()
        self.wait = MagicMock()

    def poll(self):
        return 0 if self._exited else None


def _patch_launch(monkeypatch, tmp_path, *, list_tabs_side):
    monkeypatch.setattr(cdpmod, "_edge_exe", lambda: str(tmp_path / "edge.exe"))
    monkeypatch.setattr(cdpmod, "list_tabs", MagicMock(side_effect=list_tabs_side))
    clock = {"v": 0.0}
    monkeypatch.setattr(cdpmod.time, "time", lambda: clock["v"])
    monkeypatch.setattr(cdpmod.time, "sleep", lambda s, *a, **k: clock.__setitem__("v", clock["v"] + s))


def test_launch_edge_diagnostic_when_cdp_never_exposes(monkeypatch, tmp_path):
    _patch_launch(monkeypatch, tmp_path, list_tabs_side=ConnectionError("refused"))
    fake_proc = _FakeProc(exited=True)
    monkeypatch.setattr(cdpmod.subprocess, "Popen", MagicMock(return_value=fake_proc))
    profile = tmp_path / "openeyes-edge"
    with pytest.raises(cdpmod.CDPError) as ei:
        cdpmod.launch_edge(port=9333, profile_dir=profile, seed=False, wait_ms=1, retries=0)
    msg = str(ei.value)
    assert "Edge did not expose CDP" in msg
    assert "port=9333" in msg
    assert "process=exited" in msg
    assert "last_error=" in msg


def test_launch_edge_reports_process_alive_and_terminates(monkeypatch, tmp_path):
    _patch_launch(monkeypatch, tmp_path, list_tabs_side=ConnectionError("refused"))
    fake_proc = _FakeProc(exited=False)
    monkeypatch.setattr(cdpmod.subprocess, "Popen", MagicMock(return_value=fake_proc))
    profile = tmp_path / "openeyes-edge"
    with pytest.raises(cdpmod.CDPError) as ei:
        cdpmod.launch_edge(port=9333, profile_dir=profile, seed=False, wait_ms=1, retries=1)
    assert "process=alive" in str(ei.value)
    fake_proc.terminate.assert_called_once()
    fake_proc.wait.assert_called_once()


def test_launch_edge_retries_after_clearing_stale_singleton_lock(monkeypatch, tmp_path):
    _patch_launch(monkeypatch, tmp_path, list_tabs_side=ConnectionError("refused"))
    fake_proc = _FakeProc(exited=True)
    popen = MagicMock(return_value=fake_proc)
    monkeypatch.setattr(cdpmod.subprocess, "Popen", popen)
    profile = tmp_path / "openeyes-edge"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "SingletonLock").write_bytes(b"x")
    with pytest.raises(cdpmod.CDPError):
        cdpmod.launch_edge(port=9333, profile_dir=profile, seed=False, wait_ms=1, retries=1)
    # bounded single retry happened after the process exited early
    assert popen.call_count == 2
    # stale lock was cleared before the retry
    assert not (profile / "SingletonLock").exists()


def test_launch_edge_no_retry_when_process_alive(monkeypatch, tmp_path):
    _patch_launch(monkeypatch, tmp_path, list_tabs_side=ConnectionError("refused"))
    fake_proc = _FakeProc(exited=False)
    popen = MagicMock(return_value=fake_proc)
    monkeypatch.setattr(cdpmod.subprocess, "Popen", popen)
    profile = tmp_path / "openeyes-edge"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "SingletonLock").write_bytes(b"x")
    with pytest.raises(cdpmod.CDPError):
        cdpmod.launch_edge(port=9333, profile_dir=profile, seed=False, wait_ms=1, retries=1)
    # still-alive process: no retry, lock untouched
    assert popen.call_count == 1
    assert (profile / "SingletonLock").exists()


def test_profile_is_disposable_true_under_temp(tmp_path):
    assert cdpmod._profile_is_disposable(tmp_path) is True


def test_profile_is_disposable_false_outside_temp():
    outside_temp = cdpmod.Path(cdpmod.tempfile.gettempdir()).resolve().parent / "openeyes-fake-profile"
    assert cdpmod._profile_is_disposable(outside_temp) is False


def test_clear_singleton_locks_removes_only_lock_files(tmp_path):
    d = tmp_path / "prof"
    d.mkdir()
    for name in cdpmod._SINGLETON_LOCK_NAMES:
        (d / name).write_bytes(b"x")
    keeper = d / "Preferences"
    keeper.write_bytes(b"keep")
    removed = cdpmod._clear_singleton_locks(d)
    assert set(removed) == set(cdpmod._SINGLETON_LOCK_NAMES)
    for name in cdpmod._SINGLETON_LOCK_NAMES:
        assert not (d / name).exists()
    assert keeper.exists()


def test_launch_edge_surfaces_exit_code_on_early_exit(monkeypatch, tmp_path):
    _patch_launch(monkeypatch, tmp_path, list_tabs_side=ConnectionError("refused"))
    fake_proc = _FakeProc(exited=True)
    monkeypatch.setattr(cdpmod.subprocess, "Popen", MagicMock(return_value=fake_proc))
    profile = tmp_path / "openeyes-edge"
    with pytest.raises(cdpmod.CDPError) as ei:
        cdpmod.launch_edge(port=9333, profile_dir=profile, seed=False, wait_ms=1, retries=0)
    msg = str(ei.value)
    assert "exit_code=0" in msg


def test_diagnose_launch_includes_exit_code_and_stderr_tail(tmp_path):
    proc = _FakeProc(exited=True)
    msg = cdpmod._diagnose_launch(proc, 9333, tmp_path, ConnectionError("refused"),
                                  proc_exited=True, exit_code=42,
                                  stderr_tail="another instance is running")
    assert "exit_code=42" in msg
    assert "stderr_tail=another instance is running" in msg
    assert "last_error=" in msg


def test_read_stderr_tail_returns_empty_for_missing_file(tmp_path):
    assert cdpmod._read_stderr_tail(str(tmp_path / "nope.err")) == ""


def test_read_stderr_tail_truncates_long_output(tmp_path):
    p = tmp_path / "long.err"
    p.write_text("x" * 1000, encoding="utf-8")
    tail = cdpmod._read_stderr_tail(str(p), max_chars=40)
    assert tail.startswith("...")
    assert len(tail) <= 44


def test_window_bounds_is_none_when_a_page_session_cannot_see_the_window():
    """Edge 152 answers ``Browser window not found`` on a page session."""
    conn = MagicMock()
    conn.call = MagicMock(side_effect=cdpmod.CDPError(
        "Browser.getWindowForTarget: Browser window not found"))

    assert cdpmod.window_bounds(conn) is None


def test_window_bounds_reads_the_window_the_browser_reports():
    conn = MagicMock()
    conn.call = MagicMock(side_effect=[
        {"windowId": 7},
        {"bounds": {"left": 100, "top": 80, "width": 702, "height": 522}},
    ])

    assert cdpmod.window_bounds(conn) == {"left": 100, "top": 80,
                                         "width": 702, "height": 522}


def test_viewport_origin_refuses_and_leaves_the_click_path_alone():
    conn = MagicMock()
    conn.evaluate = MagicMock(return_value={
        "screenX": 100, "screenY": 80, "outerWidth": 702,
        "outerHeight": 522, "innerWidth": 680, "innerHeight": 430,
        "dpr": 1.3020833730697632})
    conn.call = MagicMock(side_effect=cdpmod.CDPError("no window"))

    with pytest.raises(MissingViewportOrigin):
        cdpmod.viewport_origin(conn)

    # the probe is read-only: nothing is dispatched, nothing is clicked
    assert [c.args[0] for c in conn.call.call_args_list] == [
        "Browser.getWindowForTarget"]
    assert conn.evaluate.call_count == 1
    assert "screenX" in conn.evaluate.call_args.args[0]
