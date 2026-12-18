"""Offline contract tests for the bounded observation session."""
from __future__ import annotations

import threading
import time

import pytest

from openeyes.agent.observe import ObservationFrame, ObservationSession


def _frame(sequence: int, *, captured_ns: int | None = None,
           payload: bytes | None = None) -> ObservationFrame:
    return ObservationFrame(
        sequence=sequence,
        captured_monotonic_ns=captured_ns or sequence,
        source_id="hwnd:42",
        coordinate_space="window_physical_px",
        origin_xy=(100, 200),
        size_xy=(640, 480),
        payload=payload or f"frame-{sequence}".encode("ascii"),
    )


def test_only_the_latest_unconsumed_frame_is_retained():
    session = ObservationSession()
    assert session.publish(_frame(1))
    assert session.publish(_frame(2))
    assert session.publish(_frame(3))

    cycle = session.next_cycle()

    assert cycle is not None
    assert cycle.frame.sequence == 3
    assert session.buffered_frames == 1
    assert session.dropped_frames == 2


def test_a_consumed_frame_is_not_counted_as_dropped():
    session = ObservationSession()
    session.publish(_frame(1))
    assert session.next_cycle() is not None
    session.publish(_frame(2))

    assert session.dropped_frames == 0


def test_instruction_updates_apply_at_the_next_cycle_boundary():
    session = ObservationSession(initial_instruction="inspect the page")
    session.publish(_frame(1))
    first = session.next_cycle()
    assert first is not None

    updated = session.update_instruction("inspect the dialog")
    session.publish(_frame(2))
    second = session.next_cycle(after_sequence=first.frame.sequence)

    assert first.instruction.revision == 0
    assert first.instruction.text == "inspect the page"
    assert updated.revision == 1
    assert second is not None
    assert second.instruction == updated


def test_next_cycle_waits_for_a_newer_frame():
    session = ObservationSession()
    session.publish(_frame(1))
    result = []
    ready = threading.Event()

    def read():
        ready.set()
        result.append(session.next_cycle(after_sequence=1, timeout=1.0))

    reader = threading.Thread(target=read)
    reader.start()
    assert ready.wait(0.5)
    time.sleep(0.01)
    session.publish(_frame(2))
    reader.join(1.0)

    assert not reader.is_alive()
    assert result[0] is not None
    assert result[0].frame.sequence == 2


def test_timeout_returns_without_a_frame():
    session = ObservationSession()

    assert session.next_cycle(timeout=0) is None


def test_stop_wakes_waiters_clears_the_frame_and_rejects_new_work():
    session = ObservationSession()
    session.publish(_frame(1))
    result = []
    reader = threading.Thread(
        target=lambda: result.append(
            session.next_cycle(after_sequence=1, timeout=1.0)))
    reader.start()
    time.sleep(0.01)

    assert session.stop() is True
    reader.join(1.0)

    assert result == [None]
    assert session.stop() is False
    assert session.stopped is True
    assert session.buffered_frames == 0
    assert session.publish(_frame(2)) is False
    with pytest.raises(RuntimeError, match="stopped"):
        session.update_instruction("continue")


@pytest.mark.parametrize("sequence", [0, -1])
def test_frame_sequence_must_be_positive(sequence):
    with pytest.raises(ValueError, match="sequence"):
        _frame(sequence)


def test_frame_metadata_must_define_a_coordinate_space_and_size():
    with pytest.raises(ValueError, match="coordinate_space"):
        ObservationFrame(1, 1, "hwnd:42", " ", (0, 0), (10, 10), b"x")
    with pytest.raises(ValueError, match="size_xy"):
        ObservationFrame(1, 1, "hwnd:42", "window", (0, 0), (0, 10), b"x")
    with pytest.raises(ValueError, match="origin_xy"):
        ObservationFrame(1, 1, "hwnd:42", "window", (0, 1.5), (10, 10), b"x")


def test_publish_rejects_non_monotonic_frames_without_replacing_latest():
    session = ObservationSession()
    session.publish(_frame(2, captured_ns=20))

    assert session.publish(_frame(2, captured_ns=21)) is False
    assert session.publish(_frame(3, captured_ns=19)) is False
    assert session.rejected_frames == 2
    assert session.rejection_counts == {
        "sequence_not_increasing": 1,
        "capture_time_backwards": 1,
    }
    assert session.dropped_frames == 0

    cycle = session.next_cycle()
    assert cycle is not None
    assert cycle.frame.sequence == 2
    assert cycle.frame.captured_monotonic_ns == 20


def test_frame_payload_has_a_configurable_memory_limit():
    session = ObservationSession(max_frame_bytes=8)
    assert session.publish(_frame(1))

    assert session.publish(_frame(2, payload=b"123456789")) is False
    assert session.rejected_frames == 1
    assert session.rejection_counts == {"payload_too_large": 1}
    cycle = session.next_cycle()
    assert cycle is not None
    assert cycle.frame.sequence == 1


def test_strict_frame_validation_raises_for_rejected_frames():
    session = ObservationSession(
        max_frame_bytes=8,
        strict_frame_validation=True,
    )
    assert session.publish(_frame(1, captured_ns=20))

    with pytest.raises(ValueError, match="sequence"):
        session.publish(_frame(1, captured_ns=21))
    with pytest.raises(ValueError, match="timestamps"):
        session.publish(_frame(2, captured_ns=19))
    with pytest.raises(ValueError, match="max_frame_bytes"):
        session.publish(_frame(2, captured_ns=21, payload=b"123456789"))

    assert session.rejected_frames == 3
    assert session.rejection_counts == {
        "sequence_not_increasing": 1,
        "capture_time_backwards": 1,
        "payload_too_large": 1,
    }
    assert session.buffered_frames == 1


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), -float("inf"), -1])
def test_wait_timeout_must_be_finite_and_non_negative(timeout):
    session = ObservationSession()

    with pytest.raises(ValueError, match="timeout"):
        session.next_cycle(timeout=timeout)


def test_coordinate_metadata_is_pinned_with_the_frame():
    session = ObservationSession()
    frame = _frame(1)
    session.publish(frame)

    cycle = session.next_cycle()

    assert cycle is not None
    assert cycle.frame.source_id == "hwnd:42"
    assert cycle.frame.coordinate_space == "window_physical_px"
    assert cycle.frame.origin_xy == (100, 200)
    assert cycle.frame.size_xy == (640, 480)


def test_guidance_with_a_deadline_goes_stale_and_is_dropped():
    now = [1_000_000_000]
    session = ObservationSession(clock_ns=lambda: now[0])
    session.update_instruction("inspect the page", ttl_ms=100)
    session.publish(_frame(1))

    fresh = session.next_cycle()
    assert fresh is not None
    assert fresh.instruction.text == "inspect the page"
    assert session.expired_instructions == 0

    now[0] += 500_000_000
    session.publish(_frame(2))
    stale = session.next_cycle(after_sequence=fresh.frame.sequence)

    assert stale is not None
    assert stale.instruction.text == ""
    assert stale.instruction.revision > fresh.instruction.revision
    assert session.expired_instructions == 1


def test_guidance_without_a_deadline_never_goes_stale():
    now = [1_000_000_000]
    session = ObservationSession(clock_ns=lambda: now[0])
    session.update_instruction("inspect the page")
    session.publish(_frame(1))

    cycle = session.next_cycle()
    now[0] += 10_000_000_000
    session.publish(_frame(2))
    later = session.next_cycle(after_sequence=cycle.frame.sequence)

    assert later is not None
    assert later.instruction.text == "inspect the page"
    assert session.expired_instructions == 0


def test_a_deadline_must_be_a_sane_number():
    session = ObservationSession()

    with pytest.raises(ValueError, match="ttl_ms"):
        session.update_instruction("go", ttl_ms=-1)
    with pytest.raises(ValueError, match="ttl_ms"):
        session.update_instruction("go", ttl_ms=True)
