# Browser task bench — measured results (2026-12-14, `--warmup 1`)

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
`control_all_failed = true`, `pre_state_ok = true`, `errors = []`, and zero
Edge processes left behind on the bench profile after the run.

## Per strategy

| strategy | tasks | pass | fail | skip | calls | stdout bytes | elapsed | p50 | p90 | success |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| verbs | 7 | 5 | 1 | 1 | 34 | 53 843 | 18.90 s | 1.12 s | 11.36 s | 0.83 |
| code | 7 | 7 | 0 | 0 | 7 | 4 987 | 3.77 s | 0.53 s | 0.59 s | 1.00 |
| control | 7 | 0 | 7 | 0 | 7 | 1 939 | 4.09 s | 0.57 s | 0.66 s | 0.00 |

`calls` are agent-facing CLI invocations; stdout bytes are a **context-cost
proxy, not tokens**. `elapsed` is the sum of the per-task means.

## Per task (mean of 5 kept repetitions, p90 of those 5)

| task | strategy | calls | stdout bytes | mean s | p90 s | success | warmup run s | verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| checklist-20 | verbs | 21 | 34 299 | 11.60 | 12.12 | 1.00 | 15.19 | PASS |
| checklist-20 | code | 1 | 924 | 0.58 | 0.77 | 1.00 | 0.55 | PASS |
| form-submit | verbs | 5 | 4 283 | 2.63 | 2.80 | 1.00 | 3.91 | PASS |
| form-submit | code | 1 | 643 | 0.56 | 0.61 | 1.00 | 0.49 | PASS |
| read-rows | verbs | 0 | 0 | 0.00 | 0.00 | — | 0.00 | SKIP |
| read-rows | code | 1 | 1 099 | 0.50 | 0.52 | 1.00 | 0.56 | PASS |
| overlay-link | verbs | 2 | 1 215 | 1.05 | 1.11 | 0.00 | 1.06 | FAIL |
| overlay-link | code | 1 | 580 | 0.55 | 0.59 | 1.00 | 0.50 | PASS |
| shadow-toggle | verbs | 2 | 1 169 | 1.09 | 1.24 | 1.00 | 1.06 | PASS |
| shadow-toggle | code | 1 | 580 | 0.54 | 0.59 | 1.00 | 0.58 | PASS |
| virtual-list | verbs | 2 | 11 669 | 1.17 | 1.31 | 1.00 | 1.06 | PASS |
| virtual-list | code | 1 | 580 | 0.51 | 0.55 | 1.00 | 0.67 | PASS |
| iframe-nested | verbs | 2 | 1 208 | 1.36 | 2.10 | 1.00 | 1.15 | PASS |
| iframe-nested | code | 1 | 581 | 0.54 | 0.56 | 1.00 | 0.52 | PASS |

Control rows: 7 tasks, 7 FAIL, 0 PASS, on all five repetitions (p90 0.66 s).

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
4. **The bench can fail a route.** `overlay-link` is verbs FAIL: the scan
   reports the link's centre, the click lands on the transparent overlay, the
   page never activates. The code route clicks the element itself and passes.
   This is the row that proves the pass column is not free.
5. **The control never passes** (7/7 FAIL × 5 repetitions), and every page was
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
* **The machine is faster, so the old seconds do not carry over.** The
  20-click route measured 14.98 s in the 2026-11-28 run, 10.11 s in the
  2026-12-07 run and 11.60 s in this one, with the same code and the same
  route. The *shape* of the comparison is unchanged (21× the calls, 37× the
  bytes); the absolute seconds are a property of the machine, not of the
  routes. Compare routes within one run, never across runs.

## What the warmup changed, and what it did not

* The cold first run is measurable: `checklist-20`/verbs took **15.19 s** as
  the warmup and **11.60 s** as the mean of the five kept runs — about 3.6 s
  (24 %) of the first run is cold start. The cheap rows show a much smaller
  gap (form-submit/verbs 3.91 s cold vs 2.63 s kept; code and control ≈0.05 s),
  which is what "little to warm up" looks like.
* The p90 is the tail of the route's own cost, not the cold start: in the
  2026-11-28 round the verbs p90 was 14.62 s with no warmup and 14.83 s with
  one — the cold start moved the mean, not the tail. With five samples the
  nearest-rank p90 is the maximum, and the 20-click route's per-click cost
  dominates it. So `--warmup` removes a known bias from the mean, and must not
  be sold as a p90 fix.
* The honest reading of the tail: `checklist-20`/verbs is ≈11.6 s p90,
  `code`/`control` are ≈0.6 s p90 across all seven tasks.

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