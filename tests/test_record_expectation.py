"""Learning an expectation: what an action revealed becomes the proof.

The Recorder writes no expectation by default, so a plain recording can only
come back ``unverified``. These tests cover the learning path - snapshot the
element names before and after the action, take the names that appeared, and
write one of them into the step - and the contract that ties it to the
replayer: a learned payload has to be exactly what the replayer judges by,
or every learned trajectory would silently come back "unverified".

Nothing here touches a desktop: the element lister is injected, so the
learner runs against a fake.
"""
from __future__ import annotations

import json

import pytest
import yaml

from openeyes.record import (
    ExpectationLearner,
    Recorder,
    Trajectory,
    UIAEvent,
    choose_expect,
    element_names,
    learn_expectation,
    revealed_names,
    to_natural_language,
)
from openeyes.record.export.action_receipt import to_action_receipt
from openeyes.record.export.codex_skill import to_codex_skill
from openeyes.record.export.opencua import to_opencua_trajectory
from openeyes.record.replayer import Replayer


class _Elem:
    """Stand-in for an OpenEyes element."""

    def __init__(self, name: str):
        self.name = name


# ---------------------------------------------------------------------------
# The pure part
# ---------------------------------------------------------------------------

def test_element_names_reads_objects_and_dicts():
    """Both shapes turn up in the wild, so both must work.

    Blank labels are dropped and padded ones are trimmed - a stray space
    would make the learned name match nothing on replay.
    """
    names = element_names([_Elem("Save"), {"name": " Cancel "}, {"name": "  "}, {}])
    assert names == {"Save", "Cancel"}


def test_revealed_names_is_the_difference_and_always_sorted():
    """The same two snapshots must always give the same answer."""
    assert revealed_names(["File", "Edit"], ["File", "Edit", "Save", "Print"]) == [
        "Print", "Save"]
    assert revealed_names(["File"], ["File"]) == []


def test_choose_expect_prefers_a_plain_name():
    """Quoted and punctuated labels shift with wording and locale."""
    assert choose_expect(['"Save As..."', "Save"]) == "Save"
    # nothing plain to pick: the first name still has to be usable
    assert choose_expect(['"Save As..."']) == '"Save As..."'
    assert choose_expect([]) == ""


def test_learn_expectation_builds_the_replayer_payload():
    """The payload is shaped for the replayer, not for this module."""
    payload = learn_expectation(["File"], ["File", "Save"])
    assert payload == {"element": {"name_contains": "Save"}, "timeout": 3.0}


def test_learn_expectation_is_none_when_nothing_appeared():
    """No observation, no promise: a guess would only fail later."""
    assert learn_expectation(["File"], ["File"]) is None


# ---------------------------------------------------------------------------
# The learner
# ---------------------------------------------------------------------------

class _Screen:
    """A window whose element names change when something is clicked."""

    def __init__(self, revealed: str = "Save"):
        self.visible: set[str] = set()
        self.revealed = revealed
        self.clicks = 0

    def lister(self, hwnd: int):
        return [{"name": name} for name in sorted(self.visible)]

    def click(self) -> None:
        self.clicks += 1
        self.visible.add(self.revealed)


def test_the_learner_snapshots_around_the_action():
    """The action runs between the snapshots - otherwise nothing is learned."""
    screen = _Screen()
    learner = ExpectationLearner(4242, elements=screen.lister)

    expect = learner.learn(screen.click)

    assert expect == {"element": {"name_contains": "Save"}, "timeout": 3.0}
    assert screen.clicks == 1


def test_the_learner_returns_none_when_nothing_appeared():
    """A click that revealed nothing leaves the step unprovable, not faked."""
    screen = _Screen(revealed="")
    screen.revealed = ""
    learner = ExpectationLearner(4242, elements=screen.lister)

    def _click_and_show_nothing():
        screen.clicks += 1

    assert learner.learn(_click_and_show_nothing) is None


def test_an_action_that_raises_learns_nothing():
    """The action is the proof; if it fails there is no proof."""
    screen = _Screen()
    learner = ExpectationLearner(4242, elements=screen.lister)

    def _boom():
        raise RuntimeError("the click failed")

    with pytest.raises(RuntimeError):
        learner.learn(_boom)


# ---------------------------------------------------------------------------
# The recorder
# ---------------------------------------------------------------------------

def _recorded_click(recorder: Recorder, meta=None):
    recorder.start(name="learn-expect")
    recorder.record_click(4242, {"name": "Submit", "automation_id": "btn_submit",
                                 "control_type": "Button"},
                          intent="open the dialog", meta=meta)
    return recorder


def test_the_recorder_attaches_a_learned_expectation_to_the_last_step():
    """The step that describes the action ends up carrying its proof."""
    recorder = _recorded_click(Recorder())

    payload = recorder.expect_revealed(["Submit"], ["Submit", "SaveDialog"])

    assert payload == {"element": {"name_contains": "SaveDialog"}, "timeout": 3.0}
    step = recorder.trajectory.steps[-1]
    assert step.meta["expect"] == payload
    # the button metadata is untouched
    assert step.meta["button"] == "left"


def test_nothing_appeared_leaves_the_step_alone():
    """No revealed name means no expectation - the step stays honest."""
    recorder = _recorded_click(Recorder())

    assert recorder.expect_revealed(["Submit"], ["Submit"]) is None
    assert "expect" not in recorder.trajectory.steps[-1].meta


def test_a_step_with_an_expectation_is_not_overwritten():
    """A hand-written proof is not silently replaced by a learned one."""
    recorder = _recorded_click(Recorder(), meta={"expect": {"name_contains": "Mine"}})

    with pytest.raises(ValueError):
        recorder.expect_revealed(["Submit"], ["Submit", "SaveDialog"])


def test_the_learner_can_attach_to_the_recorder_in_one_call():
    """The driving path: run the action, and the step learns from it."""
    screen = _Screen()
    recorder = _recorded_click(Recorder())
    learner = ExpectationLearner(4242, elements=screen.lister)

    payload = learner.learn_into(recorder, screen.click)

    assert payload == {"element": {"name_contains": "Save"}, "timeout": 3.0}
    assert recorder.trajectory.steps[-1].meta["expect"] == payload


# ---------------------------------------------------------------------------
# The contract between the two halves
# ---------------------------------------------------------------------------

class _RevealingBackend:
    """Reveals one name on click, and only reports it when asked for it.

    The probe honours the spec it is given, so a payload the replayer
    cannot read would never be found - which is the point of the test.
    """

    def __init__(self, revealed: str = "SaveDialog"):
        self.revealed = revealed
        self.visible: set[str] = set()

    def click_selector(self, hwnd, selector, *, button="left", double=False):
        self.visible.add(self.revealed)

    def click_xy(self, x, y, *, button="left", double=False):
        self.visible.add(self.revealed)

    def probe(self, spec, *, hwnd=0):
        filters = (spec or {}).get("element") or {}
        wanted = filters.get("name_contains") or ""
        found = bool(wanted) and wanted in self.visible
        return {"found": found, "observed": f"visible={sorted(self.visible)}"}


def test_a_learned_expectation_makes_the_replay_verified():
    """The learned payload is exactly what the replayer judges by.

    Without this the two halves could drift: the learner might build a
    payload the replayer cannot use, and every learned trajectory would come
    back "unverified" with no clue why.
    """
    # learn it against one window...
    screen = _Screen(revealed="SaveDialog")
    learner = ExpectationLearner(4242, elements=screen.lister)
    learned = learner.learn(screen.click)
    assert learned == {"element": {"name_contains": "SaveDialog"}, "timeout": 3.0}

    # ...and replay it against another
    recorder = _recorded_click(Recorder(), meta={"expect": learned})
    backend = _RevealingBackend()
    report = Replayer(dry_run=False, backend=backend, timeout=0.05,
                       interval=0.01).replay(recorder.stop())

    action = report.actions[0]
    assert action["status"] == "verified"
    assert action["sent"] is True
    assert report.to_dict()["summary"]["all_effect_verified"] is True


# ---------------------------------------------------------------------------
# The downstream artefacts carry the expectation
# ---------------------------------------------------------------------------

def _traj_with_expectation():
    """Two steps: one knows what to expect, one does not."""
    trajectory = Trajectory.new("expect-export", app_name="Notepad")
    trajectory.add(UIAEvent(
        ts=1.0, action="click",
        element={"backend": "uia", "control_type": "Button", "name": "Submit",
                 "automation_id": "btn_submit", "center": {"x": 10, "y": 20}},
        selector="automation_id=btn_submit", intent="open the dialog",
        meta={"expect": {"element": {"name_contains": "SaveDialog"},
                         "timeout": 3.0}},
    ))
    trajectory.add(UIAEvent(
        ts=2.0, action="click",
        element={"backend": "uia", "control_type": "Button", "name": "Cancel",
                 "automation_id": "btn_cancel", "center": {"x": 10, "y": 40}},
        selector="automation_id=btn_cancel", intent="leave it",
    ))
    trajectory.close()
    return trajectory


def test_the_codex_skill_table_carries_the_expectation():
    """The skill is what a text LLM reads - it must say what to expect."""
    md = to_codex_skill(_traj_with_expectation(), description="Save a document")

    assert "| # | Action | Target | Intent | Expect |" in md
    row = [line for line in md.splitlines() if line.startswith("| 1 |")][0]
    assert 'whose name contains "SaveDialog" appears' in row
    # the step without an expectation gets an empty cell, not a guess
    other = [line for line in md.splitlines() if line.startswith("| 2 |")][0]
    assert other.rstrip().endswith("|")
    assert "SaveDialog" not in other


def test_the_natural_language_view_carries_the_expectation():
    """The plain-English rendering says what must be true afterwards."""
    text = to_natural_language(_traj_with_expectation())

    assert "Expect: an element whose name contains \"SaveDialog\" appears" in text
    # only the step that carries one gets the line
    assert text.count("Expect:") == 1


def test_the_opencua_thought_carries_the_expectation():
    """AgentNet keeps the forecast of the next state inside the thought.

    Upstream has no separate field for it, so the expectation rides along in
    the thought text - and the step keeps exactly the shape it had.
    """
    jsonl = to_opencua_trajectory(_traj_with_expectation())
    steps = [json.loads(line) for line in jsonl.splitlines()[1:] if line.strip()]

    assert 'expect: an element whose name contains "SaveDialog" appears' in steps[0]["thought"]
    # the intent is still there, and the step object gained no field
    assert steps[0]["thought"].startswith("open the dialog")
    assert set(steps[0]) == {"step_index", "timestamp", "observation", "thought", "action"}
    assert "expect:" not in steps[1]["thought"]


# The v0.5.0 receipt schema is closed: every object forbids extra keys.
# The allowed key sets are pinned here so a future field cannot slip in.
_RECEIPT_EVENT_KEYS = {
    "event_id", "version", "parent_receipt_id", "sequence_index", "timestamp",
    "actor", "environment", "event", "target", "input", "state", "consent",
    "result", "risk",
}


def test_the_receipt_summary_carries_the_expectation():
    """A closed schema has no slot for a proof, so it rides in the summary."""
    yaml_text = to_action_receipt(_traj_with_expectation())

    assert 'Expect: an element whose name contains \\"SaveDialog\\" appears.' in yaml_text


def test_the_receipt_keeps_the_closed_v050_shape():
    """Carrying the expectation must not invent a field the schema forbids.

    The standard's objects are ``additionalProperties: false``, so a new key
    would make the receipt invalid for every consumer that validates it.
    """
    docs = [doc for doc in yaml.safe_load_all(to_action_receipt(_traj_with_expectation()))
            if doc]
    events = [doc["ui_action_event"] for doc in docs if "ui_action_event" in doc]

    assert events, "the receipt carries no ui_action_event"
    for event in events:
        assert set(event) <= _RECEIPT_EVENT_KEYS
        assert set(event["result"]) == {"status", "summary"}
        assert set(event["state"]) == {"before_hash", "after_hash"}
    # the status enum has no room for "expected" - a recording has no outcome
    assert {event["result"]["status"] for event in events} == {"pending"}
