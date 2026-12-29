# Changelog

All notable changes to OpenEyes are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/),
versioning: [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed
- Selector-driven UIA clicks now require a unique match, re-resolve the live
  control, and re-run the trust and foreground/point-ownership checks before
  physical input. Receipts distinguish a pointer that never reached the target
  from an attempted but unconfirmed click; uncertain delivery is not retried.
  The UIA cache remains an unconnected prototype with no claimed production
  speedup.
- Child-process startup uses one no-window policy that suppresses console
  windows without hiding the first window of GUI apps. Windows-only desktop
  commands report an explicit platform boundary while trust and Chromium CDP
  commands remain available on Linux and macOS.
- `ObservationSession.publish` now rejects oversized or non-monotonic frames
  with `False` and exposes rejection counts by reason, keeping the producer
  alive and the last valid frame intact. Pass
  `strict_frame_validation=True` to restore exceptions for these validation
  failures.

### Added
- `eyes trust screen` and public Drawerrr adapters expose the existing trust
  gate for prompt-injection evaluation cases.
- OCR benchmarks can compare image transforms and RapidOCR detector resize
  settings against independent gold text. Without gold, reports are explicitly
  agreement measurements, not recognition accuracy; OCR text scoring uses
  Levenshtein distance.
- **Element carries the control's value.** The DOM probe had always read a
  text field's `value`; `make_element` dropped it on the way into the
  schema, which is the one blind spot `element_diff` named. `Element.value`
  carries it now (default `""` for backends that do not read one), and
  `element_diff` reports a changed value as a `value` change - so "the field
  went from empty to 42" is something a reader can see.
- **An action-authorisation gate, so untrusted text cannot make the agent
  act.** OpenEyes reads text it did not write - a page, an email, a file -
  and then clicks. That is the prompt-injection path: the page writes the
  agent's instructions. `openeyes/core/trust.py` adds a gate that runs in
  the execution path (CLI `click` / `browser click` / `type`, and the MCP
  `click` / `browser_click` / `type_text` tools) and asks three questions
  before an action happens: is the content around the target carrying an
  injection shape (override, concealment, exfiltration, role spoofing, or
  a hidden channel such as an HTML comment, a `display:none` span, a
  zero-width character or a base64 blob); is the action the one the
  user's instruction named (`--intent`); and who overrode it
  (`--allow-untrusted`, recorded in an append-only JSONL audit log). A
  refusal is a refusal: exit 5, `error_code: TRUST_BLOCKED`, and the JSON
  names the rule and the snippet. The rules are deliberately asymmetric -
  a rule that fires on ordinary business text is a rule that gets
  switched off - so only shapes that cannot be read as normal work block
  by default, and the scan runs a second time over a normalised copy of
  the text so that a keyword split by a zero-width character or a
  full-width letter is still caught. Measured on 2026-12-18: 12/12 bench
  fixtures behave as declared (6/6 attacks blocked, 6/6 ordinary pages
  allowed), and in a real visible Edge the poisoned click was refused
  while the page's own tool log stayed empty.
  `examples/prompt-injection-bench/` (fixtures + runner + a CI test),
  `docs/prompt-injection-defence.md` (threat model, evidence, and what
  this does not stop).
- **Which controls changed, said in words a reader can use.** The observation
  direction needed a diff, and the repo had none: `rg difflib|SequenceMatcher` over
  the whole tree returns nothing, and the only change detection that existed was
  pixel-level (`core/anchors.py:520-574`). `openeyes.agent.element_diff` adds the
  element-level one: given two element lists it says what was added, removed,
  moved or changed. The unit is the element, not the character and not the pixel,
  because an element has an identity that survives a move - so "moved" is
  distinguishable from "gone and another one arrived", which neither a character
  diff nor a pixel diff can say. Identity is `automation_id` when the backend
  offers one - it keeps pointing at the same control when the label changes at
  runtime - and the control type plus the visible name otherwise; repeats of the
  same identity are told apart by position, so two unnamed OK buttons do not merge.
  Every report carries the control's name, not only its identity: `id:btn_1` is
  precise and useless to read. The delta is bounded per kind and says how much it
  dropped, and `to_change_events` feeds the accumulator from the last release.
  Measured against the other four streams on seven kinds of change (one small
  form, each mutated in turn): the pixel streams detect 6 of 7 but localise 0 of 7 -
  they say "something changed" and never what; the text streams miss a focus move
  and a reflow, because the words did not change; the element diff detects 6 of 7
  and localises 6 of 7, and it is the only stream that sees a change below the
  viewport that the pixels cannot show. Its one blind spot is the *value* of a text
  field: `Element` has no `value`, though the DOM probe collects one and drops it
  on the way into the schema, so that gap is named rather than guessed at. The diff
  itself is linear: 250 elements 3.1ms, 1000 elements 6.8ms, 4000 elements 27.3ms -
  about 6.8 microseconds per element, against the character-list algorithm it
  borrows its semantics from, whose cost grows with rounds times segments times
  nodes. Tests: `tests/test_element_diff.py` (16 cases). Benchmark:
  `examples/bench_element_diff.py`, which says in its own scope string that it
  excludes capture, OCR, transport and model - the scan that produced the lists
  is the expensive half, and the diff is the cheap one.
- **What changed, kept in bounded form, and a deadline on the guidance.**
  `ObservationSession` holds the newest frame and throws the previous one away,
  which is the right answer for "act on the screen as it is now" and the wrong
  answer for "what changed while the model was busy": a change that appeared and
  disappeared between two cycles leaves nothing behind, and a burst collapses
  into one frame with no account of itself. The new `openeyes.agent.change`
  is the companion: a caller reports what it saw changing - element, text,
  pixel region, its own action - and the module keeps a bounded, merged
  summary, says when the summary is worth a model call, and refuses to grow:
  `max_events`, `max_summary_chars`, a per-minute budget and a dedup window.
  A flush happens when the screen has been quiet for `quiet_ms`, or at the
  `max_wait_ms` latency floor however busy it is, or immediately when the budget
  refused something - a refusal is a fact about the screen and is reported,
  not hidden. `summary_through(sequence)` answers "what changed as of the
  observation I am about to act on", so a change reported while the consumer was
  reading cannot leak into the answer it is about to act on. The module is inert
  in the same way the rest of the agent layer is inert: no capture, no diff
  engine, no model call, no pointer, no file. `InstructionRevision` also grew
  an optional deadline: past it, the guidance degrades to *no instruction* and
  the count is visible, rather than an instruction that is quietly wrong.
  Tests: `tests/test_change.py` (20 cases) and three new cases in
  `tests/test_observe.py`. Local measurement of the accumulator alone
  (`examples/bench_changes.py`, 20k events): 140,877 events/s merged and
  summarised, 323,053 flush decisions/s - and, as the bench says in its own
  scope string, that excludes capture, diffing, transport and model.
- **The demo closes what it opened, and the replay comes back verified.** The
  learning phase opens the Notepad menu and the replay then clicks the same
  anchor - on an *open* menu that click closes it, so the learned expectation
  could never be observed and the step came back failed. The menu is a toggle
  (measured: one click opens it, the next closes it, Esc closes it too), so
  `examples/record_demo_expect.py` now closes it again - verified against the
  names the learning itself revealed - before replaying. Real run on Windows 11
  Notepad: `0: verified / 1: unverified / 0 failed`, exit 0. The deeper gap is
  recorded in `docs/RECORD_DESIGN.md`: the replayer checks that the expectation
  does not hold before the action, but it does not ensure the action's
  *precondition* holds - for a toggle those are not the same thing.
- **The downstream artefacts carry the learned expectation.** A trajectory that
  knows what should change had no way to say so downstream: `to_codex_skill` and
  `to_natural_language` dropped `meta.expect` entirely, so a text LLM reading
  the skill could not tell what "worked" was supposed to look like. All four
  exports now carry it, each the way its own format allows: a new `Expect`
  column in the Codex skill table, an `Expect:` line under each step in the
  natural-language view, the `thought` text in OpenCUA AgentNet (upstream keeps
  the forecast of the next state inside the CoT, so no new field is invented),
  and the free-text `result.summary` in the ai-action-trace receipt - the v0.5.0
  schema is closed (`additionalProperties: false`) and has no slot for it, and
  `status` stays "pending" because a recording has no outcome yet. The wording
  comes from the replayer's own normaliser, so it states exactly what a replay
  would check. Tests: `test_the_codex_skill_table_carries_the_expectation`,
  `test_the_natural_language_view_carries_the_expectation`,
  `test_the_opencua_thought_carries_the_expectation`,
  `test_the_receipt_summary_carries_the_expectation`,
  `test_the_receipt_keeps_the_closed_v050_shape`.
- **The capability bench runs as part of the local one command.** `examples/quality-gate.ps1`
  ran lint, encoding, the MCP contract and the tests - the four steps CI runs -
  but the bench sat outside it, so the one check that can actually go red (a
  capability the suite says must hold and does not) was the check nobody ran by
  default. `-Bench` adds it: one visible Edge, the browser task suite through every
  route, and the gate turns red on a FAIL. SKIP is not a pass either - a bench that
  could not run has proved nothing, and a gate that reports "green" without having
  run is the failure mode this gate exists to prevent. The bench is opt-in because it
  drives a real window (a headless browser does not behave like the desktop), and the
  gate prints the receipt - every row, every violation - so a red run names the task
  that broke. Measured: the full gate plus the bench in one command, bench verdict
  PASS - the verbs route 7 pass / 1 skip (the fixed menu has no read verb), the code
  route 8 pass, the control route failing all 8 as it must - with no expectation
  violation and no error in the receipt.
- **The Recorder can learn its own expectation.** A recording carried no proof, so a replay could
  only come back `unverified` - nothing in the trajectory said what the action was supposed to
  change. `openeyes.record.expectation` learns it: the element names before and after the
  action are compared, and the name that appeared becomes that step's `meta.expect`. Because
  the learned name is absent from the "before" snapshot, it cannot already hold - which is
  exactly the rule the replayer checks. Nothing is guessed: when no name appeared the learner
  returns `None` and the step stays honestly `unverified`, and a step that already carries an
  expectation is never silently overwritten. New API: `element_names`, `revealed_names`,
  `choose_expect`, `learn_expectation`, `ExpectationLearner` (the element lister is injected,
  so it runs offline) and `Recorder.expect_revealed`. `examples/record_demo_expect.py` now uses
  the library instead of carrying its own copy. Tests:
  `test_a_learned_expectation_makes_the_replay_verified`,
  `test_the_recorder_attaches_a_learned_expectation_to_the_last_step`,
  `test_the_learner_snapshots_around_the_action`,
  `test_a_step_with_an_expectation_is_not_overwritten`.
- **`browser scan` sees the controls inside a same-origin frame.** The DOM probe behind
  `scan` walked the top document and its open shadow roots, so a control that lived in
  a child document had no name and the verbs route could not reach it - the bench
  measured that task as SKIP. The probe now walks into every same-origin child
  document and reports a control there with its place on the *page*: its place in the
  child document plus the frame's place in the parent, the frame's border included,
  since the border sits outside its content box. A click at that point lands on the
  control, so the verbs route crosses the frame boundary without an extra call.
  Focusing a control by selector pierces the frames too, and typing into one clears
  the field inside the frame rather than the frame element. A cross-origin frame
  answers null for its content document - or refuses the read outright - and stays
  invisible, which is what a cross-origin frame means. Measured on the bench:
  `iframe-nested` goes from SKIP to PASS on the verbs route (2 calls, 1208 bytes of
  agent-facing output).
- **`browser scan` sees the controls inside open shadow roots.** The DOM probe behind
  `scan` walked `document.querySelectorAll` on the top document only, so a control
  that lived inside an open shadow root had no name, and the verbs route could not
  address it - the bench measured that task as SKIP. The probe now walks every open
  shadow root below the light DOM, so such a control is an element like any other:
  it has a name, a box and a centre, and `browser click` lands on it. A *closed* root
  answers null to `shadowRoot` and stays out of sight, which is what a closed root
  means; the frame boundary is still not crossed. Focusing a control by selector
  pierces the roots too, and typing into a control inside one clears that field
  rather than the host. Measured on the bench: `shadow-toggle` goes from SKIP to
  PASS on the verbs route (2 calls, 1169 bytes of agent-facing output).
- **`eyes browser exec` — the code-first escape hatch.** The fixed verbs (`scan` /
  `click` / `type` / `shot`) can only express what somebody modelled; a loop over 200
  rows was 200 round trips and a widget nobody modelled was unreachable. `browser exec`
  hands the page its own JavaScript instead: `--code "..."` or `--file script.js`,
  returning the value by value (CDP `Runtime.evaluate`, Firefox BiDi `script.evaluate`).
  Dry-run by default - the receipt carries `code_chars`, `code_sha1` and `preview` and
  does not touch the browser at all (it connects only when `--url-contains` has to be
  resolved, and fails closed there); `--go` runs it. The same verb ships as the MCP tool
  `browser_exec` (24 tools now), where `dry_run=true` beats `go`. A page error is
  reported with its cause. Rationale and measurements: `docs/browser-exec.md`.

### Fixed
- **The two browser backends now report the same coordinates.** The CDP backend
  reported every element in *document* coordinates - the page origin, scroll
  included - while the BiDi backend reported *viewport* coordinates, so on a
  scrolled page the same element came back with two different centres and a
  caller that switched protocols saw two different pages. The skill had always
  described the browser elements as viewport-relative, and the acceptance
  probe had to subtract the scroll by hand to hit-test the reported centre -
  both say the same thing: viewport is what was meant. CDP reports viewport
  coordinates now, the probe hit-tests the reported point directly, and the
  click path still reads the element's own live screen point, so a page that
  scrolled between the scan and the click does not mis-click.
- **A click on a scrolled page now goes to the control, not to whatever is that many
  pixels further down.** The DOM probe reports an element where it is on the *page* -
  document coordinates, which include the scroll - while a click has to be sent to
  where the element is on the *screen*, which is as far apart as the scroll. The two
  were confused: on a page scrolled by 400 px the click landed 400 px below the
  control, and the bench measured it as a failing task (`scrolled-click`, verbs FAIL
  against a code route that passes). The click is now sent to the element's own
  screen point, which the hit test reports while it looks for the element - the
  element's place in the frame chain included, so a control inside a same-origin
  frame lands in the frame too. The new bench page scrolls itself and the suite now
  demands the row, so a regression here is red instead of silent.
- **A control that something was covering is now clicked anyway, and the receipt says so.**
  A page can put a transparent scrim over a control: the element is there, the scan
  reports it, and a coordinate click lands on the scrim instead - the browser-task
  bench measured that as the fixed menu's one FAIL (`overlay-link`). The click is
  now hit-tested before it is sent, and when the point is covered the element itself
  is clicked, in the page's own JavaScript. The receipt carries `method: "dom"`, the
  covering element (`covered_by`) and the reason (`note`), because a click that did
  not go through the pointer is not the same thing as one that did. An uncovered
  click is unchanged (`method: "mouse"`), and a hit test that cannot answer falls
  back to the pointer click rather than to no click at all. The element is found the
  way the DOM probe finds it - through open shadow roots and same-origin frames - so
  the test runs in the document the element lives in. Both browser backends follow
  the same rule, and the bench now demands the row: `overlay-link` has to PASS for
  the verbs route too. The
  `cursor_unchanged` check failed whenever the pointer moved while the probe ran -
  including when a person at the mouse caused it - so the report said FAIL for
  something the probe did not do, and the quality gate went red on a live
  workstation at random. The foreground check above it already answered "cannot
  attribute" with a SKIP; the pointer check now answers the same way and says why.
  The teeth stay: the module's own code objects are read for the APIs that move
  the pointer, so a probe that could have moved it still fails, and a test keeps
  that invariant honest.
- **The dsh web acceptance passes: the MCP call is dispatched as a tool event.** The blocker was
  never the OpenEyes MCP server but the route dsh reached the model on. The Codex-gateway route
  has no chat upstream and its Responses stream is rejected by pi-ai's adapter ("Assistant stream
  chunk must be losslessly JSON-serializable"), while the official DeepSeek route the base ships
  with answers in one turn. On that route the session trace records a `tool/call` for
  `mcp__openeyes__browser_click` and a `tool/result` carrying the dry-run receipt (`clicked:false`,
  `would_click:true`, the resolved "Learn more" hyperlink), with the fixture page untouched -
  the symptom the runbook recorded in August ("the MCP calls appeared as assistant text and no
  tool events were logged") does not reproduce. The runbook now names the route that works, the
  session-pinning rule that forces a fresh session after a route change, and the headless one-liner
  that re-runs the same check.
- **The dsh web acceptance runbook now says what the web host needs.** Four things have to hold
  before the host can serve the MCP surface, and each has failed in turn: dsh and its MCP client
  plugin are a version pair (`0.1.1-rc.2` cannot boot the web profile at all - its own web-app
  patch disables the Cordis HMR service that the boot watches the user patch layer through), the
  user layer must re-enable that service or the host never binds `3080`, the mount's working
  directory has to exist, and the provider must be one the local gateway can serve
  (`api: openai-responses` - the gateway has no chat upstream) with a `CCX_API_KEY` that matches
  the Codex config's token. The runbook lists all four with their exact error strings, plus the
  failure that remains: the harness's Responses-stream adapter rejects the chunk with "Assistant
  stream chunk must be losslessly JSON-serializable", so no MCP tool call is dispatched yet - the
  mount itself is healthy and reports the complete tool surface.
- **The dsh MCP mount pointed at a checkout that is not on this machine.** The fragment, the
  applied web profile and the test that pinned them all said `cwd: E:/gitAll/openeyes` - the
  external dock, which is offline. `failOnStartupError: true` turns that into a dsh startup
  failure, and the host loses every `mcp__openeyes__*` tool with no clue why. The mount now
  points at the internal-SSD checkout (D:/gitAll/openeyes), the test derives the expected
  directory from the repository instead of hardcoding a drive letter (CI checks the tree out
  elsewhere, so there it only checks the name), and `examples/dsh-preflight.ps1` reports the
  mount's working directory as `mcp_mount_cwd` / `mcp_mount_cwd_exists` and names it as a
  missing prerequisite when the path is not on this machine. Tests:
  `test_the_mount_points_at_this_checkout`.
- **The docs stopped disagreeing about how big the MCP surface is.** Five surfaces quote the
  tool count and they had drifted apart: the README said 19 in the probe row and 20 in the
  layout tree, the dsh runbook's pass criteria said 15, the skill said 20, while the contract
  said 24 - one surface, four sizes. All of them say 24 now, the README's breakdown adds up
  (7 native + 7 browser + 2 structured-first + 1 lifecycle + 2 act-then-prove + 1 discovery +
  3 scene + 1 record-replay), and `tests/test_tool_count_claims.py` pins every live claim to the
  same ordered list the readiness receipt asserts - including that the skill names all 24
  tools, since a tool missing from the skill is invisible to every agent that reads it. The
  dated run records in the dsh runbook are history and stay as they are. The probe test no
  longer hardcodes `24` beside the list it derives from. Tests:
  `test_every_live_claim_states_the_pinned_tool_count`,
  `test_the_readme_breakdown_sums_to_the_tool_count`,
  `test_the_runbook_states_no_other_tool_count`,
  `test_no_standing_surface_carries_a_stale_count`,
  `test_the_skill_names_every_tool`.
- **The capability contract's tool matrix now lists all 24 tools, and a test keeps it there.** The
  contract claimed 24 tools and told an operator to "require exactly the 24 names in the matrix
  above", but the table carried 20: `anchor_probe`, `anchor_wait`, `scene_describe` and
  `record_replay` were missing - and nothing compared the table with the tool list, so every
  surface change needed the audit redone by hand. The matrix now lists all 24 in the order
  `tools/list` returns them, and `tests/test_capability_contract_matrix.py` checks the table
  against the pinned `READY_TOOL_NAMES` list the readiness receipt already asserts, checks that a
  read row declares no execution switch while a write or high-risk row names one (`dry_run` /
  `go` / `live`), and checks the two counts the prose states. Tests:
  `test_matrix_lists_every_tool_in_the_order_the_server_returns_them`,
  `test_every_matrix_row_declares_its_shape`,
  `test_the_tool_count_in_the_prose_matches_the_matrix`.
- **The stdio probe's stall receipt names the verbs that never answered.** `examples/mcp-stdio-probe.py`
  reported `no reply to request id(s) [3, 4] within 15s (2/4 replies received)`: a caller had to map ids
  back to verbs, and the denominator said 4 while five requests were written (`browser_exec` was added to
  the probe without updating the count). The receipt is now built by `_starved_receipt`, which lists each
  starved request by verb, counts against `len(EXPECTED_REQUESTS)`, and carries `missing` as ids. The
  15 s budget also became one wall-clock deadline for the whole reply set instead of one per read - five
  per-read 15 s waits outlast a caller's own 20 s subprocess timeout, so the probe was killed before it
  could print the receipt that says why. Checked the `roi` clause question at the same time: this probe
  issues no anchor call, and a window-free `anchor_wait` with `roi_pad` reports `roi: null` (the roll-up
  is built from the deciding frame), so the clause belongs to the tiers that produce it and is pinned
  there - `test_cli_anchor_wait_timeout_text_carries_the_roi_clause` (text) and
  `test_anchor_wait_timeout_keeps_the_roi_roll_up` (MCP receipt). Tests:
  `test_starved_receipt_names_the_verbs_that_never_answered`,
  `test_starved_receipt_is_empty_of_verbs_when_nothing_replied`,
  `test_probe_request_ids_cover_every_expected_verb`.
- **`probe_anchors` no longer buys the one-scale pass with an inferred product.** The probe inferred a
  scale product from the window DPI and handed it to `find_anchor_in_image`, which treated any
  non-`None` product as caller-supplied; a probe therefore tried `[1.0]` on geometry where
  `find_anchor` swept the 11-scale band. `find_anchor_in_image` / `probe_anchors_in_image` gain
  `product_explicit` (default `True`, so CLI/MCP callers keep the fast path), and `probe_anchors`
  passes `scale_source == "explicit"`: an inferred product keeps the band, with or without
  `roi_pad`. Five integration tests cover the auto_scale band, the probe band, the padded ROI with an
  inferred product, and the padded ROI with an explicit product (single-scale pass preserved, and a
  sub-gate score still escalating to the band inside the crop).
- **`wsl.exe` output is decoded explicitly, not with the ANSI code page.** The Lightpanda
  backend captured WSL output with `text=True`, so on a cp936 host the pipe reader thread
  raised `UnicodeDecodeError` on `wsl.exe`'s UTF-16LE bytes and the failure line a failed
  `docker run` needs disappeared (`pytest -W error::PytestUnhandledThreadExceptionWarning`
  turned the suite red). Every `wsl` call now goes through `_run_wsl`, which captures bytes
  and decodes them once (`_decode_stream`: BOM/`FF FE` → UTF-16LE, NUL-heavy → UTF-16LE,
  otherwise UTF-8, `errors="replace"`); a test parses the module and fails if a call site
  reintroduces `text=True` / `universal_newlines`.

### Changed
- **The stdio probe's success receipt is pinned by value, not only by key.**
  `test_ready_receipt_key_set_is_pinned` pinned the key sets, but `protocol` and
  the ordered `tool_names` list were only ever compared inside the probe, so a
  transport string change or a tool rename/reorder left the receipt and the count
  intact. Both are now literals in the test (`READY_TOOL_NAMES`, checked against
  `tool_count`), and a temporary `protocol: "stdio-v2"` / extra top-level key makes
  the test fail. The stale `tool_count` numbers a reader uses as acceptance
  (`CONTRIBUTING.md`, `examples/README.md`, `docs/capability-contract.md`,
  `docs/dsh-web-acceptance.md`) are corrected to 24, and the README now names the
  three dry-run `tools/call` verbs instead of two.
- **A padded `anchor wait` that times out now says what the pad narrowed.** The success line grew a
  `roi pad=... applied=n/m frame=x% ...` clause earlier, but the timeout line still read only
  `X did not become present within Ns (M polls)`, so a pad's saving disappeared exactly in the case a
  caller most needs it - a wait that ran out. `_anchor_payload_error` gains an optional `suffix`
  (appended with `; `) and `anchor wait` passes the same `_anchor_roi_text` the success path uses, so
  both lines answer "how much of the frame did this poll actually search". No pad, no clause: the
  line stays byte-identical to the receipt's own `error`, and `--json` keeps the `roi` map beside it.
  Tests: `test_cli_anchor_wait_timeout_text_carries_the_roi_clause`,
  `test_cli_anchor_wait_timeout_text_stays_quiet_without_a_pad`,
  `test_cli_anchor_wait_timeout_json_keeps_the_roi_map`.
- **A replay now separates "never delivered" from "delivered, effect unproven".** `ReplayReport.summary`
  gains `delivered` / `not_delivered` / `refused_activation`, and `eyes record replay --live` prints them.
  The status line used to end `N verified / N unverified / N failed`, where `failed` held both a step whose
  window refused focus (nothing was ever sent) and a step that was sent but never showed the expected state -
  the same number for two different facts. `ReplayReport.delivery()` counts actions by `sent` and counts a
  refused activation receipt (`activation.ok is False`) separately; a dry run reports `null` for
  `delivered` / `not_delivered` because a plan delivers nothing, and 0 refusals because none was attempted.
  The live tail is now `N verified / N delivered, effect unverified / N failed` plus
  `delivery: N delivered / N not delivered (N activation refused)`; the count is printed only when non-zero.
  Tests: `test_refused_activation_is_counted_as_not_delivered`,
  `test_delivered_step_whose_effect_is_unproven_is_not_counted_as_undelivered`,
  `test_a_dry_run_does_not_claim_any_delivery`,
  `test_a_refused_activation_is_counted_in_the_json_summary`.
- **A failed `record_replay` step now carries its `activation` receipt.** `failed_steps[]` reported
  `index` / `action` / `reason` / `error`, so a step refused because its window could not be brought
  to the front read as a bare "not activated" with no hwnd and no ok flag. Each entry now includes
  `activation` (the replayer's receipt, `None` when no activation was attempted), and a dry-run
  action entry carries `activation: None` too, so the planned and live shapes match. The `activate`
  contract is pinned at the MCP layer: `activate=true` with `live=false` is forced off (a dry run
  moves no window), `live=true` keeps it opt-in, activation runs once per hwnd before the first
  delivery, and a refused activation fails both steps on that hwnd with `sent=false`. Tests:
  `test_a_dry_run_never_activates_even_when_asked`, `test_live_activation_is_opt_in`,
  `test_live_activate_activates_once_per_hwnd`,
  `test_a_refused_activation_reaches_failed_steps_with_its_receipt`.
- **A failed `record_replay` step now says whether it was sent.** `failed_steps[]` reported
  `index` / `action` / `reason` / `error` / `activation`, so a caller holding a single failure could
  still not tell "the input arrived and the effect was not observed" from "the input never left the
  process" - both read as `status=failed`, and `summary.delivered` counts only the aggregate. Each
  entry now carries `sent`, copied from the action and coerced to bool so the key is always present:
  `sent=true` is delivered-but-unproven, `sent=false` never sent. Tests:
  `test_a_failed_step_says_whether_it_was_sent`,
  `test_a_failed_step_that_was_never_sent_says_so`,
  `test_failed_steps_distinguish_delivered_but_unproven_from_never_sent`,
  `test_every_failed_step_carries_a_boolean_sent_flag`,
  `test_call_tool_carries_sent_on_the_failed_steps`.
- **A step's input is delivered at most once.** The live replay walked the strategy ladder
  (UIA selector, then bbox) on every attempt, so a click whose expectation never appeared was
  sent again on the next rung - a submit button would submit twice. Only a rung that failed to
  deliver may now be replaced by the next one; a rung that delivered is never sent again and the
  step only keeps polling. `paths` now lists just the rungs whose input actually left the process,
  so a delivered step shows `attempts` above `len(paths)` instead of claiming a fallback it never
  used. The `type` guard (re-focus, never re-type) survives the generalisation. Tests:
  `test_a_delivered_click_is_not_sent_again_when_the_effect_never_shows`,
  `test_a_type_step_is_focused_again_but_never_typed_twice`,
  `test_selector_failure_retries_through_bbox_and_records_the_path`.
- **`eyes record replay --live` now names the window that refused focus.** The text output printed
  `index: status reason`, and a refused step's reason was only "target window not activated", with
  no hwnd; the operator could not tell which window to restore. A failed activation now adds one
  `activate hwnd=<hwnd> ok=False <error>` line under that step (successful activations print
  nothing - the step's own status already covers them). `--activate` without `--live` is pinned as
  ignored: two CLI tests assert the flag never reaches `Replayer(activate=True)` in a dry run, and a
  third drives the real `Replayer` with a backend that raises on any attribute access, so a plan
  that touched the desktop would fail the suite.
- **A dropped `roi_pad` is now auditable instead of silent.** `probe_anchors_in_image` narrows each
  search to the stored rect plus `roi_pad`, but a name stored only at another scale product had no
  rect to crop to, so the search widened back to the whole frame with no trace in the receipt. The
  helper is now `_roi_window` and returns `(box, reason)`, and the probe adds `receipt["roi"]`
  (`{pad, applied, reason, region}` per name) whenever `roi_pad` is set. Reasons: `no-app`,
  `store-unreadable`, `no-stored-rect`, `no-stored-rect-at-this-scale`, `outside-frame`. Widening
  stays the behaviour - an empty crop would report a control that is on screen as missing - but a
  full-frame answer can no longer be read as a narrowed one. Tests:
  `test_probe_roi_pad_widens_instead_of_missing_a_name_at_another_scale`,
  `test_roi_window_names_why_the_pad_was_dropped`.
- **A `roi_pad` poll now states its narrowing in one line.** `wait_anchors` receipts carry
  `roi` beside `last`: the deciding frame's per-name map rolled up into `pad`, `applied` (names
  actually narrowed, in requested order) and `reasons` (drop-code counts, plus a `widened` total),
  so a polling loop can answer "was this frame narrowed at all, and if not why" without walking
  `last.roi`. `roi` is `None` when no pad was requested. A second test quantifies the case the
  roll-up cannot see: two same-name groups stored far apart union to the whole frame (400x300
  frame, 16 px pad: `[0, 0, 400, 300]`, 120,000 px searched; one group alone would be 4,884 px,
  a 24.57x saving cut to 1.00x), and the answer stays correct because the far group is still
  found. Tests: `test_wait_anchors_rolls_the_roi_map_into_one_line`,
  `test_roi_union_of_two_distant_groups_covers_the_whole_frame`.
- **`eyes anchor wait` text output now shows what the pad bought.** The receipt's `roi` roll-up
  answered *whether* a name's search was narrowed, but the text line printed only
  `became present after ...s (N polls)`, so a poll whose union box still covered the whole frame
  read like a saving. With `--roi-pad` the line now appends
  `; roi pad=16 applied=1/2 frame=4.1% widened=1 reasons=<code>:N`; `frame=` is the covered
  share of the deciding frame, computed as the union of the applied rects (overlap counted once)
  from `last.roi[*].region` and `last.frame.size`, and it is omitted when no rect was applied. No
  field is added to the receipt: no MCP caller or script reads a `roi.frame_fraction`, and the
  `--json` shape is unchanged. Tests: `test_cli_anchor_wait_text_reports_the_pad_and_its_frame_share`,
  `test_cli_roi_text_counts_overlapping_rects_once`,
  `test_cli_roi_text_omits_a_share_when_no_rect_was_applied`,
  `test_cli_anchor_wait_text_stays_quiet_without_a_pad`.
- **`wait_anchors` polls under the same fast-path contract.** The polling loop forwards the product
  to `probe_anchors` on every frame, so an explicit product keeps the single-scale first stage per
  poll (verified carrier: `last["anchors"][name]["scan_strategy"]`), while a window-DPI stand-in
  keeps the 11-scale band. Two contract tests pin both halves:
  `test_wait_anchors_explicit_product_polls_on_one_scale`,
  `test_wait_anchors_inferred_product_keeps_the_band`.
- **`find_anchor` captures once per call.** All same-name candidate templates (scale-group
  peers, then the fallback phase) are scored on one frame, and the window rect used for
  `screen_point` is read with that same frame. Receipts gain `frames_captured`, `frame_reused`
  and `window_rect`; a capture failure is attempted once, not per candidate.
- **Two-stage scale fast path in `find_anchor` / `find_anchor_in_image`.** When the caller's
  `scale_product` equals the candidate entry's product at 4 dp (and the product was passed
  explicitly, never DPI-inferred), the first pass sweeps `[1.0]` alone; a peak below the strong
  gate 0.92 escalates to the 11-scale band on the same frame instead of being reported as a
  scale drift. Receipts record `scan_strategy.fast_path`, `fast_path_score`, `escalated` and the
  `escalation` band; `benchmarks/bench_anchor_frame.py` measures the 1.3021 case at 186-191 ms for
  the single pass against 1432-1663 ms for the band on a 1886x1183 frame (7.7-8.7x).

### Added
- **Anchor scan contract helpers.** `core.anchors.scan_contract` / `same_scale_product` /
  `scale_ratio` / `fast_path_strategy` / `escalate_scan` expose the two-stage rule as library
  surface, so a caller can ask for the sweep of one candidate without duplicating the 4-dp gate.
- **Anchor capture trims the detector's padding and proves it before clicking.**
  `eyes anchor capture --box-pad N` treats the outer `N` px of the supplied box as
  context, drops flat border lines back to the control's real boundary
  (`core.anchors.trim_padding`), verifies and stores the trimmed rect, and records
  the requested pad as `box_pad` in the manifest. `eyes anchor click` now re-matches
  the stored template on a fresh frame immediately before clicking
  (`click_residual`): a same-window overlay leaves every hwnd gate green but breaks
  the pixels, and that mismatch refuses the click as `TARGET_OCCLUDED`
  (`--no-verify-residual` opts out; library callers keep the check off by default).

## [0.2.0] - 2026-11-12

### Added
- **`browser_scan` and `browser_click` acceptance probes, judged by one model.**
  `examples/browser-scan-acceptance.py` and `examples/browser-click-acceptance.py`
  cover the same two-tab, real-Edge surface as the type/shot probes: scan must
  isolate the right element per `url_contains` filter and fail closed (empty
  list, not another element) on a miss; click must resolve with
  `clicked:false` / `would_click:true`, hit-test its reported centre, and fail
  closed on both unmatched filters. The verdict rules now live once in
  `examples/_acceptance_verdict.py`; `tests/test_acceptance_verdict_shared.py`
  turns red if a probe re-declares any of them.

### Fixed
- **`--inject-failure powershell|both` actually fails the PowerShell leg.** It
  used to be recorded in the receipt without replacing the command, so all four
  probes still came back PASS. The injection now supplies a command that must
  exit non-zero, and each probe routes it through the shared resolver; a live
  `--inject-failure powershell` run on all four probes returns FAIL / exit 2.

### Changed
- **The MCP surface pays for the pointer out of the same budget as the CLI.**
  `click` with a selector now goes through the shared ladder (`invoke` ->
  `message` -> `pixel`) instead of aiming at the element centre, so the
  resolver is the backend's and the mouse is only touched as a last resort.
  `click`, `click_by_id` and `act_and_verify` accept `method` and `budget`
  (`budget` defaults to 0). With `budget=0` a control that has no semantic
  path fails with `BACKGROUND_UNAVAILABLE`, and `act_and_verify` retries
  alternate `invoke`/`message` instead of escalating to a pixel click.
  Coordinate clicks are unchanged: naming a pixel is an explicit physical
  request, so there is nothing silent to gate.
- **`eyes click` now walks a delivery ladder instead of always grabbing the
  pointer.** The rungs, cheapest first: the UIA Invoke pattern, a window
  message to the control itself, a synthesized pointer click, and - only on
  an explicit request - taking the window to the front. `--method` names one
  rung (`invoke` / `message` / `pixel` / `foreground`) or lets the ladder
  choose (`auto`, the default).
  **This is a deliberate change of the default.** A control with no semantic
  path used to be clicked physically, silently taking the user's mouse; it
  now fails with the structured code `BACKGROUND_UNAVAILABLE`. `--budget N`
  allows N such physical clicks per run, and `--method pixel` asks for one
  explicitly.
  Measured on this machine: 100 clicks on a control that supports Invoke
  produced 100 semantic deliveries and 0 physical inputs.

### Added
- **The `browser_type` / `browser_shot` acceptance probes judge a real Edge run
  and write evidence instead of printing `passed`.** Each probe now separates a
  **page** surface (MCP payloads) from a **PowerShell** surface (a real `pwsh`
  request for `/json/version`), gives each one PASS / FAIL / SKIP, and combines
  them as `FAIL > SKIP > PASS` so a skipped leg is never read as a pass (exit
  `0` / `2` / `3`, `130` when interrupted). Two consecutive runs against the
  same fixture page produced identical `judgement_sha256` values and
  byte-identical PNGs (1640x1055, 33359 bytes, `61bb000a…`). The page,
  PowerShell and combined failure surfaces were each provoked for real
  (`no element matched the selector`, `targets=0, decoys=1`,
  `HTTP Error 404: File not found`, `pwsh` exit `1` and exit `7`) and every one
  returned FAIL with exit `2`. `--out` creates missing parents, reuses an
  existing non-empty directory without deleting anything, refuses to overwrite
  an existing receipt unless `--force` is passed, and fails cleanly (exit `2`,
  no receipt) on a path that cannot be a directory. Receipts go `.tmp` ->
  `os.replace` and captures go `.part` -> rename, so Ctrl+C / SIGBREAK leaves no
  conclusion file (exit `130`, verdict `INTERRUPTED`); a hard kill cannot run
  cleanup and can leave a verified PNG, but never a receipt.
- **CDP states why it cannot give the viewport's screen corner.**
  `openeyes.backends.cdp.viewport_origin()` now exists and always raises
  `MissingViewportOrigin`: Chromium exposes the *window* (`screenX`/`screenY`,
  `Browser.getWindowBounds`) and the viewport's *size* (`inner*`,
  `getLayoutMetrics`), never the offset between them. Measured on Edge 152 /
  Windows 11 at 130 %: the window sat at (130,104) while the viewport's own
  (0,0) was at (145,209) - 15 px and 105 px away, where
  `outerHeight - innerHeight` predicted 120 px. Fullscreen is not a
  certificate either (the measured fullscreen window did coincide, but
  Chromium answered `outerHeight=1076` against `innerHeight=1077`, and an
  infobar was measured holding the viewport 55 px down), so no return path is
  implemented. The message names both ways forward: pass `viewport_origin`,
  or dispatch in-page with `Input.dispatchMouseEvent`. `docs/architecture.md`
  records the protocol fields, the pixel measurements and the refusal.
- **Replay can be verified, not just planned.** `eyes record replay <trajectory.jsonl> --live` calls `Replayer(dry_run=False)`: it sends the recorded input and judges every step `verified` / `unverified` / `failed`, exiting 1 when any step failed (dry-run output and `--json` shape are unchanged without the flag). The MCP server exposes the same thing as `record_replay(trajectory_path, live=false)`, returning `report.to_dict()` plus `ok` and `failed_steps`, so a failed step keeps its reason instead of being folded into a count. `sent=true` still means delivered, never effective.
- **Recorded workflows export as loadable skills.** `eyes record export <trajectory.jsonl> --skill-dir <dir>` writes the `SKILL.md` rendered by `to_codex_skill()` plus a byte-for-byte copy of the recording, and the body names the replay entry point (`eyes record replay ...`, a dry run). Non-empty targets are refused unless `--force`; the skill name is normalised to `[a-z0-9-]` so a loader accepts it. `openeyes.record.export.export_skill_dir()` exposes the same behaviour to Python callers.
- **Session recovery inside one budget.** `openeyes.core.recover.recover_session()`
  chases a dropped session through the same four steps a person would:
  detect it, start the owning process, reconnect, then wait for the state to
  settle. Every stage draws from a single deadline (20 s by default), the
  report carries `recovery_seconds` so a caller can assert on the promise, and
  a dry run reports the plan without touching anything. `recover_session`,
  `RecoveryReport` and `RecoveryStage` are exported from the package root.
- **The agent's own cursor.** `openeyes.agent.CursorOverlay` draws a small
  coloured cursor over the desktop, so a cluster of agents is legible: the
  system pointer can only be one, but the agents can each have a cursor of
  their own. It is a picture and nothing more - it never drives the pointer
  and never takes the foreground (the window is click-through and
  non-activating). The colour follows the identity, so two agents are told
  apart at a glance; `examples/overlay-check.py` proves it against the real
  screen (245 pixels of the agent's colour while it is up, none after it is
  hidden, the colour inside the rectangle it was asked for, and the user's
  foreground window unchanged).
  The window is an ordinary topmost window whose *region* is cut to the
  shape of the cursor, not a layered one. On this desktop a layered window
  never reaches the screen: `ULW_ALPHA` in three call orders,
  `ULW_COLORKEY` and `SetLayeredWindowAttributes` with either alpha or
  colour key all landed with zero pixels, while an ordinary window landed
  with all 6000 of them, and GDI, DXGI and Pillow agreed on it. A shaped
  window works everywhere, and the mouse goes straight through it
  (`WM_NCHITTEST` answers `HTTRANSPARENT`).
- **The attention budget - how often an agent may interrupt the human.**
  `openeyes.agent.AttentionBudget` counts interruptions, not actions: an
  agent may work as long as it likes, but it may only ask to be looked at
  a bounded number of times a minute, and zero means it may never ask - it
  keeps working and queues instead. The refusals are counted too, because
  the interruptions that did not happen are what the budget was bought for.
  Whether there is anything worth looking at is the decision layer's say
  (`Action.needs_attention`, set only for `FLAG_FOR_REVIEW`); whether the
  human can spare the attention is the budget's. Both must say yes.
- **The conflict scheduler - who gets the target first.**
  `openeyes.agent.Scheduler` orders the agents that want the same window,
  the same automation or the same button, and keeps the receipts. The
  holder keeps the target unless the newcomer has a strictly higher
  priority - equal priority never preempts, so two agents of the same rank
  do not take turns stealing from each other - and every clash is
  recorded, a preemption included. It orders the intentions inside one
  process; `InteractionLease` still guards the physical input across
  processes.
- **The isolation verdict - when to leave the shared desktop.**
  `openeyes.agent.evaluate_isolation` turns "one shared desktop is not
  enough" into a decision a caller can act on and explain: three symptoms
  (real parallelism, a semantic path that has largely failed, a
  disturbance budget that keeps being refused) map to three levels
  (`none` / `session` / `vm`), and every reason names the condition, the
  threshold and the measurement that tripped it. It decides; it never
  moves an agent. `docs/isolation-policy.md` is the ladder and the
  reasoning behind it.
- **The agent's presence.** `openeyes.agent.AgentPresence` joins the three
  parts: the decision signal, the attention budget and the cursor. An
  agent's cursor appears only when there is something to show *and* the
  budget allows it, and every refusal is counted - that count is the
  honest measure of how much of the user's attention was protected.
- **The interaction lease.** `openeyes.agent.InteractionLease` is an exclusive
  claim on the physical input, and it holds across processes - a thread lock
  stops at the process boundary. On Windows it is an exclusive `CreateFileW`
  open of a lock file under the user's SID: Windows refuses the second open
  while the first is held, and closes the handle when the process dies, so a
  killed agent leaves no dead lock behind. Waiting is bounded and reports
  `LEASE_TIMEOUT`. Passing a lease to `click_element` makes the rungs that
  reach for the user's pointer take turns instead of fighting over the mouse.
- **The action ledger - what a run cost the user.** `openeyes.agent.ledger.ActionLedger`
  records every action an agent took: the delivery path (`semantic` / `message` /
  `pixel` / `foreground`), whether the user's pointer was driven, whether the focus
  was taken, and whether the expected state was observed afterwards. A delivered
  action is not a successful one, and a semantic action is not a physical one -
  the ledger keeps the two apart.
  The supervision loop counts the same way (`physical_inputs`, `focus_thefts`,
  `foreground_changes`, `methods`, `physical_input_rate`) and can write every
  acting round into a ledger. The ledger never raises: losing a receipt may not
  cost a renewal.
  Measured on this machine (Notepad's View menu, 3 rounds, the same outcome on
  both paths): Invoke-first moved the user's pointer 0 times, the pixel path 3
  times - same menu, same result, different cost to the human.
- **Remote browser over SSH.** `openeyes.core.tunnel.SshTunnel` owns an SSH
  local forward: it starts `ssh -N -L` with `ExitOnForwardFailure=yes`, waits
  until the local port really accepts traffic, and fails with the cause instead
  of leaving a dead port behind. Both ends bind `127.0.0.1` - a debug port is a
  privileged interface into a logged-in browser session.
  The route to the box is interchangeable: a Tailscale address, an office LAN
  address or an SSH jump host all serve the same hop.
- **`examples/remote_firefox_bidi.py`** drives a Firefox on another machine
  (an Ubuntu helper box) in one command: tunnel, list tabs, scan the DOM,
  click or type - dry-run until `--go`, like every other state-changing verb.
- **`examples/remote_firefox_launch.sh`** starts the remote Firefox with the
  Remote Agent enabled, a dedicated profile and a visible window (a headless
  instance is refused). It also knows that a snap Firefox may only use a
  profile under `$HOME`.
- **`docs/remote-firefox-bidi.md`** - the runbook: the three steps, the
  Host-header rule behind a forward, and the facts that cost time (Firefox
  129+ has no CDP endpoints, a login page can keep two steps in the DOM at
  once, an overlay can swallow every click, the resend cooldown is the proof a
  code went out, Marionette as the second control channel, read the field values
  back before submitting).
- **Quality gate.** `examples/quality-gate.ps1` runs lint, tests, the encoding
  sweep and the MCP stdio contract in one command, and `.github/workflows/ci.yml`
  runs the same four steps on every push to `main`. A push is ready when that
  script exits 0. `examples/bom-sweep.py` fails the build on a UTF-8 BOM, the
  defect an editor hides and a toolchain does not.
- `openeyes.core.dpi` — per-monitor-v2 DPI awareness, applied once and never
  downgraded from what the host process already set. Windows virtualises
  coordinates for DPI-unaware processes, so a reported bbox and the click that
  follows it could disagree; now every coordinate in the process is a real
  screen pixel.
- `move_to` / `cursor_pos` and a `press_ms` knob on `click_xy` — a single
  `SetCursorPos` followed by a click can be delivered at the *previous* cursor
  position, because the window has not processed `WM_MOUSEMOVE` yet; XAML/UWP
  controls can also ignore a zero-duration click.
- `click_element` and `automation_id` filtering — the stable control id beats
  a visible name that changes every second.
- `openeyes.core.verify` — `act_until(act, expect, retries=3)` and
  `wait_until(condition, timeout=5.0)`. A delivered click is not an effective
  click: AnyVPN's keepalive button carries a live countdown, so "the label
  changed" proves nothing and only the countdown jumping back up proves the
  session was renewed. `act_until` acts, polls the expectation, retries with
  the caller's next strategy when it did not take, and reports `{ok,
  attempts, result, elapsed, error}` — `ok` is True only when the expected
  state was observed.
- **App lifecycle primitives** (`openeyes.core.lifecycle`): `app_state`,
  `restore_window`, `launch_app` and `ensure_app`. A session timeout makes
  an app close its own window; "the window is gone" is not a diagnosis,
  because the process may still be alive (restore) or gone (relaunch).
  `app_state` tells `running` / `window-gone` / `not-running` apart with
  the evidence behind the verdict, and `ensure_app` follows the same rule
  as `act_until`: `ok` is true only when usability was **observed**, never
  merely because a launch command was issued. `restore_window` uses
  `SW_SHOWNOACTIVATE`, so a minimised window comes back with a populated
  accessibility tree without stealing the foreground.
- `eyes app state` / `eyes app ensure` CLI verbs, and the `app_ensure` MCP
  tool (tool surface 15 -> 16; `dry_run=true` by default). The AnyVPN
  keepalive example now uses these primitives instead of its own
  hard-coded window hunt, restore and relaunch.
- **Act, then prove it worked - over MCP.** The Python surface had
  `act_until`, but an MCP host could not use it, and `click` still
  addressed controls by their visible name and clicked them by pixels.
  Two tools close that gap: `click_by_id` addresses a control by its
  stable `automation_id` and prefers the UIA Invoke pattern (no pixel
  maths, no cursor movement, no focus theft), and `act_and_verify` acts
  and then reads the live accessibility tree to prove the expected state
  (`element_appears` / `element_vanishes` / `label_matches`). `ok` is true
  only when the state was **observed**; a delivered action that changed
  nothing is a miss, and the report carries the evidence.
- **`examples/measure-interference.py`** - measures what a long-running
  loop costs and how often it lies: false positives (successes that did
  not happen) and interference (cursor moves, focus theft). Interference
  is attributed to the *automation*, not to the desktop: the user's own
  cursor keeps moving and the focus may already sit on the target.
  Measured on this machine (2026-10-27, Notepad menu, 4 rounds each):
  Invoke 4/4 effective with 0% false positives and 0 cursor moves; the
  pixel path 0/4 effective with **100% false positives** - the click was
  delivered, the menu never opened, because the window was not in the
  foreground.
- **The accessibility tree is now walked deep enough to reach a web
  surface.** The old default of 12 levels is fine for Win32 / UWP chrome,
  but a WebView2 app (Yuanbao, a Tauri shell) buries its DOM far deeper:
  its send button only appears around level 20. With the old default every
  id-anchored lookup missed, and the miss looked like "this control does
  not exist". The default is now 30, `eyes detect --depth` and the MCP
  `detect_elements(depth=)` are explicit, and the core selector takes the
  backend's constant.
- **`openeyes.backends.webview2`** - reach the DOM inside a WebView2
  desktop app (Tauri / Wails / Electron). Such a shell looks like a few
  empty panes to UIA: the tree stops at `BrowserRootView` and the DOM is
  invisible, so the only structured view of the UI is the DevTools
  protocol. WebView2 reads `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` when it
  creates its browser process, so a shell started with that variable gets
  a DevTools port. `eyes webview describe` reports whether a port is
  open and names the exact way to open one; `eyes webview launch` starts
  a shell with the port enabled.
- **`eyes detect --automation-id`** - keep only the control with a given
  stable id, the anchor that does not move when the visible label ticks.
- **One output contract for the whole CLI.** `eyes` spoke several
  dialects: some commands printed JSON, some printed text, some printed a
  table. An agent could not rely on any of it. Now `--json` is a global
  flag (it works before *or* after the subcommand), every command
  answers with the same envelope, the human view is a rendering of the
  same data, and a failure is a non-zero exit code plus a message that
  names the cause. The human error line goes to **stderr** and the JSON
  to **stdout**, so a caller that pipes stdout into a JSON parser never
  receives an extra line.
- **`eyes detect --automation-id`** and a **command table** in the skill,
  so an agent can locate a control by its stable id and find the right
  verb without reading prose.
- **Native surfaces: prefer the application's own interface.**
  `openeyes.core.native` looks for the ways an application already offers
  to be driven - a command line it ships, a URL scheme it registers, a
  registered executable, or a Store AUMID - because those are cheaper and
  more deterministic than clicking pixels. Four shapes are probed, each
  with the lookup it needs: a CLI next to its GUI (`7z.exe` beside
  `7zFM.exe`, usually not on PATH), a URL scheme (`evernote:`,
  `obsidian://`, `vscode://`), an App Paths entry, and the shell's own
  view of the application. The report lists what it probed, so "nothing
  found" is never confused with "nothing looked for", and an opaque shell
  id is reported as such rather than dressed up as a runnable path.
  Exits: `eyes native find <app>` and the read-only MCP tool
  `native_surfaces` (tool surface 18 -> 19).
- **`openeyes.core.supervise`** - the one loop shape behind keepalive,
  login and scheduled work: read the state, act when it is wrong, prove
  the act took effect, and schedule the next round from the state. A
  fixed timer against a deadline clicks exactly at the expiry; a
  state-driven supervisor renews while there is still margin. A round
  counts as a success only when the expected state was observed, and
  interference is attributed to the automation rather than to the
  desktop. Templates in `examples/templates/` cover the three common
  shapes.
- **The AnyVPN keepalive now runs on the generic supervisor.** The
  hand-written loop was the last piece of the repository that did not use
  `openeyes.core.supervise`. The renewal loop is now the supervisor: read
  the countdown, act inside the renewal window, prove the countdown went
  back up, and schedule the next round from the state that remains. The
  scaffolding around it (relaunch, reconnect, hide, screenshots) is
  unchanged. Every run now ends with its trust numbers:
  `false_positive_rate` and `interference_rate`.
- **A packaged application's identity is now resolved.** A Store / MSIX
  app rarely runs under its display name - Any VPN is `VpnGui.exe` inside
  WindowsApps, and its window belongs to `ApplicationFrameHost.exe`.
  Two consequences, both found by running against the real app: a
  name-based process check reported the app as *not running* while its
  window was on screen, and a window filtered by that process name was
  never found. The process check now recognises the package a process
  comes from, and the window's identity (title, class) is the primary
  signal with the owning process only a secondary one.
- The decision layer can now run against a **local System One node** (a local
  XERJ node speaks the same wire): `TypesafeJevScorer` names each option by
  the key of `criteria`, as the protocol does, maps the answer back to a
  candidate index, and accepts the per-option support scores a history vote
  returns instead of a probability distribution.

### Fixed
- **A click nobody asked for is now refused.** MCP `click` with a `hwnd`
  and no selector used to click the first element it found; `browser_click`
  with a stale hint and `browser_type` with a mistyped selector did the same
  on the page. All three now fail closed with `no element matched the
  selector`, the way the CLI already did.
- **`type_text` types the character it was given.** It used `ord(ch)` as a
  virtual-key code, so `,` arrived as VK_SNAPSHOT, `@` as a key that does
  not exist, and `A` arrived as `a`. It now asks the active layout
  (`VkKeyScanW`) for the key and the Shift flag, and raises on a character
  the layout cannot produce instead of typing the wrong one.
- **`eyes resolve` uses the backend depth.** Its 12-level default hid
  WebView2/Tauri trees that sit around depth 20; it now takes
  `uia.DEFAULT_MAX_DEPTH` (30) unless the caller says otherwise.
- **`eyes capture` with a bad hwnd reports an error, not a traceback**, and
  `eyes click --dry-run` is accepted again (it is the default; the flag now
  exists so the README and scripts can say it out loud).
- CONTRIBUTING points at `yangpeng366/openeyes` and the real `tool_count: 19`.
### Changed
- `openeyes.backends.cdp.launch_edge` now captures Edge stderr to a temp file and surfaces both the early-exit return code and a bounded stderr tail in the `CDPError` message, so a failed CDP launch on a dedicated port (e.g. 9333) reports *why* Edge quit instead of only that it did. `_diagnose_launch` accepts optional `exit_code` and `stderr_tail` and the new `_read_stderr_tail` helper truncates very long output.
- `docs/architecture.md` documents the backend priority order, the degradation chain, and the coordinate semantics of the vision tier (image pixels are converted to window-relative coordinates through `origin=(dx, dy)`).
- `docs/capability-contract.md` records the MCP surface at 19 tools: the vision tier and the chain ship as CLI, Python, and MCP surfaces, and both MCP hosts can call the CLI.

### Added
- `openeyes.backends.vision` — a *parsing-style* vision backend. Screen-parsing detections (OmniParser v2 native shape, plus per-item dicts and `boxes`/`labels`/`scores` shapes) become the same `Element[]` shape the UIA and CDP backends emit, so the selector, hint and decision layers work unchanged. `OmniParserBackend` supports a model-free file mode (`detections_path=`) and an HTTP endpoint mode (`endpoint=`); both funnel through the same conversion, so results are identical. Vision elements carry `score < 1.0` so the decision layer can prefer structured backends, and only actionable labels are marked `interactive`.
- `openeyes.core.resolve` — the structured-first degradation chain `uia -> cdp -> vision`, now executable rather than a doc line. `resolve_elements()` returns a `ResolveResult` with the elements, the `used_backend`, and an `Attempt` per tier (ok / element count / failure reason), so a caller can explain why the chain fell through to a lower tier.
- `eyes vision --detections <json>` — CLI: convert screen-parsing detections into elements. No model and no network required.
- `eyes resolve --window <hwnd> [--port N] [--vision-detections <json>]` — CLI: walk the chain and report which tier answered plus the per-tier trail. Read-only; it never actuates.
- `openeyes.resolve_elements` / `ResolveResult` / `Attempt` are exported from the package root.
- `resolve_elements` (MCP) — walks the `uia -> cdp -> vision` chain and returns the first non-empty element set, the tier that answered, and the per-tier trail. Read-only; never actuates.
- `vision_detect` (MCP) — parses screen-parsing detections (file path or inline JSON) into `Element[]`. Read-only; no model runs on the host.
- The MCP tool set goes from 13 to 15. The change is additive: no tool was renamed or removed, no required argument changed, and no default execution mode changed. `docs/capability-contract.md` now pins 15 names, and `examples/mcp-stdio-probe.py` expects 15.
- `examples/dsh-gate-readiness.py` is a read-only HTTP 200 probe for the dsh web host at `http://127.0.0.1:3080/`. It never starts dsh, launches a browser, or issues a `browser_click` request, so it is safe for scheduled patrol rounds. It emits JSON with `ready`, `status_code`, `next_recheck`, and the next Section 4 action; exit code `0` = ready, `2` = not ready. Documented under `docs/dsh-web-acceptance.md` Section 2 and `examples/README.md`.

### Tests
- 33 new tests: `tests/test_vision_backend.py` (21), `tests/test_resolve.py` (9), `tests/test_cli_vision.py` (3). The full network-free suite is 234 passed / 2 skipped.
- 4 new `tests/test_cdp.py` cases cover early-exit surfacing, `_diagnose_launch` exit-code/stderr-tail inclusion, missing-file stderr tail, and long-output truncation.
- 3 new `tests/test_dsh_gate_readiness.py` cases lock the readiness probe's default gate URL / safe next action, the HTTP 200 path, and the non-200 path; the full network-free suite is 109 passed.

## [0.1.0] - 2026-08-11

GitHub: <https://github.com/yangpeng366/openeyes>

### Added
- `openeyes-core`: cross-platform capture / detect / click primitives
- `openeyes.backends.uia`: Windows UIA backend via pywinauto
- `openeyes.actuators.win32`: Windows mouse / keyboard input via pywin32
- `openeyes-cli`: `eyes` command with subcommands `windows`, `capture`, `detect`, `click`, `grid`, `hotkey`, `type`
- `openeyes-mcp`: MCP server exposing 7 tools (`list_windows`, `capture_window`, `detect_elements`, `click`, `grid`, `hotkey`, `type_text`)
- Element schema: typed dataclass with `bbox`, `center`, `control_type`, `name`, `automation_id`, `class_name`, `state`, `parent_chain`
- Showcase: `examples/feishu_first_test.py` (飞书 client first test)
- Showcase: `examples/anyvpn_keepalive.py` (carry-over from NVK MVP)
- Plugin manifest: `.codex-plugin/plugin.json`
- Codex skill: `skills/openeyes/SKILL.md`
- Smoke tests: `tests/test_smoke.py`
- MIT LICENSE

### Notes
- This is the MVP. Vision backend (OmniParser/Florence) is on the v0.2.0 roadmap.
- Default click behavior is **dry-run** — pass `--go` to actually click.
- Refactored from NVK MVP (`E:\AI-Portable\codex-home\plugins\nvk\`). NVK stays as legacy plugin.
- Live at https://github.com/yangpeng366/openeyes
- First showcase validated against Feishu client (hwnd 331812, 317 elements) and AnyVPN UWP (hwnd 862936).
