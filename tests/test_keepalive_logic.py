"""Tests for the Any VPN keepalive decision logic and the new selector fields."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from openeyes.core.schema import BBox, Center, Element
from openeyes.core.selector import find_elements

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "examples" / "anyvpn_keepalive.py"


def _load_keepalive():
    """Load examples/anyvpn_keepalive.py as a module (it is not a package)."""
    spec = importlib.util.spec_from_file_location("anyvpn_keepalive", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pytestmark = pytest.mark.skipif(sys.platform != "win32",
                                reason="the keepalive example targets Windows")


@pytest.fixture(scope="module")
def kv():
    return _load_keepalive()


# ------------------------------------------------------------ countdown ---
def test_parse_countdown_reads_minutes_and_seconds(kv):
    assert kv.parse_countdown("0:18 left - click to reset") == 18
    assert kv.parse_countdown("1:05 left - click to reset") == 65
    assert kv.parse_countdown("0:00 left - click to reset") == 0


def test_parse_countdown_without_timer_is_none(kv):
    assert kv.parse_countdown("click to reset") is None
    assert kv.parse_countdown("") is None
    assert kv.parse_countdown(None) is None


def test_parse_countdown_ignores_case(kv):
    assert kv.parse_countdown("0:07 LEFT - click to reset") == 7


# ------------------------------------------------------- renewal window ---
def test_should_renew_only_inside_the_window(kv):
    assert kv.should_renew(9, 10) is True
    assert kv.should_renew(10, 10) is True
    assert kv.should_renew(11, 10) is False
    assert kv.should_renew(None, 10) is False


def test_seconds_until_due(kv):
    assert kv.seconds_until_due(19, 10) == 9.0
    assert kv.seconds_until_due(10, 10) == 0.0
    assert kv.seconds_until_due(3, 10) == 0.0
    assert kv.seconds_until_due(None, 10) == 0.0


# ------------------------------------------------------------- verdicts ---
def test_judge_renewal_hit_when_countdown_jumps_back_up(kv):
    # the countdown is a live label: only a jump proves the click landed
    assert kv.judge_renewal(9, 19) == "hit"
    assert kv.judge_renewal(0, 20) == "hit"


def test_judge_renewal_miss_when_countdown_keeps_falling(kv):
    assert kv.judge_renewal(9, 8) == "miss"
    assert kv.judge_renewal(9, 9) == "miss"


def test_judge_renewal_gone_when_button_vanishes(kv):
    assert kv.judge_renewal(9, None) == "gone"


def test_judge_renewal_unknown_without_a_countdown(kv):
    assert kv.judge_renewal(None, 19) == "unknown"


# ------------------------------------------------- library: automation id ---
def _mk(name: str, aid: str = "", ct: str = "Button") -> Element:
    return Element(
        backend="uia", control_type=ct, name=name,
        bbox=BBox(0, 0, 100, 30), center=Center(50, 15), automation_id=aid,
    )


def test_find_elements_matches_automation_id():
    elems = [
        _mk("0:18 left - click to reset", "KeepFreeAliveButton"),
        _mk("Secure my connection", "ConnectButton"),
    ]
    hit = find_elements(elems, automation_id="KeepFreeAliveButton")
    assert len(hit) == 1
    assert hit[0].automation_id == "KeepFreeAliveButton"


def test_find_elements_automation_id_is_exact():
    elems = [_mk("Reset", "ResetButton"), _mk("Reset now", "ResetButtonExtra")]
    assert [e.automation_id for e in find_elements(elems, automation_id="ResetButton")] == [
        "ResetButton"]


def test_find_elements_combines_automation_id_and_control_type():
    elems = [_mk("KeepFreeAliveButton", "KeepFreeAliveButton", ct="Text")]
    assert find_elements(elems, automation_id="KeepFreeAliveButton",
                         control_type="Button") == []


# --------------------------------------------------- the recovery chain ---
def test_the_recovery_budget_is_twenty_seconds(kv):
    """The acceptance number: a dropped session is back within 20s."""
    assert kv.RECOVERY_DEADLINE == 20.0
    assert kv.RECOVERY_SETTLE == 2.0


def test_the_health_verdict_is_a_pure_read(kv):
    """The verdict comes from the state alone - the probe cannot act.

    The old probe relaunched the app and clicked "Secure my connection"
    while it was reading, so a dry run really launched Any VPN.
    """
    down = kv.decide_health(kv.SessionState(app_up=False),
                             trigger=10, interval=20.0)
    assert down.ok is False
    assert down.due_in == 0.0

    session_down = kv.decide_health(
        kv.SessionState(app_up=True, hwnd=7, session_up=False),
        trigger=10, interval=20.0)
    assert session_down.ok is False

    healthy = kv.decide_health(
        kv.SessionState(app_up=True, hwnd=7, session_up=True, countdown=19),
        trigger=10, interval=20.0)
    assert healthy.ok is True
    assert healthy.due_in == 9.0

    due = kv.decide_health(
        kv.SessionState(app_up=True, hwnd=7, session_up=True, countdown=9),
        trigger=10, interval=20.0)
    assert due.ok is False
    assert due.due_in == 0.0


def test_the_recovery_runs_launch_then_reconnect(kv, monkeypatch):
    """A dropped session comes back in the order the chain names."""
    state = {"app": False, "up": False}
    order = []

    def fake_state():
        return kv.SessionState(app_up=state["app"],
                                hwnd=4242 if state["app"] else None,
                                session_up=state["up"],
                                countdown=15 if state["up"] else None,
                                detail="")

    def fake_relaunch(**_kwargs):
        order.append("launch")
        state["app"] = True
        return True

    def fake_connect(_hwnd, *, dry_run):
        order.append("reconnect")
        state["up"] = True
        return True, "clicked"

    monkeypatch.setattr(kv, "read_session_state", fake_state)
    monkeypatch.setattr(kv, "find_anyvpn_window", lambda: 4242)
    monkeypatch.setattr(kv, "relaunch_app", fake_relaunch)
    monkeypatch.setattr(kv, "connect", fake_connect)

    report = kv.recover_anyvpn(dry_run=False, deadline=5.0, interval=0.01,
                               settle=0.0)

    assert order == ["launch", "reconnect"]
    assert report.ok is True
    assert report.recovery_seconds <= 5.0


def test_a_recovery_that_brings_nothing_back_is_not_a_recovery(kv, monkeypatch):
    """Delivered is not effective - the rule the whole repo runs on."""
    monkeypatch.setattr(kv, "read_session_state",
                        lambda: kv.SessionState(app_up=False))
    monkeypatch.setattr(kv, "find_anyvpn_window", lambda: None)
    monkeypatch.setattr(kv, "relaunch_app", lambda **_kwargs: True)

    report = kv.recover_anyvpn(dry_run=False, deadline=0.2, interval=0.01,
                               settle=0.0)

    assert report.ok is False
    assert report.recovered is False
    assert report.error is not None


def test_a_dry_run_never_launches_the_app(kv, monkeypatch):
    """The red line: a dry run touches nothing.

    The health probe used to relaunch Any VPN, so a dry run really
    launched the app. The probe is a read now; the recovery is the
    action, and a dry run never calls the action.
    """
    acted = []

    def boom(*args, **kwargs):
        acted.append(args)
        raise AssertionError("a dry run must not act")

    monkeypatch.setattr(kv, "relaunch_app", boom)
    monkeypatch.setattr(kv, "connect", boom)
    monkeypatch.setattr(kv, "find_anyvpn_window", lambda: None)
    monkeypatch.setattr(kv, "read_session_state",
                        lambda: kv.SessionState(app_up=False))
    monkeypatch.setattr(sys, "argv", ["anyvpn_keepalive.py", "--bootstrap",
                                      "--max-iter", "1"])

    assert kv.main() == 0
    assert acted == []

# ------------------------------------------- unknown UI state vs. tunnel ---
def test_read_session_state_reports_unknown_when_the_control_is_missing(kv,
                                                                     monkeypatch):
    """No keepalive control on screen is "unknown", never "down".

    The current Any VPN build shows its landing page even while the tunnel
    is carrying traffic. Calling that "down" makes the loop reconnect a
    healthy session.
    """
    monkeypatch.setattr(kv, "find_anyvpn_window", lambda: 1234)
    monkeypatch.setattr(kv, "show_without_focus", lambda _hwnd: None)
    monkeypatch.setattr(kv, "read_keepalive", lambda _hwnd: (None, None))

    state = kv.read_session_state()

    assert state.app_up is True
    assert state.session_up is None
    assert "unknown" in state.detail


def test_an_unknown_ui_with_a_live_tunnel_is_not_a_failure(kv, monkeypatch):
    """The network is the truth: a live tunnel means do not act."""
    monkeypatch.setattr(kv, "tunnel_alive", lambda **_kw: (True, "probe -> 204"))
    state = kv.SessionState(app_up=True, hwnd=1, session_up=None)

    health = kv.decide_health(state, trigger=10, interval=20)

    assert health.ok is True
    assert "not acting" in health.detail


def test_an_unknown_ui_with_a_dead_tunnel_is_a_failure(kv, monkeypatch):
    """Unknown UI *and* no tunnel: then, and only then, it is a problem."""
    monkeypatch.setattr(kv, "tunnel_alive", lambda **_kw: (False, "probe -> timeout"))
    state = kv.SessionState(app_up=True, hwnd=1, session_up=None)

    health = kv.decide_health(state, trigger=10, interval=20)

    assert health.ok is False
    assert "tunnel does not answer" in health.detail


def test_a_confirmed_down_session_still_is_a_failure(kv, monkeypatch):
    """A positively observed down session keeps its old verdict."""
    monkeypatch.setattr(kv, "tunnel_alive", lambda **_kw: (True, "probe -> 204"))
    state = kv.SessionState(app_up=True, hwnd=1, session_up=False)

    health = kv.decide_health(state, trigger=10, interval=20)

    assert health.ok is False
    assert health.detail == "the session is down"


# ------------------------------------------------------------- OCR fallback ---
def test_parse_ocr_countdown_reads_a_colon_timer(kv):
    """The countdown is read from the window's pixels when UIA is blind."""
    label, seconds, box = kv.parse_ocr_countdown(
        [{"text": "0:18 left - click to reset", "bbox": (10, 20, 120, 24)}],
    )
    assert seconds == 18
    assert label == "0:18 left - click to reset"
    assert box == (10, 20, 120, 24)


def test_parse_ocr_countdown_joins_split_items(kv):
    """OCR splits one label into several items."""
    label, seconds, box = kv.parse_ocr_countdown(
        [
            {"text": "0:07", "bbox": (10, 20, 40, 24)},
            {"text": "left - click to reset", "bbox": (50, 20, 90, 24)},
        ],
    )
    assert seconds == 7
    assert box == (10, 20, 40, 24)
    assert label


def test_parse_ocr_countdown_ignores_unrelated_numbers(kv):
    """"1.0 GB" is not a countdown - a dot only counts inside a timer label."""
    assert kv.parse_ocr_countdown([{"text": "1.0 GB", "bbox": (0, 0, 10, 10)}]) == (None, None, None)
    assert kv.parse_ocr_countdown([{"text": "Australia", "bbox": (0, 0, 10, 10)}]) == (None, None, None)


def test_parse_ocr_countdown_accepts_a_dotted_timer_inside_a_label(kv):
    """A dot is a timer when the label says so."""
    label, seconds, _box = kv.parse_ocr_countdown(
        [{"text": "0.18 left - click to reset", "bbox": (0, 0, 10, 10)}],
    )
    assert seconds == 18
    assert label


def test_parse_ocr_countdown_on_an_empty_picture(kv):
    assert kv.parse_ocr_countdown([]) == (None, None, None)


def test_match_connect_label_finds_the_button_in_ocr_items(kv):
    """With UIA blind, the button is found in the picture."""
    label, box = kv.match_connect_label(
        [{"text": "Secure my connection", "bbox": (230, 657, 189, 23)}],
    )
    assert label == "Secure my connection"
    assert box == (230, 657, 189, 23)


def test_match_connect_label_sees_a_live_session(kv):
    """"Disconnect" means a session is up - the click must be refused."""
    label, _box = kv.match_connect_label([{"text": "Disconnect", "bbox": (0, 0, 10, 10)}])
    assert label == "Disconnect"


def test_match_connect_label_on_a_picture_without_the_button(kv):
    assert kv.match_connect_label([{"text": "Free License", "bbox": (0, 0, 10, 10)}]) == (None, None)
