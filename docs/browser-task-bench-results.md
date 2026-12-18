# Browser task bench — measured results (2026-12-15, `--warmup 1`)

The contract is `docs/browser-task-bench-spec.md`; this file records what the
bench actually measured on this machine, so the numbers can be argued with
instead of retold.

## The command

```
python benchmarks/bench_browser_task.py --suite core,extra --repeat 5 \
    --warmup 1 --out .\bench-out-w5
```

`--repeat 5` runs every `(task, strategy)` pair five times and adds
`elapsed_p50_s`, `elapsed_p90_s` (nearest-rank, no interpolation) and
`success_rate` (PASS runs / judged runs; SKIP runs are not judged).
`--warmup 1` spends one extra run per pair **before** those five and throws it
away: it is recorded in `detail.warmup_runs` and counted in no metric, so the
cold first run (cold CLI, cold renderer, empty page cache) cannot sit in the
p90.

Outcome: `bench_verdict = PASS`, `repeat = 5`, `warmup = 1`,
`control_all_failed = true`, `pre_state_ok = true`, `errors = []`,
`expectation_violations = []` under the demand the suite states, and zero
Edge processes left behind on the bench profile after the run.

## Per strategy

| strategy | tasks | pass | fail | skip | calls | stdout bytes | elapsed | p50 | p90 | success |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| verbs | 8 | 7 | 0 | 1 | 36 | 55 752 | 17.38 s | 0.94 s | 10.11 s | 1.00 |
| code | 8 | 8 | 0 | 0 | 8 | 5 571 | 3.74 s | 0.46 s | 0.49 s | 1.00 |
| control | 8 | 0 | 8 | 0 | 8 | 2 217 | 3.58 s | 0.45 s | 0.47 s | 0.00 |

`calls` are agent-facing CLI invocations; stdout bytes are a **context-cost
proxy, not tokens**. `elapsed` is the sum of the per-task means.

## Per task (mean of 5 kept repetitions, p90 of those 5)

| task | strategy | calls | stdout bytes | mean s | p90 s | success | warmup run s | verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| checklist-20 | verbs | 21 | 34 719 | 10.26 | 10.57 | 1.00 | 10.75 | PASS |
| checklist-20 | code | 1 | 924 | 0.47 | 0.50 | 1.00 | 0.48 | PASS |
| form-submit | verbs | 5 | 4 304 | 2.30 | 2.41 | 1.00 | 2.27 | PASS |
| form-submit | code | 1 | 643 | 0.48 | 0.55 | 1.00 | 0.47 | PASS |
| read-rows | verbs | 0 | 0 | 0.00 | 0.00 | — | 0.00 | SKIP |
| read-rows | code | 1 | 1 099 | 0.46 | 0.48 | 1.00 | 0.45 | PASS |
| scrolled-click | verbs | 2 | 1 216 | 0.95 | 1.08 | 1.00 | 0.92 | PASS |
| scrolled-click | code | 1 | 584 | 0.46 | 0.49 | 1.00 | 0.47 | PASS |
| overlay-link | verbs | 2 | 1 321 | 0.95 | 1.02 | 1.00 | 0.92 | PASS |
| overlay-link | code | 1 | 580 | 0.47 | 0.49 | 1.00 | 0.46 | PASS |
| shadow-toggle | verbs | 2 | 1 273 | 1.00 | 1.24 | 1.00 | 1.15 | PASS |
| shadow-toggle | code | 1 | 580 | 0.46 | 0.47 | 1.00 | 0.45 | PASS |
| virtual-list | verbs | 2 | 11 690 | 0.94 | 0.97 | 1.00 | 0.92 | PASS |
| virtual-list | code | 1 | 580 | 0.47 | 0.51 | 1.00 | 0.45 | PASS |
| iframe-nested | verbs | 2 | 1 229 | 0.98 | 1.10 | 1.00 | 0.90 | PASS |
| iframe-nested | code | 1 | 581 | 0.46 | 0.49 | 1.00 | 0.45 | PASS |

Control rows: 8 tasks, 8 FAIL, 0 PASS, on all five repetitions (p90 0.47 s).

## What the numbers say

1. **The fixed menu pays per action, the code route pays per task.**
   `checklist-20` is 21 calls / 34 KB / 10.1 s against 1 call / 0.9 KB / 0.5 s:
   about 21× the calls, 37× the bytes the agent must read, 21× the wall clock.
   The gap is linear in the number of actions, so it grows with the list.
2. **`browser scan` is the expensive read.** `virtual-list` needs one scan and
   one click (2 calls) yet costs 11.7 KB — nearly all of it is the scan
   reporting 21 rows. A route that scans a big page pays for the whole page
   whether it needs it or not.
3. **The capability gap that is left is a real one.** `read-rows` is SKIP for
   verbs (the fixed menu has no read verb). It is a SKIP with a reason, never
   FAIL: a skipped route does not count as a pass. The gap that used to sit
   next to it — the frame boundary — is closed: `iframe-nested` is PASS.
4. **The bench can still fail a route.** `overlay-link` was that row for the
   verbs route - the scan reported the link's centre, the click landed on the
   transparent scrim, the page never activated - and `scrolled-click` became
   that row when the page scrolled itself: the scan reported the control in
   document coordinates, and the click landed 400 px below it. Both are PASS
   now: the click is hit-tested, and a covered element is clicked on itself.
   What keeps the pass column honest now is the demand the suite states (a
   capability that regresses turns the run red) and the control route, which
   fails every task by construction.
5. **The control never passes** (8/8 FAIL × 5 repetitions), and every page was
   proven "not yet done" before the route ran (`pre_state_ok = true`).

## What changed since the 2026-11-28 run

* **The verbs route now addresses a control inside an open shadow root.**
  `shadow-toggle` was SKIP ("scan reports 0 interactive elements") and is now
  PASS: the DOM probe walks open shadow roots, so the control has a name and
  a box, and the click lands on it. The row costs 2 calls / 1.2 KB against
  1 call / 0.6 KB for the code route — the fixed menu still pays per action,
  but it now pays for a control it can actually see.
* **The verbs route now addresses a control inside a same-origin frame.**
  `iframe-nested` was SKIP for the same reason as the shadow row and is now
  PASS: the probe walks into the child document and reports the control with
  its place on the *page* — its place in the child plus the frame's place in
  the parent — so the click lands in the child and the child's own state
  flips. The row costs 2 calls / 1.2 KB, the same shape as the shadow row. A
  cross-origin frame stays invisible: the page cannot read it either.
* **The verbs route now clicks a control that something was covering.**
  `overlay-link` was verbs FAIL: the scrim over the link took the click, so
  the page never activated the link. The click is hit-tested first, and a
  covered element is clicked on itself, in the page's own JavaScript. The
  receipt says which way it went (`method: "dom"`, plus `covered_by` and
  `note`), so a caller can tell that click from one through the pointer.
  The row costs 2 calls / 1.3 KB, the same shape as the shadow and frame
  rows, and the suite now demands it: `overlay-link` has to PASS for the
  verbs route too.
* **A click on a scrolled page now goes to the control.** The DOM probe
  reports an element where it is on the *page* - document coordinates, which
  include the scroll - while a click has to be sent to where it is on the
  *screen*. The two were confused, and the bench caught it: a page that
  scrolls itself by 400 px made the verbs route FAIL while the code route
  passed. The click now goes to the element's own screen point (through the
  frame chain, so a control inside a same-origin frame lands in that frame).
  The new page is `scrolled.html`, the task is `scrolled-click`, and the
  suite demands it - so a regression here is red, not silent.
* **The machine is faster, so the old seconds do not carry over.** The
  20-click route measured 14.98 s in the 2026-11-28 run, 10.11 s in the
  2026-12-07 run, 11.60 s on 2026-12-14 and 10.26 s in this one, with the
  same code and the same route. The *shape* of the comparison is unchanged
  (21× the calls, 37× the bytes); the absolute seconds are a property of the
  machine, not of the routes. Compare routes within one run, never across
  runs.

## What the warmup changed, and what it did not

* The cold first run is measurable: `checklist-20`/verbs took **10.75 s** as
  the warmup and **10.26 s** as the mean of the five kept runs — about 0.5 s
  (5 %) of the first run is cold start. The cheap rows show a much smaller
  gap (form-submit/verbs 2.27 s cold vs 2.30 s kept; code and control ≈0.02 s),
  which is what "little to warm up" looks like.
* The p90 is the tail of the route's own cost, not the cold start: in the
  2026-11-28 round the verbs p90 was 14.62 s with no warmup and 14.83 s with
  one — the cold start moved the mean, not the tail. With five samples the
  nearest-rank p90 is the maximum, and the 20-click route's per-click cost
  dominates it. So `--warmup` removes a known bias from the mean, and must not
  be sold as a p90 fix.
* The honest reading of the tail: `checklist-20`/verbs is ≈10.6 s p90,
  `code`/`control` are ≈0.5 s p90 across all eight tasks.

## What the gate added (2026-12-15)

The bench used to end green whatever the fixed menu could reach. A capability
that stopped working showed up as a SKIP row — honest, and silent. Two
capabilities landed that way (open shadow roots on 2026-12-07, same-origin
frames on 2026-12-14) and neither of them was protected by anything that
could go red.

Every task now carries `must_pass`: the strategies the suite says must PASS
it. A row that is not PASS where the suite says it must be turns the bench
red, naming the task, the strategy and the verdict it got. The demand is
one-sided — it only ever says "this has to hold" — so `read-rows` (the fixed
menu has no page-text read verb) keeps its honest SKIP verdict. The receipt
carries the demand (`must_pass`) and what did not hold
(`expectation_violations`); this run lists every task and no violation.
`overlay-link` joined the demanded set when the verbs route learned to click
a covered element: it is PASS for both routes now.

Measured, with the shadow-root walk taken out of the probe and nothing else
changed:

```
browser task bench - FAIL
  reason: a capability the suite says must hold did not hold:
          shadow-toggle/verbs had to pass and is SKIP - scan reports 0
          interactive element(s) and none matches 'shadow-toggle' - the
          fixed menu cannot address it
```

exit 2. The same run with the walk in place is green, so the gate tells the
two apart.

## The bench inside the local one command (2026-12-17)

`examples/quality-gate.ps1` ran lint, encoding, the MCP contract and the tests -
the four steps CI runs - but the bench sat outside it. The one check that can
go red (a capability the suite says must hold and does not) was the check
nobody ran by default, and a gate that reports green without having run the
bench is exactly the failure mode this gate exists to prevent.

`-Bench` adds it to the same command:

```powershell
pwsh -NoProfile -File examples\quality-gate.ps1 -Bench -BenchOut D:\openeyes-bench-20261217-a
```

One command, one verdict. Measured on this machine (repeat 1, no warmup, the
`core,extra` suites):

| step | result |
| --- | --- |
| lint (ruff) | ok |
| encoding sweep | ok - 404 files, no BOM |
| MCP stdio contract | ok - 24 tools |
| tests (pytest) | 1493 passed, 8 skipped |
| bench (browser task) | PASS |

Bench rows (repeat 1, so no p50/p90 and no success rate - the numbers of the
5-repetition run above stay the ones to argue with):

| strategy | tasks | pass | fail | skip | calls | stdout bytes | elapsed |
| --- | --- | --- | --- | --- | --- | --- | --- |
| verbs | 8 | 7 | 0 | 1 | 36 | 55 752 | 23.53 s |
| code | 8 | 8 | 0 | 0 | 8 | 5 571 | 4.67 s |
| control | 8 | 0 | 8 | 0 | 8 | 2 217 | 4.24 s |

`bench_verdict = PASS`, `expectation_violations = []`, `errors = []`,
`control_all_failed = true`, `pre_state_ok = true`. The one SKIP is the honest
one: the fixed menu has no verb that reads page text, so `read-rows` cannot be
expressed through it - the code route reads it in one call.

The gate prints the receipt after the run: every row with its verdict, every
expectation violation, and the path of the receipt file. A red bench names the
task, the strategy and the verdict it got, so the failure is readable without
opening the JSON.

Cleanup after the run: no `msedge.exe` carried the bench profile, port 9333 was
free again, and the user's own Edge (port 9222, the articleeditor profile) was
untouched. The bench's own Edge profile stays under
`%TEMP%\openeyes-bench\edge-profile-9333` (150 MB) - the bench reuses it between
runs, so the OS temp cleaner owns it.

## A cleanup defect found by re-running (2026-11-28, kept as history)

The first `--warmup 1` attempt crashed with `ConnectionResetError` while opening
a tab, and left the Edge it had launched listening on 9333. Cause:
`_EdgeProcess.wait()` returned 0 while the pid was still alive, so the shared
`_stop_process` believed the close had worked and never escalated from
`taskkill` (no `/F`, only a close message a debugging Edge may ignore) to
`taskkill /F`. That is the bench breaking its own "kill exactly what you
started" rule, and it is exactly the kind of leftover that makes the *next*
run fail.

Fixed in that round:

* `_EdgeProcess.wait()` now raises `subprocess.TimeoutExpired` when the pid
  outlives the deadline, so the force-kill path is actually taken.
* `_stop_edge()` reports a survivor into `receipt.errors` instead of raising
  inside `finally` (a receipt must still be written, and the bench verdict must
  turn FAIL).
* Pinned by `tests/test_bench_browser_task.py` (escalation, survivor, and
  `wait` raising).

Verified after this run: 0 `msedge.exe` processes carry
`openeyes-bench\edge-profile-9333`.

## Reproducing

* Fresh `--out` directory required: the receipt writer refuses to overwrite
  evidence (`refusing to overwrite existing evidence ... pass --force`).
* One visible Edge on port 9333, killed by the bench; one fixture tab at a time,
  every call carrying `--url-contains bench-<token>`.
* Receipts from this round live outside the repo (`bench-out-w5/`, gitignored);
  the numbers above are what `browser-task-bench-receipt.json` contains.
