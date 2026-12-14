"""Learn what an action revealed, so a recording carries its own proof.

A trajectory recorded without ``meta.expect`` can only come back
``unverified`` on replay: nothing in it says what the action was supposed to
change, so no observation could ever prove it worked. The fix is to look at
the window before and after the action and write down what appeared - the
revealed name is then a judgeable proof of effect.

This module holds that logic. The pure part (which names appeared, which one
is worth asserting on) needs no desktop and is unit-testable; the
:class:`ExpectationLearner` adds the snapshotting and takes the element
lister by injection, so the whole thing can be driven by a fake.

Nothing here guesses: when no name appeared there is no observation that
could prove the action happened, so the learner returns ``None`` rather than
an expectation that would only ever fail.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

# The default poll window for a learned expectation. Long enough for a menu
# to open, short enough that a wrong guess does not hang a replay.
DEFAULT_EXPECT_TIMEOUT = 3.0

# Characters a UIA label may carry and still be stable enough to assert on.
# Quoted or punctuation-heavy names change with wording and locale, so a
# plain label is the better proof-of-effect target.
_STABLE_CHARS = " _-"


def element_names(elements: Iterable[Any]) -> set[str]:
    """The non-empty names of a list of elements.

    Accepts OpenEyes ``Element`` objects or their ``to_dict()`` form, so a
    caller can pass whatever it already has without converting it first.
    """
    names: set[str] = set()
    for element in elements or ():
        name = getattr(element, "name", None)
        if not name and isinstance(element, dict):
            name = element.get("name")
        name = (name or "").strip()
        if name:
            names.add(name)
    return names


def revealed_names(before: Iterable[str], after: Iterable[str]) -> list[str]:
    """The names that appeared between the two snapshots.

    Sorted, so the same two snapshots always yield the same answer - a
    learning step that flips between runs is not a learning step.
    """
    return sorted(set(after) - set(before))


def choose_expect(names: Iterable[str]) -> str:
    """Pick the most stable revealed name to assert on.

    Quoted or punctuation-heavy UIA names change with wording and locale, so
    a plain alphanumeric label is the better proof-of-effect target. Falls
    back to the first name when none is plain.
    """
    candidates = [name for name in names if name]
    plain = [name for name in candidates
             if all(ch.isalnum() or ch in _STABLE_CHARS for ch in name)]
    pool = plain or candidates
    return pool[0] if pool else ""


def learn_expectation(before: Iterable[str], after: Iterable[str], *,
                      timeout: float = DEFAULT_EXPECT_TIMEOUT) -> dict[str, Any] | None:
    """Turn two name snapshots into a judgeable ``expect`` payload.

    Returns ``None`` when nothing appeared: there is then no observation
    that could prove the action worked, and a guess would only produce a
    false promise. The payload is shaped for the replayer - an element filter
    plus the timeout to poll for it.
    """
    revealed = revealed_names(before, after)
    target = choose_expect(revealed)
    if not target:
        return None
    return {"element": {"name_contains": target}, "timeout": float(timeout)}


def _default_lister() -> Callable[[int], Iterable[Any]]:
    """OpenEyes' own element lister, restoring the window's state.

    Kept behind a function so the import stays lazy: the record package must
    stay importable without the core package present.
    """
    import openeyes

    def _list(hwnd: int) -> Iterable[Any]:
        return openeyes.detect_elements(hwnd, restore=True)

    return _list


class ExpectationLearner:
    """Watch a window and learn what an action revealed.

    The learner snapshots the element names before and after the action and
    turns the names that appeared into a judgeable expectation - so the
    recording carries its own proof and a later replay can say "verified"
    instead of "unverified".

    The element lister is injected, so the whole thing runs against a fake::

        learner = ExpectationLearner(hwnd, elements=my_fake_lister)
        expect = learner.learn(lambda: click())

    With no lister given it uses OpenEyes' ``detect_elements``, which reads
    the live window.
    """

    def __init__(self, hwnd: int, *, elements: Callable[[int], Iterable[Any]] | None = None,
                 timeout: float = DEFAULT_EXPECT_TIMEOUT):
        self.hwnd = int(hwnd)
        self.timeout = float(timeout)
        self._elements = elements

    def _lister(self) -> Callable[[int], Iterable[Any]]:
        return self._elements if self._elements is not None else _default_lister()

    def snapshot(self) -> set[str]:
        """The element names currently on screen."""
        return element_names(self._lister()(self.hwnd))

    def _around(self, act: Callable[[], Any]) -> tuple[set[str], set[str]]:
        """Snapshot, run the action, snapshot again.

        The action runs between the two snapshots, so it must be the real
        thing - revealed names are only a proof if the action really
        happened. An action that raises propagates: nothing was learned.
        """
        before = self.snapshot()
        act()
        return before, self.snapshot()

    def revealed_by(self, act: Callable[[], Any]) -> list[str]:
        """Run ``act`` and report the names it revealed."""
        before, after = self._around(act)
        return revealed_names(before, after)

    def learn(self, act: Callable[[], Any]) -> dict[str, Any] | None:
        """Run ``act`` and return the expectation it earned.

        ``None`` means nothing appeared, so there is nothing to assert on.
        """
        before, after = self._around(act)
        return learn_expectation(before, after, timeout=self.timeout)

    def learn_into(self, recorder: Any, act: Callable[[], Any]) -> dict[str, Any] | None:
        """Run ``act`` and attach what it revealed to the recorder's last step.

        This is the one-call shape for the driving path: the action really
        runs, and the step that describes it ends up carrying its own proof.
        """
        before, after = self._around(act)
        return recorder.expect_revealed(before, after, timeout=self.timeout)

