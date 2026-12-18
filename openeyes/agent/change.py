"""What changed between two observation cycles - bounded, merged, flushable.

`ObservationSession` keeps the newest frame and throws the previous one away.
That is the right answer for "act on the screen as it is now", and the wrong
answer for "what changed while the model was busy": a change that appeared and
disappeared between two cycles leaves nothing behind, and a burst of changes
collapses into a single frame with no account of itself.

This module is the companion. A caller reports what it saw changing - an
element, a text region, a region of pixels, an action it took - and this
module keeps a bounded, merged summary of everything since the last delivered
cycle, decides when the summary is worth a model call, and refuses to grow
without bound.

It is inert in the same way the rest of the agent layer is inert: it does not
capture, does not look at a screen, does not call a model, does not move a
pointer and writes no file. The caller supplies the change events and decides
what to do with a flush decision. Nothing here knows what a window is.

Two things are deliberately absent. There is no diff engine: this module never
compares two snapshots, it merges what the caller already detected. And there
is no version axis over content: `sequence` numbers here are observation
sequence numbers, matching `ObservationFrame.sequence`, not edit-history
rounds.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from math import isfinite

#: A control appeared, changed, moved or went away.
DOMAIN_ELEMENT = "element"
#: Text changed somewhere (scene text, a document body, a field value).
DOMAIN_TEXT = "text"
#: Something changed in the pixels of a region.
DOMAIN_PIXEL = "pixel"
#: The agent itself did something.
DOMAIN_ACTION = "action"

#: Every domain this module knows. A caller may use any other string, but the
#: known ones are what the built-in tests exercise.
KNOWN_DOMAINS = frozenset({DOMAIN_ELEMENT, DOMAIN_TEXT, DOMAIN_PIXEL, DOMAIN_ACTION})

#: merge() accepted the event.
ACCEPTED = "accepted"
#: The same thing was reported again inside the dedup window.
DEDUPLICATED = "deduplicated"
#: The event was below the significance floor.
BELOW_MAGNITUDE = "below_magnitude"
#: The per-minute budget refused the event.
BUDGET_REFUSED = "budget_refused"
#: The event arrived too late and was dropped.
OUT_OF_ORDER = "out_of_order"


@dataclass(frozen=True)
class ChangeEvent:
    """One reported change, tied to the observation sequence that saw it."""

    sequence: int
    domain: str
    magnitude: float
    summary: str
    occurred_monotonic_ns: int

    def __post_init__(self) -> None:
        if (not isinstance(self.sequence, int) or isinstance(self.sequence, bool)
                or self.sequence < 1):
            raise ValueError("change sequence must be a positive integer")
        if not isinstance(self.domain, str) or not self.domain.strip():
            raise ValueError("change domain must not be empty")
        if (not isinstance(self.magnitude, float) or isinstance(self.magnitude, bool)
                or not isfinite(self.magnitude)):
            raise ValueError("change magnitude must be a finite float")
        if not 0.0 <= self.magnitude <= 1.0:
            raise ValueError("change magnitude must be between 0 and 1")
        if not isinstance(self.summary, str):
            raise TypeError("change summary must be a string")
        if (not isinstance(self.occurred_monotonic_ns, int)
                or isinstance(self.occurred_monotonic_ns, bool)
                or self.occurred_monotonic_ns < 1):
            raise ValueError("change timestamp must be a positive integer")

    @property
    def fingerprint(self) -> tuple[str, str]:
        """What "the same change" means for the dedup window."""
        return (self.domain, self.summary)


@dataclass(frozen=True)
class ChangePolicy:
    """The knobs that decide what is worth a model call.

    The defaults are a starting point, not a measured optimum. They are the
    same shape as the values in ``docs/continuous-observation.md``: a change
    has to be quiet for a while before it counts as settled, and it can never
    be held longer than ``max_wait_ms`` however busy the screen is.
    """

    #: Quiet time after the last change before the summary is worth reporting.
    quiet_ms: int = 350
    #: The longest a reportable change may be held, however busy the screen is.
    max_wait_ms: int = 1500
    #: How many events the pending summary keeps.
    max_events: int = 64
    #: How many characters of summaries the pending summary keeps.
    max_summary_chars: int = 2000
    #: Two reports of the same change inside this window count once.
    dedup_window_ms: int = 1000
    #: How many events may be accepted per minute.
    max_events_per_minute: int = 240
    #: Events below this magnitude are not reportable.
    min_magnitude: float = 0.0

    def __post_init__(self) -> None:
        for name in ("quiet_ms", "max_wait_ms", "max_events", "max_summary_chars",
                     "dedup_window_ms", "max_events_per_minute"):
            value = getattr(self, name)
            if (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise ValueError(f"{name} must be a non-negative integer")
        if self.max_events < 1:
            raise ValueError("max_events must be at least 1")
        if self.max_events_per_minute < 1:
            raise ValueError("max_events_per_minute must be at least 1")
        if (not isinstance(self.min_magnitude, float)
                or isinstance(self.min_magnitude, bool)
                or not isfinite(self.min_magnitude)
                or not 0.0 <= self.min_magnitude <= 1.0):
            raise ValueError("min_magnitude must be between 0 and 1")


@dataclass(frozen=True)
class ChangeSummary:
    """What changed since the last delivered cycle, in bounded form."""

    events: tuple[ChangeEvent, ...] = ()
    merged_count: int = 0
    dropped_count: int = 0
    deduplicated_count: int = 0
    budget_refusals: int = 0
    truncated: bool = False
    max_magnitude: float = 0.0
    first_sequence: int = 0
    last_sequence: int = 0

    @property
    def domains(self) -> tuple[str, ...]:
        """Domains touched, in first-seen order."""
        seen: list[str] = []
        for event in self.events:
            if event.domain not in seen:
                seen.append(event.domain)
        return tuple(seen)

    def text(self) -> str:
        """One readable block: what changed, how much, and whether it was cut."""
        if not self.events:
            return ""
        lines = [f"[{event.domain} +{event.magnitude:.2f}] {event.summary}"
                 for event in self.events]
        tail = []
        if self.deduplicated_count:
            tail.append(f"{self.deduplicated_count} deduplicated")
        if self.dropped_count:
            tail.append(f"{self.dropped_count} dropped")
        if self.budget_refusals:
            tail.append(f"{self.budget_refusals} refused by budget")
        if self.truncated:
            tail.append("truncated")
        if tail:
            lines.append("(" + ", ".join(tail) + ")")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "events": [
                {
                    "sequence": event.sequence,
                    "domain": event.domain,
                    "magnitude": event.magnitude,
                    "summary": event.summary,
                    "occurred_monotonic_ns": event.occurred_monotonic_ns,
                }
                for event in self.events
            ],
            "merged_count": self.merged_count,
            "dropped_count": self.dropped_count,
            "deduplicated_count": self.deduplicated_count,
            "budget_refusals": self.budget_refusals,
            "truncated": self.truncated,
            "max_magnitude": self.max_magnitude,
            "first_sequence": self.first_sequence,
            "last_sequence": self.last_sequence,
        }


@dataclass(frozen=True)
class FlushDecision:
    """Whether the pending summary is worth a model call, and why."""

    should_flush: bool
    reason: str
    waited_ms: int = 0
    pending: int = 0

    def to_dict(self) -> dict:
        return {
            "should_flush": self.should_flush,
            "reason": self.reason,
            "waited_ms": self.waited_ms,
            "pending": self.pending,
        }


@dataclass
class _Window:
    """Sliding one-minute counter for the budget."""

    window_ns: int = 60_000_000_000
    count: int = 0
    started_ns: int = 0


class PendingChanges:
    """Merge reported changes into a bounded summary and decide when to flush.

    The class is thread-safe: a producer thread reports what it saw while a
    consumer thread reads the summary. It never blocks the producer for long
    and never grows without bound.
    """

    def __init__(
        self,
        *,
        policy: ChangePolicy | None = None,
        clock_ns=time.monotonic_ns,
    ) -> None:
        if policy is None:
            policy = ChangePolicy()
        if not isinstance(policy, ChangePolicy):
            raise TypeError("policy must be a ChangePolicy")
        if not callable(clock_ns):
            raise TypeError("clock_ns must be callable")
        self._policy = policy
        self._clock_ns = clock_ns
        self._condition = threading.Condition()
        self._events: list[ChangeEvent] = []
        self._recent: dict[tuple[str, str], int] = {}
        self._last_sequence = 0
        self._first_pending_ns = 0
        self._last_event_ns = 0
        self._merged_count = 0
        self._dropped_count = 0
        self._deduplicated_count = 0
        self._budget_refusals = 0
        self._budget = _Window()
        self._stopped = False

    # ------------------------------------------------------------------ merge
    def merge(self, event: ChangeEvent) -> str:
        """Fold one change into the pending summary.

        Returns what happened: accepted, deduplicated, below_magnitude,
        budget_refused or out_of_order. The reason is returned rather than
        raised, because a change that is refused is a fact about the screen,
        not an error.
        """
        if not isinstance(event, ChangeEvent):
            raise TypeError("event must be a ChangeEvent")
        with self._condition:
            if self._stopped:
                return OUT_OF_ORDER
            if event.sequence < self._last_sequence:
                return OUT_OF_ORDER
            if event.magnitude < self._policy.min_magnitude:
                return BELOW_MAGNITUDE
            now = event.occurred_monotonic_ns
            if self._budget.started_ns == 0 or now - self._budget.started_ns >= self._budget.window_ns:
                self._budget.started_ns = now
                self._budget.count = 0
            if self._budget.count >= self._policy.max_events_per_minute:
                self._budget_refusals += 1
                return BUDGET_REFUSED
            self._budget.count += 1

            last_seen = self._recent.get(event.fingerprint)
            if (last_seen is not None
                    and now - last_seen < self._policy.dedup_window_ms * 1_000_000):
                self._deduplicated_count += 1
                self._recent[event.fingerprint] = now
                self._last_sequence = event.sequence
                return DEDUPLICATED

            self._recent[event.fingerprint] = now
            self._events.append(event)
            self._merged_count += 1
            self._last_sequence = event.sequence
            if self._first_pending_ns == 0:
                self._first_pending_ns = now
            self._last_event_ns = now
            self._enforce_bounds()
            self._condition.notify_all()
            return ACCEPTED

    def _enforce_bounds(self) -> None:
        """Keep the pending list inside max_events and max_summary_chars."""
        while len(self._events) > self._policy.max_events:
            self._events.pop(0)
            self._dropped_count += 1
        while self._events and self._summary_chars() > self._policy.max_summary_chars:
            self._events.pop(0)
            self._dropped_count += 1

    def _summary_chars(self) -> int:
        return sum(len(event.summary) for event in self._events)

    # ------------------------------------------------------------------ flush
    def should_flush(self, now_ns: int | None = None) -> FlushDecision:
        """Decide whether the pending summary is ready to be reported.

        Three reasons to flush, in order of priority: the budget refused
        something (the caller must hear about it), the screen has been quiet
        long enough (the change settled), or the change has been held too long
        (latency floor).
        """
        with self._condition:
            if now_ns is None:
                now_ns = self._clock_ns()
            if not self._events:
                return FlushDecision(False, "idle", 0, 0)
            waited = max(0, (now_ns - self._first_pending_ns) // 1_000_000)
            quiet = max(0, (now_ns - self._last_event_ns) // 1_000_000)
            if self._budget_refusals:
                return FlushDecision(True, "budget_refused", waited, len(self._events))
            if quiet >= self._policy.quiet_ms:
                return FlushDecision(True, "settled", waited, len(self._events))
            if waited >= self._policy.max_wait_ms:
                return FlushDecision(True, "max_wait", waited, len(self._events))
            return FlushDecision(False, "waiting", waited, len(self._events))

    # ----------------------------------------------------------------- read
    def summary_through(self, sequence: int) -> ChangeSummary:
        """The merged summary of every change up to and including `sequence`.

        A consumer that consumed observation `sequence` asks for the summary
        as of that observation, so a change reported while it was reading
        cannot leak into the answer it is about to act on.
        """
        if (not isinstance(sequence, int) or isinstance(sequence, bool)
                or sequence < 0):
            raise ValueError("sequence must be a non-negative integer")
        with self._condition:
            events = tuple(e for e in self._events if e.sequence <= sequence)
            if not events:
                return ChangeSummary(
                    merged_count=self._merged_count,
                    dropped_count=self._dropped_count,
                    deduplicated_count=self._deduplicated_count,
                    budget_refusals=self._budget_refusals,
                )
            return ChangeSummary(
                events=events,
                merged_count=self._merged_count,
                dropped_count=self._dropped_count,
                deduplicated_count=self._deduplicated_count,
                budget_refusals=self._budget_refusals,
                truncated=self._dropped_count > 0,
                max_magnitude=max(e.magnitude for e in events),
                first_sequence=events[0].sequence,
                last_sequence=events[-1].sequence,
            )

    def reset(self) -> ChangeSummary:
        """Drop the pending summary; the counters stay (they are history)."""
        with self._condition:
            summary = ChangeSummary(
                merged_count=self._merged_count,
                dropped_count=self._dropped_count,
                deduplicated_count=self._deduplicated_count,
                budget_refusals=self._budget_refusals,
            )
            self._events.clear()
            self._first_pending_ns = 0
            self._last_event_ns = 0
            self._condition.notify_all()
            return summary

    def stop(self) -> bool:
        """Idempotently stop accepting changes."""
        with self._condition:
            if self._stopped:
                return False
            self._stopped = True
            self._events.clear()
            self._condition.notify_all()
            return True

    @property
    def stopped(self) -> bool:
        with self._condition:
            return self._stopped

    @property
    def pending_count(self) -> int:
        with self._condition:
            return len(self._events)

    @property
    def policy(self) -> ChangePolicy:
        return self._policy

    @property
    def budget_refusals(self) -> int:
        with self._condition:
            return self._budget_refusals

    @property
    def dropped_count(self) -> int:
        with self._condition:
            return self._dropped_count

    @property
    def deduplicated_count(self) -> int:
        with self._condition:
            return self._deduplicated_count

    @property
    def merged_count(self) -> int:
        with self._condition:
            return self._merged_count
