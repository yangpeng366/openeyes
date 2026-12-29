"""Structured error codes, so a caller can route on them.

A sentence a human reads is not a contract: it changes with the author.
These codes do not. An agent decides what to do next - queue, degrade,
ask a human - by reading the code, not by matching on prose.

They are plain strings so that they survive JSON, MCP responses and
CLI output without any wrapper.
"""
from __future__ import annotations

#: The semantic path could not reach the control, and nothing may take the
#: foreground on the user's behalf, or an explicit foreground request failed.
BACKGROUND_UNAVAILABLE = "BACKGROUND_UNAVAILABLE"

#: The disturbance budget for this minute is used up.
BUDGET_EXCEEDED = "BUDGET_EXCEEDED"

#: The pointer could not be placed on the requested point, so no button
#: event was sent.
INPUT_UNAVAILABLE = "INPUT_UNAVAILABLE"

#: An input attempt raised or its landing could not be confirmed after
#: delivery; a button event may already have been sent.
INPUT_UNCONFIRMED = "INPUT_UNCONFIRMED"

#: The physical input lease was not granted within its deadline.
LEASE_TIMEOUT = "LEASE_TIMEOUT"

#: Another agent is already acting on this target.
TARGET_CONFLICT = "TARGET_CONFLICT"

#: The control offers no operation that can be delivered without the
#: pointer.
NO_SEMANTIC_PATH = "NO_SEMANTIC_PATH"

#: The accessibility tree could not be read, so no claim can be made about
#: the control any more.
OBSERVATION_UNAVAILABLE = "OBSERVATION_UNAVAILABLE"

#: The live control is no longer the one the selector originally resolved.
TARGET_CHANGED = "TARGET_CHANGED"

#: Every code this package can raise, for callers that want to validate.
ALL_CODES = (
    BACKGROUND_UNAVAILABLE,
    BUDGET_EXCEEDED,
    INPUT_UNAVAILABLE,
    INPUT_UNCONFIRMED,
    LEASE_TIMEOUT,
    NO_SEMANTIC_PATH,
    OBSERVATION_UNAVAILABLE,
    TARGET_CHANGED,
    TARGET_CONFLICT,
)
