"""Contract tests for the bounded change accumulator."""
from __future__ import annotations

import threading
import time

import pytest

from openeyes.agent.change import (
    ACCEPTED,
    BELOW_MAGNITUDE,
    BUDGET_REFUSED,
    DEDUPLICATED,
    DOMAIN_ELEMENT,
    DOMAIN_PIXEL,
    DOMAIN_TEXT,
    OUT_OF_ORDER,
    ChangeEvent,
    ChangePolicy,
    PendingChanges,
)


def _event(sequence: int, *, domain: str = DOMAIN_ELEMENT, magnitude: float = 0.5,
           summary: str = "button appeared", ns: int = 1_000_000) -> ChangeEvent:
    return ChangeEvent(
        sequence=sequence,
        domain=domain,
        magnitude=magnitude,
        summary=summary,
        occurred_monotonic_ns=ns,
    )


def test_a_change_is_merged_and_read_back_through_its_sequence():
    pending = PendingChanges()

    assert pending.merge(_event(1)) == ACCEPTED
    assert pending.merge(_event(2, domain=DOMAIN_TEXT, summary="金额 changed")) == ACCEPTED

    summary = pending.summary_through(2)

    assert len(summary.events) == 2
    assert summary.first_sequence == 1
    assert summary.last_sequence == 2
    assert summary.max_magnitude == 0.5
    assert summary.domains == (DOMAIN_ELEMENT, DOMAIN_TEXT)


def test_a_summary_never_leaks_changes_from_the_future():
    pending = PendingChanges()
    pending.merge(_event(1))
    pending.merge(_event(2, summary="later"))

    early = pending.summary_through(1)

    assert len(early.events) == 1
    assert early.events[0].sequence == 1


def test_the_same_change_inside_the_dedup_window_counts_once():
    pending = PendingChanges(policy=ChangePolicy(dedup_window_ms=1000))

    assert pending.merge(_event(1, ns=1_000_000_000)) == ACCEPTED
    assert pending.merge(_event(2, ns=1_500_000_000)) == DEDUPLICATED
    assert pending.pending_count == 1
    assert pending.deduplicated_count == 1

    # past the window the same report is a change again
    assert pending.merge(_event(3, ns=3_000_000_000)) == ACCEPTED
    assert pending.pending_count == 2


def test_a_change_below_the_significance_floor_is_not_reportable():
    pending = PendingChanges(policy=ChangePolicy(min_magnitude=0.5))

    assert pending.merge(_event(1, magnitude=0.1)) == BELOW_MAGNITUDE
    assert pending.pending_count == 0


def test_the_budget_refuses_rather_than_grows():
    pending = PendingChanges(policy=ChangePolicy(max_events_per_minute=3))

    for sequence in (1, 2, 3):
        assert pending.merge(_event(sequence, summary=f"change {sequence}")) == ACCEPTED

    assert pending.merge(_event(4, summary="change 4")) == BUDGET_REFUSED
    assert pending.budget_refusals == 1
    assert pending.pending_count == 3


def test_the_pending_list_is_bounded_by_the_event_count():
    pending = PendingChanges(policy=ChangePolicy(max_events=3, dedup_window_ms=0))

    for sequence in range(1, 8):
        pending.merge(_event(sequence, summary=f"change {sequence}", ns=sequence * 10))

    assert pending.pending_count == 3
    assert pending.dropped_count == 4
    assert pending.summary_through(99).truncated is True


def test_the_pending_list_is_bounded_by_the_summary_length():
    pending = PendingChanges(policy=ChangePolicy(max_summary_chars=20, dedup_window_ms=0))

    pending.merge(_event(1, summary="x" * 15, ns=10))
    pending.merge(_event(2, summary="y" * 15, ns=20))

    assert pending.pending_count == 1
    assert pending.dropped_count == 1


def test_a_flush_needs_quiet_time():
    pending = PendingChanges(policy=ChangePolicy(quiet_ms=100, max_wait_ms=1000))
    pending.merge(_event(1, ns=1_000_000_000))

    assert pending.should_flush(1_050_000_000).should_flush is False
    assert pending.should_flush(1_050_000_000).reason == "waiting"

    settled = pending.should_flush(1_100_000_000)

    assert settled.should_flush is True
    assert settled.reason == "settled"


def test_a_busy_screen_still_flushes_at_the_latency_floor():
    pending = PendingChanges(policy=ChangePolicy(quiet_ms=1000, max_wait_ms=500))
    pending.merge(_event(1, ns=1_000_000_000))
    pending.merge(_event(2, summary="another", ns=1_400_000_000))

    decision = pending.should_flush(1_500_000_000)

    assert decision.should_flush is True
    assert decision.reason == "max_wait"


def test_a_refused_change_is_reported_rather_than_hidden():
    pending = PendingChanges(policy=ChangePolicy(max_events_per_minute=1))
    pending.merge(_event(1))
    pending.merge(_event(2, summary="other"))

    decision = pending.should_flush(1_000_000_000)

    assert decision.should_flush is True
    assert decision.reason == "budget_refused"


def test_nothing_pending_is_idle_not_a_call():
    pending = PendingChanges()

    decision = pending.should_flush(1_000_000_000)

    assert decision.should_flush is False
    assert decision.reason == "idle"


def test_events_must_arrive_in_sequence_order():
    pending = PendingChanges()
    pending.merge(_event(5))

    assert pending.merge(_event(4)) == OUT_OF_ORDER
    assert pending.pending_count == 1


def test_two_changes_seen_in_the_same_observation_are_both_kept():
    pending = PendingChanges()
    pending.merge(_event(5, domain=DOMAIN_ELEMENT, summary="button appeared"))
    pending.merge(_event(5, domain=DOMAIN_TEXT, summary="金额 changed"))

    assert pending.pending_count == 2
    assert pending.summary_through(5).domains == (DOMAIN_ELEMENT, DOMAIN_TEXT)


def test_reset_clears_the_pending_summary_but_keeps_the_counters():
    pending = PendingChanges()
    pending.merge(_event(1))
    pending.merge(_event(2, summary="button appeared", ns=1_000_000))

    pending.reset()

    assert pending.pending_count == 0
    assert pending.merged_count == 1
    assert pending.deduplicated_count == 1


def test_stop_refuses_later_events_and_is_idempotent():
    pending = PendingChanges()
    pending.merge(_event(1))

    assert pending.stop() is True
    assert pending.stop() is False
    assert pending.merge(_event(2)) == OUT_OF_ORDER
    assert pending.pending_count == 0


def test_a_producer_thread_may_report_while_a_consumer_reads():
    pending = PendingChanges(policy=ChangePolicy(quiet_ms=0))
    stop = threading.Event()

    def produce():
        sequence = 1
        while not stop.is_set():
            pending.merge(_event(sequence, summary=f"change {sequence}", ns=sequence))
            sequence += 1

    producer = threading.Thread(target=produce)
    producer.start()
    try:
        for _ in range(50):
            pending.summary_through(10_000)
            pending.should_flush()
    finally:
        stop.set()
        producer.join(2.0)

    assert not producer.is_alive()
    assert pending.pending_count <= pending.policy.max_events


def test_an_event_must_carry_a_sane_domain_magnitude_and_sequence():
    with pytest.raises(ValueError, match="sequence"):
        ChangeEvent(0, DOMAIN_TEXT, 0.5, "x", 1)
    with pytest.raises(ValueError, match="domain"):
        ChangeEvent(1, "  ", 0.5, "x", 1)
    with pytest.raises(ValueError, match="magnitude"):
        ChangeEvent(1, DOMAIN_TEXT, 1.5, "x", 1)
    with pytest.raises(ValueError, match="magnitude"):
        ChangeEvent(1, DOMAIN_TEXT, float("nan"), "x", 1)
    with pytest.raises(ValueError, match="timestamp"):
        ChangeEvent(1, DOMAIN_TEXT, 0.5, "x", 0)


def test_a_policy_refuses_impossible_bounds():
    with pytest.raises(ValueError, match="max_events"):
        ChangePolicy(max_events=0)
    with pytest.raises(ValueError, match="max_events_per_minute"):
        ChangePolicy(max_events_per_minute=0)
    with pytest.raises(ValueError, match="quiet_ms"):
        ChangePolicy(quiet_ms=-1)
    with pytest.raises(ValueError, match="min_magnitude"):
        ChangePolicy(min_magnitude=2.0)


def test_a_summary_serialises_for_a_host():
    pending = PendingChanges()
    pending.merge(_event(1, domain=DOMAIN_PIXEL, magnitude=0.25, summary="cursor moved"))

    payload = pending.summary_through(1).to_dict()

    assert payload["events"][0]["domain"] == DOMAIN_PIXEL
    assert payload["events"][0]["magnitude"] == 0.25
    assert payload["merged_count"] == 1
    assert "cursor moved" in pending.summary_through(1).text()


def test_the_accumulator_does_not_block_a_slow_consumer():
    """A consumer that never reads must not stop the producer."""
    pending = PendingChanges(policy=ChangePolicy(max_events=10, dedup_window_ms=0))
    started = time.perf_counter()

    for sequence in range(1, 500):
        pending.merge(_event(sequence, summary=f"change {sequence}", ns=sequence))

    assert time.perf_counter() - started < 2.0
    assert pending.pending_count == 10
