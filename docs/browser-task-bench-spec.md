# Browser task bench — spec (2026-11-24)

**Status:** contract for the implementation. Every agent reads this file; it is
the only source of truth for the API shapes. Do not change it — ask the lead.

## 1. The question

For the same browser task, what does each route cost the agent?

| strategy | route |
| --- | --- |
| `verbs` | the fixed menu: `browser scan` → `browser click --name-contains` → `browser type` |
| `code` | the code-first escape hatch: one `browser exec --code` that loops |
| `control` | a do-nothing strategy. It must FAIL every task. |

The bench measures the **harness cost of the two routes**, not code quality and
not model quality: no model is in the loop. The code each strategy runs is
precomputed, so the comparison is "one call that loops" against "N calls that
cannot loop".

## 2. Non-goals

* Not an LLM benchmark, not a latency benchmark of Edge.
* Not a replacement for the four browser acceptance probes
  (`browser-{scan,click,type,shot}-acceptance.py`); those judge one verb, this
  judges a task across routes.
* Not a place for a second verdict vocabulary. `openeyes.core.verdict` owns
  PASS / FAIL / SKIP and the exit codes; `examples/_acceptance_verdict.py` owns
  the receipt helpers. Reuse both.

## 3. Metrics (and their honest limits)

Per `(task, strategy)`:

| metric | meaning |
| --- | --- |
| `calls` | agent-facing CLI invocations **by the strategy**. Setup and judgement calls are counted separately and never inflate this number. |
| `agent_output_bytes` | bytes of stdout the agent had to read. This is a **context-cost proxy, not tokens** - the receipt must not claim a token count. |
| `elapsed_s` | wall clock of the strategy only. |
| `verdict` | PASS / FAIL / SKIP, judged from the page state *after* the strategy ran. |

## 4. Honesty rules (non-negotiable)

1. **The verdict comes from an independent judgement call**, never from what the
   strategy says it did. The strategy has no way to report success.
2. **A `control` run that passes any task means the bench is broken.** The bench
   verdict is then FAIL (exit 2), loudly, with the offending task named.
3. Setup (open the page) and judgement (read the expectation) calls are counted
   separately: `setup_calls`, `judgement_calls`.
4. Every task's page must start in a "not yet done" state. A task whose page
   already satisfies the expectation before the strategy runs is a **bench bug** -
   the bench verdict must be FAIL, not PASS.
5. A strategy that cannot express a task is **SKIP** with a reason - never
   FAIL ("I cannot") and never PASS. `SKIP` beats `PASS` in the combine rule,
   so a skipped route cannot fake a win.

## 4a. Errata (measured 2026-11-24, lead)

* **`browser scan` has no `--json` of its own.** The flag is global and must come
  **before** the subcommand: `eyes --json browser scan --port 9334`.
  `eyes browser scan --json` exits 2 with "No such option: --json".
  (`browser click`, `browser exec`, `browser tabs` do accept `--json` at the end.)
* A checkbox's accessible name in the scan output is its **`id`** (`c1`), while
  the `<label>` carries the human text (`item-01`). The verbs route addresses
  the **label** by its text; clicking a label's centre toggles the associated
  input (measured: clicking `item-01` and `item-03` left the page with 2 of 3
  boxes checked). So fixture pages must give every checkbox a `<label for=...>`
  whose text is the unique name the route will use.

## 4b. Review-driven hardening (adopted 2026-11-24, lead)

An independent review asked "where can this bench go green without meaning
anything". Five gaps were real and are now part of the contract:

1. **pre-state guard.** Right after setup and **before any strategy runs**, the
   runner evaluates `expect_js` once. If the result already equals `expected`,
   the task's page starts done: that is a bench bug - `bench_verdict` becomes
   FAIL (exit 2), the offending task is named, and the run stops. This is what
   stops a `control` from "naturally" passing.
2. **control-pass hard guard.** Any task whose `control` verdict is not FAIL
   forces `bench_verdict` FAIL (exit 2), naming the task.
3. **SKIP is not a pass.** The summary carries `skip_count` and the reason per
   strategy, and says in words that a skipped route does not count towards
   pass/fail. A bench where every route is SKIP is SKIP, not PASS.
4. **fixture server binding.** Bind `127.0.0.1` explicitly, fail loudly (exit
   4) when the port is taken - never fall back silently to another port, or the
   token in the URL will not match the tab.
5. **cleanup on interrupt.** Register the interrupt handler and clean up in a
   `finally`: kill the Edge this run started, stop the fixture server, remove
   the temporary profile. An interrupted run exits **130** and the receipt says
   `interrupted: true` - never 0, never 1.

Also adopted:

* The receipt names the per-run token (`bench_token`) so a run can be traced,
  and the runner verifies the loaded page really carries that token before it
  judges anything.
* `metric_notes` states "`agent_output_bytes` is bytes, NOT a token count", and
  the JSON carries `"x-not-tokens": true` next to it.
* `expect_js` must read **ground truth produced by the element itself** (its
  own activation handler ran), never a value the strategy itself could have
  written. A strategy must not be able to fake the thing it is measured on.

## 4c. Adopted 2026-11-28: SKIP enforcement in the runner, and `--repeat`

Two additions, both measured on a real Edge.

1. **Rule 4.5 is now enforcement, not prose.** The first extra-suite run
   reported `shadow-toggle` and `iframe-nested` as verbs FAIL: `browser scan`
   returned 0 interactive elements and the following `browser click
   --name-contains` exited 4 ("could not resolve a browser target"). The route
   never addressed the element, so there was nothing to fail - that was the
   bench violating its own rule. The verbs route now stops when the scan shows
   no element matching a target, spends no blind click, and the row is SKIP
   with the scan evidence in `reason` (the calls it did spend stay in `calls`).
   Pinned by `tests/test_bench_browser_task.py`.
2. **`--repeat N` (default 1) for success rate and P90.** Capability
   differences are binary; cost is a distribution. With `N > 1` each
   `(task, strategy)` runs N times and the receipt row carries `repeat`,
   `elapsed_p50_s`, `elapsed_p90_s` (nearest-rank, no interpolation),
   `success_rate` (PASS runs / judged runs, SKIP not judged) and a compact
   `detail.runs`. Aggregate verdict across repetitions: any FAIL -> FAIL, every
   SKIP -> SKIP, and a mix -> SKIP (repetitions that disagree are not a pass).
   `detail.runs` replaces `detail.calls_detail`, which is identical in argv
   apart from the per-run token. `--repeat 1` keeps the receipt exactly as in
   section 5.3. Measured numbers: `docs/browser-task-bench-results.md`.

## 4d. Adopted 2026-11-28: `--warmup N`, and a stop that actually stops

1. **`--warmup N` (default 0).** Before the measured repetitions, each
   `(task, strategy)` pair spends N runs that are thrown away. They are
   recorded in `detail.warmup_runs` (`verdict`, `elapsed_s`, `calls`,
   `agent_output_bytes`) and counted in **no** metric: not `calls`, not
   `agent_output_bytes`, not `elapsed_s`, not `p50`/`p90`/`success_rate`, not
   the row verdict, not `errors`. The receipt carries `warmup: N` and, when
   `N > 0`, a `metric_notes.warmup` line. The flag exists because the first run
   of a pair pays for a cold CLI, a cold renderer and an empty page cache; that
   bias belongs in `warmup_runs`, not in the mean. It is not a p90 fix: the
   nearest-rank p90 of five samples is the maximum, and the route's own
   per-action cost dominates that tail. Measured: `checklist-20` verbs cold
   16.09 s vs 14.98 s kept (≈7 %), code/control ≈0.01 s.
2. **The stop escalates, or the receipt says it failed.** `_EdgeProcess.wait()`
   raises `subprocess.TimeoutExpired` when the pid outlives the deadline, so
   `_stop_process` reaches `taskkill /F`; `taskkill` without `/F` only posts a
   close message, which a debugging Edge can ignore. A survivor is appended to
   `receipt.errors` (bench verdict FAIL) instead of raising inside `finally`,
   because a run that cannot write its receipt is worse than one that reports
   its own leftover.

## 4e. Adopted 2026-12-15: a capability that regresses to SKIP is a FAIL

Rule 4.5 says a route that cannot express a task is SKIP, never FAIL - and
that is right: the route is honest about what it cannot do, and a verdict it
did not earn is not a verdict. But a SKIP is also *silent*. When the fixed
menu could address a control inside an open shadow root and then stopped
being able to, the bench said PASS: the route answered "I cannot address
that", the row said SKIP with its reason, and nothing went red. Two
capabilities landed that way - open shadow roots (2026-12-07) and same-origin
frames (2026-12-14) - and neither of them was protected by the gate.

1. **The suite says what has to hold.** Every task carries `must_pass`: the
   strategies that must PASS it. A row whose verdict is not PASS where the
   suite says it must be is an *expectation violation*, and the bench verdict
   is FAIL with the task, the strategy and the verdict it got. A SKIP where
   the suite demands a PASS is the regression this exists for.
2. **What the suite may demand.** Only what it knows is achievable. The
   fixed menu has no page-text read verb, so `read-rows` does not demand the
   verbs route; the scrim over the link beats a coordinate click, so
   `overlay-link` does not demand it either. Both rows keep their honest
   SKIP / FAIL verdicts - the demand is one-sided and only ever says "this
   has to hold", never "that may not pass".
3. **The receipt carries the demand.** `must_pass` maps every task to the
   strategies it demands and `expectation_violations` lists what did not
   hold, so a green receipt says what it was holding up.

Measured: with the shadow-root walk taken out of the probe, the same task
turns the bench red - "a capability the suite says must hold did not hold:
shadow-toggle/verbs had to pass and is SKIP" (bench verdict FAIL, exit 2).
With the walk in place the whole suite is green.

## 5. API contract

### 5.1 `benchmarks/_browser_task_suite.py` (core suite)

```python
@dataclass(frozen=True)
class Task:
    id: str
    page: str                 # file name under examples/bench_pages/
    expect_js: str            # JS expression, evaluated in the page AFTER the run
    expected: Any             # JSON-comparable expected value
    targets: tuple[str, ...] = ()   # element names the verbs route clicks
    input_text: str = ""              # text the verbs route types
    requires: tuple[str, ...] = ()   # capability tags, e.g. ("read_text",)
    must_pass: tuple[str, ...] = ()  # strategies the suite says must PASS
    note: str = ""

def load_tasks() -> list[Task]:
    """Every task, in a stable order. Ids are unique and stable."""
```

`benchmarks/_browser_task_suite_extra.py` exposes the **same** `Task` and
`load_tasks()` (extra widget classes: shadow DOM, virtual list, iframe).

### 5.2 `benchmarks/bench_browser_task.py` (the runner)

```
python benchmarks/bench_browser_task.py [--port 9333] [--suite core,extra]
                                         [--tasks id,id] [--strategies verbs,code,control]
                                         [--out DIR] [--repeat N] [--warmup N]
                                         [--json] [--no-launch]
```

* `--port`: CDP port (default 9333). `--no-launch`: use a browser that is
  already listening; do not kill it.
* `--suite`: comma list of `core` / `extra`.
* `--out`: directory for the JSON receipt. Use `_resolve_out_dir` +
  `_write_receipt_atomic` from `examples/_acceptance_verdict.py`; a stale
  receipt in that directory must never be read as this run's.
* `--json`: print the receipt object on stdout.

Runner rules:

* Visible browser only (no headless). Launch with
  `openeyes.backends.cdp.launch_edge(port=..., seed=False, headless=False)`;
  kill exactly what you started, and only that.
* Serve the fixtures over HTTP with `_start_fixture_server` - Edge discards
  `file://` tabs opened through CDP, so `file://` is not an option.
* **Exactly one fixture tab is open at a time.** Every CLI call carries
  `--url-contains <token>` where the token is unique per run, and the page URL
  carries the same token (`?bench=<token>`), so a call can never hit the wrong
  tab.
* Setup per run: open the tab, load the page. Judgement per run: one
  `browser exec --code <expect_js> --go --json` and compare `result` to
  `expected`.
* The verbs route reads `browser scan --json`, picks elements by accessible
  name, then clicks one by one. The code route is one `browser exec --code ... --go`.
* The control route is `browser exec --code "void 0" --go --json`.

### 5.4 The bench inside the local quality gate

```powershell
pwsh -NoProfile -File examples\quality-gate.ps1 -Bench
```

`examples/quality-gate.ps1 -Bench` runs the bench as one more step of the
local gate, after lint, encoding, the MCP contract and the tests. The bench's
exit code decides the gate: PASS is green, FAIL and SKIP are both red, because a
bench that could not run has proved nothing. The gate prints the receipt - every
row, every violation - and the receipt path.

Switch: `-Bench` (off by default - the bench drives a real window, so it needs a
desktop), `-BenchOut DIR` (where the receipt goes; a fresh directory each run -
the bench refuses to overwrite existing evidence), `-BenchSuites core,extra`,
`-BenchPort 9333`.

### 5.3 Receipt shape

```json
{
  "bench": "browser_task",
  "generated_at": "2026-11-24T00:00:00+08:00",
  "port": 9333,
  "suites": ["core"],
  "metric_notes": {
    "calls": "agent-facing CLI invocations by the strategy; setup and judgement excluded",
    "agent_output_bytes": "bytes of stdout the agent had to read - a context-cost proxy, NOT tokens",
    "elapsed_s": "wall clock of the strategy only",
    "verdict": "PASS/FAIL/SKIP judged from the page state by an independent call"
  },
  "tasks": [
    {"task": "checklist-20", "strategy": "verbs", "calls": 41,
     "agent_output_bytes": 12345, "elapsed_s": 12.3,
     "setup_calls": 1, "judgement_calls": 1,
     "verdict": "PASS", "reason": "", "detail": {}}
  ],
  "summary": {
    "by_strategy": {"verbs": {"tasks": 4, "pass": 3, "fail": 0, "skip": 1,
                               "calls": 90, "agent_output_bytes": 34567, "elapsed_s": 40.1}},
    "control_all_failed": true,
    "pre_state_ok": true
  },
  "bench_verdict": "PASS"
}
```

`bench_verdict` is FAIL when any control passed, when any task's page already
satisfied its expectation before the run, or when a run raised an unexpected
error; SKIP when nothing could be judged; PASS otherwise. The process exit code
comes from `openeyes.core.verdict.EXIT_CODES`.

## 6. Fixture pages

* Self-contained HTML, no external asset, no network, no `alert`/`prompt`.
* Deterministic: no randomness, no timers.
* State starts "not yet done" (a counter at 0, a result slot empty).
* Every clickable control has a **distinct accessible name** (`item-01` ...),
  because the verbs route addresses controls by name.
* Put the page under `examples/bench_pages/`, serve it over HTTP.

Core suite (lead-assigned, 5 tasks):

| task | page | what it proves |
| --- | --- | --- |
| `checklist-20` | `checklist.html` | 20 checkboxes; the verbs route needs 1 scan + 20 clicks, the code route 1 call |
| `form-submit` | `form.html` | 3 inputs + submit; both routes can do it, the costs differ |
| `read-rows` | `table.html` | 50 rows of text; the fixed menu has **no page-text read verb**, so the verbs route is SKIP with a reason |
| `scrolled-click` | `scrolled.html` | the page scrolls itself by 400 px: both backends report the control's viewport centre (its on-screen point, 400 px higher than its document position), and the click goes to the element's live screen point. A click sent to the page position lands on the spacer. Both routes must PASS. |
| `overlay-link` | `overlay.html` | a transparent overlay covers the link: a coordinate click would land on the scrim, so the click path hit-tests the point and clicks the element itself when it is covered. Both routes must PASS. |

Extra suite (lead-assigned, 3 tasks): shadow DOM, virtual list (only visible rows
in the DOM), iframe (nested browsing context).

## 7. Definition of done

* `python -m ruff check benchmarks examples tests` clean.
* `python examples/bom-sweep.py` reports 0 hits.
* `python benchmarks/bench_browser_task.py --json` runs against a real visible
  Edge and prints a receipt whose `bench_verdict` is PASS, with the control
  column failing on every task.
* The receipt says plainly that `agent_output_bytes` is not tokens.
