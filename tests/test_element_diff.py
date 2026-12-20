"""Contract tests for the element-level diff."""
from __future__ import annotations

import pytest

from openeyes.agent.change import PendingChanges
from openeyes.agent.element_diff import (
    ADDED,
    REMOVED,
    diff_elements,
    element_identity,
)
from openeyes.core.schema import BBox, Center, Element, ElementState


def _el(name: str, x: int = 0, y: int = 0, *, ctype: str = "Button",
        automation_id: str = "", enabled: bool = True, visible: bool = True,
        focused: bool = False, class_name: str = "",
        value: str = "",
        parent_chain: tuple[str, ...] = ("Window",)) -> Element:
    return Element(
        backend="uia",
        control_type=ctype,
        name=name,
        bbox=BBox(x, y, 120, 24),
        center=Center(x + 60, y + 12),
        automation_id=automation_id,
        class_name=class_name,
        score=1.0,
        interactive=True,
        state=ElementState(enabled=enabled, visible=visible, focused=focused),
        parent_chain=list(parent_chain),
        value=value,
    )


def test_a_control_that_appears_is_added():
    delta = diff_elements([_el("保存")], [_el("保存"), _el("提交", 0, 40)])

    assert len(delta.added) == 1
    assert delta.added[0].name == "提交"
    assert delta.removed == ()
    assert delta.kinds() == (ADDED,)


def test_a_control_that_goes_away_is_removed():
    delta = diff_elements([_el("保存"), _el("提交", 0, 40)], [_el("保存")])

    assert len(delta.removed) == 1
    assert delta.removed[0].name == "提交"
    assert delta.kinds() == (REMOVED,)


def test_a_control_that_slides_is_moved_not_removed_and_added():
    delta = diff_elements([_el("提交", 0, 0)], [_el("提交", 0, 60)])

    assert len(delta.moved) == 1
    assert delta.moved[0].delta_xy == (0, 60)
    assert delta.added == ()
    assert delta.removed == ()


def test_jitter_below_the_tolerance_is_not_a_move():
    delta = diff_elements([_el("提交", 100, 100)], [_el("提交", 101, 101)])

    assert delta.moved == ()
    assert delta.is_empty


def test_focus_and_enabled_are_changes_not_moves():
    delta = diff_elements(
        [_el("金额", 0, 0, ctype="Edit")],
        [_el("金额", 0, 0, ctype="Edit", focused=True, enabled=False)],
    )

    fields = {change.field for change in delta.changed}
    assert fields == {"focused", "enabled"}
    assert delta.moved == ()


def test_a_text_field_value_is_now_a_change():
    """The blind spot element_diff named: Element had no value."""
    delta = diff_elements(
        [_el("金额", 0, 0, ctype="Edit", value="")],
        [_el("金额", 0, 0, ctype="Edit", value="42")],
    )

    assert [(c.field, c.before, c.after) for c in delta.changed] == [
        ("value", "", "42")
    ]


def test_an_automation_id_survives_a_relabel():
    before = [_el("剩余 12 秒", automation_id="countdown_1")]
    after = [_el("剩余 11 秒", automation_id="countdown_1")]

    delta = diff_elements(before, after)

    # the identity survives, so this is not a removal plus an addition ...
    assert delta.added == ()
    assert delta.removed == ()
    # ... but the label did change, and that is worth saying out loud
    assert len(delta.changed) == 1
    assert delta.changed[0].field == "name"
    assert delta.changed[0].before == "剩余 12 秒"
    assert delta.changed[0].after == "剩余 11 秒"


def test_without_an_automation_id_a_relabel_is_a_replacement():
    before = [_el("剩余 12 秒")]
    after = [_el("剩余 11 秒")]

    delta = diff_elements(before, after)

    assert len(delta.added) == 1
    assert len(delta.removed) == 1


def test_two_controls_with_the_same_name_are_not_merged():
    before = [_el("确定", 0, 0), _el("确定", 0, 40)]
    after = [_el("确定", 0, 0), _el("确定", 0, 40)]

    delta = diff_elements(before, after)

    assert delta.is_empty


def test_a_reflow_moves_the_controls_without_inventing_new_ones():
    before = [_el("a", 0, 0), _el("b", 0, 40), _el("c", 0, 80)]
    after = [_el("a", 0, 120), _el("b", 0, 160), _el("c", 0, 200)]

    delta = diff_elements(before, after)

    assert len(delta.moved) == 3
    assert delta.added == ()
    assert delta.removed == ()


def test_the_delta_is_bounded_and_says_what_it_dropped():
    before = []
    after = [_el(f"b{i}", 0, i * 30) for i in range(10)]

    delta = diff_elements(before, after, max_per_kind=3)

    assert len(delta.added) == 3
    assert delta.dropped == 7
    assert delta.truncated is True
    assert "truncated" in delta.describe()


def test_the_delta_becomes_change_events_the_accumulator_takes():
    before = [_el("保存", 0, 0)]
    after = [_el("保存", 0, 0), _el("提交", 0, 40)]

    delta = diff_elements(before, after)
    events = delta.to_change_events(sequence=7, occurred_monotonic_ns=1_000_000)

    # only the control that appeared is an event; the one that stayed is not
    assert [event.sequence for event in events] == [7]
    assert {event.domain for event in events} == {"element"}

    pending = PendingChanges()
    for event in events:
        assert pending.merge(event) == "accepted"
    assert pending.pending_count == 1


def test_the_events_carry_a_magnitude_the_policy_can_filter_on():
    delta = diff_elements([_el("保存")], [_el("保存"), _el("提交", 0, 40)])
    events = delta.to_change_events(sequence=1, occurred_monotonic_ns=1)

    magnitudes = {event.summary.split()[0]: event.magnitude for event in events}
    assert magnitudes["added"] > 0.5


def test_an_unchanged_window_produces_an_empty_delta():
    elements = [_el("a", 0, 0), _el("b", 0, 40)]

    delta = diff_elements(elements, list(elements))

    assert delta.is_empty
    assert delta.describe() == ""
    assert delta.total == 0


def test_the_identity_prefers_the_automation_id():
    assert element_identity(_el("x", automation_id="id_7")) == ("uia", "Button", "id:id_7")
    assert element_identity(_el("x")) == ("uia", "Button", "name:x")


def test_the_tolerances_must_be_sane():
    with pytest.raises(ValueError, match="move_tolerance_px"):
        diff_elements([], [], move_tolerance_px=-1)
    with pytest.raises(ValueError, match="max_per_kind"):
        diff_elements([], [], max_per_kind=0)
def test_the_report_names_the_control_not_only_its_identity():
    before = [_el("提交", 0, 0, automation_id="btn_1")]
    after = [_el("提交", 0, 80, automation_id="btn_1")]

    delta = diff_elements(before, after)

    assert "提交" in delta.describe()
    assert "btn_1" not in delta.describe()


