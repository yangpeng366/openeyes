"""Bounded, read-only state for a caller-driven visual observation session.

Capture, model calls, overlays and desktop actions stay outside this module.
Frames live in one replaceable slot; each cycle pins both its frame and the
task-guidance revision so an in-flight decision cannot change underneath it.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class ObservationFrame:
    """One encoded frame and the coordinate system its pixels use."""

    sequence: int
    captured_monotonic_ns: int
    source_id: str
    coordinate_space: str
    origin_xy: tuple[int, int]
    size_xy: tuple[int, int]
    payload: bytes

    def __post_init__(self) -> None:
        if (not isinstance(self.sequence, int) or isinstance(self.sequence, bool)
                or self.sequence < 1):
            raise ValueError("frame sequence must be positive")
        if (not isinstance(self.captured_monotonic_ns, int)
                or isinstance(self.captured_monotonic_ns, bool)
                or self.captured_monotonic_ns < 1):
            raise ValueError("capture timestamp must be positive")
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise ValueError("frame source_id must not be empty")
        if (not isinstance(self.coordinate_space, str)
                or not self.coordinate_space.strip()):
            raise ValueError("frame coordinate_space must not be empty")
        if (len(self.origin_xy) != 2
                or any(not isinstance(value, int) or isinstance(value, bool)
                       for value in self.origin_xy)):
            raise ValueError("frame origin_xy must contain integer x and y")
        if (len(self.size_xy) != 2
                or any(not isinstance(value, int) or isinstance(value, bool)
                       or value <= 0 for value in self.size_xy)):
            raise ValueError("frame size_xy must contain positive width and height")
        if not isinstance(self.payload, bytes) or not self.payload:
            raise ValueError("frame payload must be non-empty bytes")
        object.__setattr__(self, "origin_xy", tuple(self.origin_xy))
        object.__setattr__(self, "size_xy", tuple(self.size_xy))


@dataclass(frozen=True)
class InstructionRevision:
    """Task guidance; this is not a mutable system-policy prompt."""

    revision: int
    text: str
    updated_monotonic_ns: int

    #: When the guidance goes stale, in the same monotonic clock as
    #: ``updated_monotonic_ns``. ``None`` means it never goes stale on its own.
    expires_at_monotonic_ns: int | None = None

    def is_expired(self, now_monotonic_ns: int) -> bool:
        """Whether the guidance is past its deadline.

        Expiry is decided by the caller, never guessed: guidance without a
        deadline never expires, and guidance with a deadline expires only
        once that deadline has actually passed.
        """
        if self.expires_at_monotonic_ns is None:
            return False
        if (not isinstance(now_monotonic_ns, int)
                or isinstance(now_monotonic_ns, bool)
                or now_monotonic_ns < 1):
            raise ValueError("now_monotonic_ns must be a positive integer")
        return now_monotonic_ns >= self.expires_at_monotonic_ns


@dataclass(frozen=True)
class ObservationCycle:
    """Immutable inputs pinned for one model/decision cycle."""

    frame: ObservationFrame
    instruction: InstructionRevision


class ObservationSession:
    """Keep only the newest frame and apply guidance changes between cycles.

    This class is deliberately inert: callers supply frames and decide what
    to do with a returned cycle. No capture, network, model, overlay or input
    operation is performed here.
    """

    def __init__(
        self,
        *,
        initial_instruction: str = "",
        max_frame_bytes: int = 8 * 1024 * 1024,
        strict_frame_validation: bool = False,
        clock_ns=time.monotonic_ns,
    ) -> None:
        if not isinstance(initial_instruction, str):
            raise TypeError("initial_instruction must be a string")
        if (not isinstance(max_frame_bytes, int)
                or isinstance(max_frame_bytes, bool)
                or max_frame_bytes < 1):
            raise ValueError("max_frame_bytes must be positive")
        if not isinstance(strict_frame_validation, bool):
            raise TypeError("strict_frame_validation must be a bool")
        if not callable(clock_ns):
            raise TypeError("clock_ns must be callable")
        self._condition = threading.Condition()
        self._clock_ns = clock_ns
        self._max_frame_bytes = int(max_frame_bytes)
        self._strict_frame_validation = strict_frame_validation
        self._latest: ObservationFrame | None = None
        self._last_sequence = 0
        self._last_capture_ns = 0
        self._last_consumed_sequence = 0
        self._dropped_frames = 0
        self._rejected_frames = 0
        self._rejection_counts: dict[str, int] = {}
        self._expired_instructions = 0
        self._stopped = False
        self._instruction = InstructionRevision(0, initial_instruction, clock_ns())

    def publish(self, frame: ObservationFrame) -> bool:
        """Replace the buffered frame.

        A producer-facing validation failure does not terminate the capture
        loop: by default the frame is rejected, counted and ``False`` is
        returned. Set ``strict_frame_validation=True`` when a caller wants
        validation failures to raise for contract tests or development.
        """
        if not isinstance(frame, ObservationFrame):
            raise TypeError("frame must be an ObservationFrame")
        with self._condition:
            if self._stopped:
                return False
            if len(frame.payload) > self._max_frame_bytes:
                return self._reject_frame(
                    "payload_too_large",
                    "frame payload exceeds max_frame_bytes",
                )
            if frame.sequence <= self._last_sequence:
                return self._reject_frame(
                    "sequence_not_increasing",
                    "frame sequence must increase",
                )
            if frame.captured_monotonic_ns < self._last_capture_ns:
                return self._reject_frame(
                    "capture_time_backwards",
                    "frame capture timestamps must not go backwards",
                )
            if (self._latest is not None
                    and self._latest.sequence > self._last_consumed_sequence):
                self._dropped_frames += 1
            self._latest = frame
            self._last_sequence = frame.sequence
            self._last_capture_ns = frame.captured_monotonic_ns
            self._condition.notify_all()
            return True

    def _reject_frame(self, reason: str, message: str) -> bool:
        """Count a rejected producer frame and apply the strictness policy."""
        self._rejected_frames += 1
        self._rejection_counts[reason] = self._rejection_counts.get(reason, 0) + 1
        if self._strict_frame_validation:
            raise ValueError(message)
        return False

    def update_instruction(
        self,
        text: str,
        *,
        ttl_ms: int | None = None,
    ) -> InstructionRevision:
        """Publish replacement task guidance for the next observation cycle.

        ``ttl_ms`` gives the guidance a deadline. Past the deadline the
        guidance goes stale and the next cycle carries no instruction at all,
        rather than an instruction that is quietly wrong. A cycle already
        returned keeps the guidance it was pinned with.
        """
        if not isinstance(text, str):
            raise TypeError("instruction text must be a string")
        if ttl_ms is not None and (
                not isinstance(ttl_ms, int) or isinstance(ttl_ms, bool) or ttl_ms < 0):
            raise ValueError("ttl_ms must be a non-negative integer or None")
        with self._condition:
            if self._stopped:
                raise RuntimeError("observation session is stopped")
            now = self._clock_ns()
            expires = None if ttl_ms is None else now + ttl_ms * 1_000_000
            self._instruction = InstructionRevision(
                self._instruction.revision + 1,
                text,
                now,
                expires,
            )
            self._condition.notify_all()
            return self._instruction

    def _degrade_expired_instruction(self) -> bool:
        """Replace guidance that went stale with no guidance at all.

        Returns whether something was degraded. The replacement is a new
        revision with empty text, so a consumer can see that the guidance
        changed and can count it.
        """
        if not self._instruction.is_expired(self._clock_ns()):
            return False
        self._instruction = InstructionRevision(
            self._instruction.revision + 1,
            "",
            self._clock_ns(),
            None,
        )
        self._expired_instructions += 1
        return True

    def next_cycle(
        self,
        *,
        after_sequence: int = 0,
        timeout: float | None = None,
    ) -> ObservationCycle | None:
        """Wait for a newer frame and atomically pin its current guidance."""
        if (not isinstance(after_sequence, int) or isinstance(after_sequence, bool)
                or after_sequence < 0):
            raise ValueError("after_sequence must not be negative")
        if (timeout is not None
                and (isinstance(timeout, bool)
                     or not isinstance(timeout, (int, float))
                     or not isfinite(timeout) or timeout < 0)):
            raise ValueError("timeout must be finite and not negative")
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while not self._stopped:
                frame = self._latest
                if frame is not None and frame.sequence > after_sequence:
                    self._degrade_expired_instruction()
                    self._last_consumed_sequence = max(
                        self._last_consumed_sequence, frame.sequence)
                    return ObservationCycle(frame, self._instruction)
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                self._condition.wait(remaining)
            return None

    def stop(self) -> bool:
        """Idempotently stop waiters and release the buffered frame reference."""
        with self._condition:
            if self._stopped:
                return False
            self._stopped = True
            self._latest = None
            self._condition.notify_all()
            return True

    @property
    def stopped(self) -> bool:
        with self._condition:
            return self._stopped

    @property
    def dropped_frames(self) -> int:
        """Frames overwritten before a cycle consumed them."""
        with self._condition:
            return self._dropped_frames

    @property
    def rejected_frames(self) -> int:
        """Frames refused by validation without replacing the latest frame."""
        with self._condition:
            return self._rejected_frames

    @property
    def rejection_counts(self) -> dict[str, int]:
        """Validation refusal counts keyed by stable reason."""
        with self._condition:
            return dict(self._rejection_counts)

    @property
    def strict_frame_validation(self) -> bool:
        """Whether producer validation failures are raised."""
        return self._strict_frame_validation

    @property
    def expired_instructions(self) -> int:
        """How many guidance revisions went stale and were dropped."""
        with self._condition:
            return self._expired_instructions

    @property
    def buffered_frames(self) -> int:
        """The session retains zero or one encoded frame."""
        with self._condition:
            return int(self._latest is not None)
