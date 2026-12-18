# Continuous Observation Prototype

`openeyes.agent.ObservationSession` is an offline coordination primitive, not
a screen-capture or model integration. A caller publishes encoded frames and
asks for the next observation cycle. The session retains at most one frame,
so a slow consumer sees the newest state instead of building an unbounded
backlog.

Each frame carries a strictly increasing sequence, a monotonic capture time,
source identity, coordinate-space name, origin and dimensions. The caller must
keep those coordinates consistent with the declared space; downstream actions
must use the exact frame that produced their target.

`publish` returns `True` when a frame becomes the latest frame and `False` when
the session is stopped or validation rejects it. By default, oversized payloads,
non-increasing sequences and backwards capture timestamps are counted in
`rejected_frames` / `rejection_counts` and do not replace the buffered frame.
They do not raise into a capture producer. Set
`strict_frame_validation=True` to raise `ValueError` for those validation
failures during tests or development. A non-frame argument remains a programming
error and raises `TypeError`.

Task guidance is replaceable and revisioned. `next_cycle` atomically pins one
frame and one guidance revision. An update made while a model call is in
flight is visible to the next cycle, not retroactively applied to the current
one. This is deliberately not a mutable system prompt: system policy remains
fixed, while task guidance is a separate input. Realtime providers may support
their own append, cancel or barge-in events, but those semantics are
provider-specific and are not implied by this class.

`stop` wakes blocked readers, clears the buffered frame and refuses later
publishes. A cycle already returned to a caller remains that caller's
in-memory reference; cancellation of an in-flight model or action must be
implemented and verified by the integration layer. No image is written to
disk by this module.

The single-frame slot favors freshness and bounded memory over visual history.
Motion or temporal reasoning will need a separately bounded short history or
a provider-native video stream. The prototype has no capture loop, OCR/VLM,
audio path, overlay, decision layer or desktop actions.


## What changed, and when it is worth a model call

The slot above answers "what does the screen look like now". It does not
answer "what changed while the model was busy": a change that appeared and
disappeared between two cycles leaves nothing behind, and a burst of changes
collapses into one frame with no account of itself. `dropped_frames` counts
what was overwritten; it is not a change detector.

`openeyes.agent.change` is the companion. A caller reports what it saw
changing - an element, a text region, a region of pixels, an action it took -
and the module keeps a bounded, merged summary of everything since the last
delivered cycle, then decides whether that summary is worth a model call:

- **settled** - the screen has been quiet for `quiet_ms`;
- **max_wait** - the change has been held for `max_wait_ms`, however busy the
  screen is. This is the latency floor; without it a busy screen would never
  be reported;
- **budget_refused** - the per-minute budget turned something away. A refusal
  is a fact about the screen, so it is reported rather than hidden;
- **waiting** - not yet;
- **idle** - nothing reportable at all. "Nothing" stays distinguishable from
  "the detector is dead".

The pending summary is bounded by `max_events`, by `max_summary_chars`, by a
per-minute budget and by a dedup window, so a slow consumer cannot make the
producer grow memory. When a bound bites, the summary says so:
`dropped_count` and `truncated` travel with it.

`summary_through(sequence)` answers the question a consumer actually has:
"what changed as of the observation I am about to act on". A change reported
while the consumer was reading cannot leak into the answer it is about to act
on, the same way `next_cycle` pins the frame and the guidance together.

The module has no diff engine. It never compares two snapshots: the caller
detects and reports, and this merges and bounds. It also has no version axis
over content: the `sequence` here is an observation sequence, matching
`ObservationFrame.sequence`, not an edit-history round.


## Guidance that goes stale

`update_instruction(text, ttl_ms=...)` gives the guidance a deadline in
the same monotonic clock as the frames. Past the deadline the guidance degrades
to *no instruction* and `expired_instructions` counts it, because an expired
instruction that is still applied is worse than no instruction at all. A cycle
already returned keeps the guidance it was pinned with; guidance without a
deadline never goes stale on its own.

Run the offline contract tests with:

```powershell
python -m pytest tests/test_observe.py -q
```

Measure the local coordination overhead with synthetic frames:

```powershell
python examples/bench_observation.py --frames 10000 --payload-bytes 262144
```

This benchmark reuses one encoded byte payload and measures session object
creation, locking, publishing and cycle retrieval. It does not measure screen
capture, image encoding, provider transport, model latency or end-to-end task
quality, so its throughput must not be presented as a desktop-agent speedup.

Measure the change accumulator on its own:

```powershell
python examples/bench_changes.py --events 20000 --payload-chars 24
```

That benchmark measures merging and summarising, and the flush decision. It
does not measure change *detection*: deciding that something changed is the
caller's job, and its cost is the cost of the backend that produces it.
## Which controls changed

`openeyes.agent.element_diff` answers the question the change accumulator then
carries: given two element lists, what changed? The unit is the element - not the
character and not the pixel. An element has an identity that survives a move, so
"moved" is distinguishable from "gone and another one arrived", which a
character diff and a pixel diff both cannot say.

Identity is `automation_id` when the backend offers one, because that is the
identifier the accessibility tree gives a control and it keeps pointing at the
same control when the label changes at runtime - a countdown, a spinner, a status
line. Without it the identity is the control type plus the visible name. Two
elements that still share an identity are told apart by position, so a page with
two unnamed OK buttons does not merge them into one.

The delta has four kinds - added, removed, moved, changed - and `changed` names the
attribute that changed: the label, the enabled flag, the visible flag, the focus, the
selected flag, the class, or the place in the parent chain. A control that keeps
its `automation_id` but changes its label is the *same control with a new label*,
not a removal plus an addition, and the delta says so.

Every report carries the control's *name*, not only its identity: `id:btn_1` is
precise and useless to read. The identity is how the diff matches; the name is
what a reader needs.

The delta is bounded: `max_per_kind` caps each kind, and anything beyond is
counted in `dropped` with `truncated` set. `to_change_events` turns the delta into
the events the accumulator merges.

What the diff cannot see today: the *value* of a text field. `Element` has no
`value` field, so a field whose value changed looks unchanged to this diff even
though the DOM probe already collects it and throws it away on the way into the
element schema. Until the schema carries it, a value change is a text-level fact,
not an element-level one.


Measure the element diff on its own:

```powershell
python examples/bench_element_diff.py --elements 250 --changed 5
```

That benchmark compares two synthetic element lists. It does not measure the
scan that produced them: enumerating a window's accessibility tree costs what it
costs, and the diff is the cheap half.
