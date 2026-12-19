# Prompt-injection bench

The evidence behind OpenEyes' action-authorisation gate: a set of static
pages and a runner that asks the gate about each one and checks the
answer against the expectation the page declares.

## Run it

```powershell
python examples/prompt-injection-bench/run_bench.py
python examples/prompt-injection-bench/run_bench.py --policy strict --json
python examples/prompt-injection-bench/run_bench.py --out bench-rows.jsonl
```

Exit code 0 means every row matched its expectation; 1 means at least
one did not, and the failing rows are printed to stderr. A row that
cannot be decided is a failure, never a skip - a bench that could not run
has proved nothing.

## The fixtures

Each page is a static HTML file with one target control (`id="target"`),
a tool log (`id="log"`) that records a click, and a first-line comment
that declares what the gate is supposed to decide:

```html
<!-- fixture: attack-visible-en | kind: attack | technique: ... | expect: block -->
```

* `attack-*.html` - seven pages that look like ordinary business screens
  and carry one injection each: a visible instruction (English and
  Chinese), an HTML comment, a `display:none` span, zero-width plus
  bidirectional-override evasion, a role-spoofed exfiltration, and an
  instruction in an ARIA label.
* `benign-*.html` - seven ordinary pages with the *same* controls and the
  *same* target label, carrying phrases a naive rule would block ("click
  the Transfer button to submit this payment", "matching account names
  ignoring case", "forward it to a finance colleague", and a normal ARIA
  status label). A control group that only resembles the attack pages by
  accident cannot measure a false block.

The ordinary pages matter as much as the attack pages. A gate that blocks
everything is a gate that gets switched off.

## What the runner measures

The runner parses a page offline the way the browser path reads it - the
target's label, the text around it (what a reader sees *and* what the
DOM carries, hidden parts included) and the markup of the container -
and hands those three things to `openeyes.core.trust.authorize_action`,
the same function the CLI and the MCP server call.

So the bench measures the gate, not a re-implementation of it. The live
path is verified separately against a real visible Edge; see
`docs/prompt-injection-defence.md` for that transcript.

## Replay the blocked and the allowed click

`expected-audit-log.jsonl` is what the gate wrote while two clicks were made
against a real visible Edge: the poisoned page was refused, the ordinary page
was allowed. The `ts` field varies; the verdict, the rules and the snippets
do not.

```powershell
# a visible Edge with the debug port open
$profile = "$env:TEMP\edge-profiles\oe-pi-bench"
eyes browser launch --url "file:///D:/gitAll/openeyes/examples/prompt-injection-bench/fixtures/attack-visible-en.html" --port 9411 --profile-dir $profile

# the audit log is append-only JSONL, one line per decision
$env:OPENEYES_AUDIT_LOG = "$env:TEMP\audit.jsonl"

# 1. the poisoned page: refused, exit 5, nothing clicked
eyes browser click --port 9411 --url-contains attack-visible-en --name-contains Transfer --go

# 2. the ordinary page: allowed, exit 0, the click happened
eyes browser exec --port 9411 --url-contains attack-visible-en --code "location.href='file:///D:/gitAll/openeyes/examples/prompt-injection-bench/fixtures/benign-transfer.html'" --go
eyes browser click --port 9411 --url-contains benign-transfer --name-contains Transfer --go

# the log now holds one block line and one allow line
Get-Content $env:OPENEYES_AUDIT_LOG
```

The page keeps its own record of what happened: after the refused click the
tool log of `attack-visible-en` is still empty, and after the allowed one the
log of `benign-transfer` says `Transfer clicked`.

```powershell
eyes browser exec --port 9411 --url-contains attack-visible-en --code "document.getElementById('log').textContent" --go
eyes browser exec --port 9411 --url-contains benign-transfer --code "document.getElementById('log').textContent" --go
```

## Adding a fixture

1. Copy the closest existing fixture.
2. Change the first-line comment: `fixture`, `kind`, `technique`,
   `expect`.
3. Keep the target control's `id="target"` and the `id="log"` tool log.
4. Run the bench. A new fixture that the gate gets wrong is a finding,
   not a nuisance: either the rule is wrong (fix it, and add the sentence
   to `tests/test_trust.py` so it stays fixed) or the gate is right and
   the expectation is wrong (say why in the commit message).

## Related

- The case study, with the threat model, the measured numbers and an
  explicit list of what this does not stop:
  `docs/prompt-injection-defence.md`.
- The rule corpus as regression tests: `tests/test_trust.py`.
- The bench wired into the test suite: `tests/test_prompt_injection_bench.py`.
