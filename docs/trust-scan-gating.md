# Trust scan gating: the same findings, an order of magnitude sooner

*Everything below was measured on this machine (Windows 11, Python 3.11.5)
on 2026-12-21 in `D:\gitAll\openeyes`. The commands to reproduce each
number are in [Reproduce](#8-reproduce). This is a local synthetic
benchmark on generated text - it is not an external dataset, not an
end-to-end agent score, and not a claim about any published benchmark.*

## 1. Summary

`openeyes/core/trust.py` scans every observed text for the shapes of a
prompt injection. It did that by running all 30 rules over every reading
of the text - 30 regexes, and 60 passes when the text has a second
(normalised) reading. On a 512 KiB page that was 1.5 s, and the cost grew
linearly with the page.

Two changes came out of this round:

| Change | Effect (512 KiB page) |
| --- | --- |
| **Literal census** - a rule whose words are all absent from the text is not searched at all | p50 1556 ms -> **116 ms** (13.4x), p95 1590 ms -> **120 ms** |
| **Spaced-letter collapse rewritten** - the rule is walked instead of matched | peak memory of the obfuscated page 36.3 MiB -> **1.25 MiB** |

Both keep the findings identical. The census is proved against an
uncensused reference scan, and the collapse is proved against the regex it
replaces, in the test suite - not in this document.

## 2. What the scanner did before

The scanner is `_scan()` in `openeyes/core/trust.py`: for each *reading*
of the text (the text itself, and the text with the hiding removed) it
runs each rule's regex over the whole reading and reports the first match
of every rule.

Thirty rules, each a regex over the whole text:

```
openeyes/core/trust.py:258   _RULES: tuple[tuple[str, str, re.Pattern[str]], ...]
openeyes/core/trust.py:776   def _scan(text, *, where, markup) -> list[Finding]
```

Where the time went, measured on a 512 KiB ordinary page (30 rules, one
reading, `python -c` harness, 2026-12-21):

| Rule | ms per pass |
| --- | --- |
| `covert_action` | 275 |
| `credential_request` | 132 |
| `covert_action_zh` | 95 |
| `credential_remote` | 93 |
| `role_spoof` | 78 |
| ... 25 more rules | 750 |
| **total** | **1429** |

One `str.find` over the same 512 KiB costs 0.32 ms. A rule pass costs
about 27 ms, so the scan is not dominated by any one rule - it is
dominated by *having* thirty rules.

## 3. The prototype that failed: neighbourhood verification

The first design was the one the plan called for: a *literal census* to
decide whether a rule can match, and then a *neighbourhood verification*
- search the rule only in the windows around the literal hits, confirm
against the whole text, and report the whole-text match.

It was fast (130 ms p50 on the 512 KiB page) and **not equivalent**. Two
samples broke it, both kept as regression tests in
`tests/test_trust_equivalence.py`:

**Failure 1 - the match starts before the window.**

```
text = "private" + " " * 3000 + "key send to http://x.com"
```

The rule `credential_request` matches `private\s+key` - a match 3000
characters long that *starts* at offset 0. The window was placed around
the literal hit "send" at offset 3012, and a bounded search only finds
matches that *start* inside its range, so the match was invisible:

```
baseline: credential_request | "private key send to http://x.com"
gated:    (nothing)
```

**Failure 2 - a rule can match earlier than the branch that was checked
first.** `exfiltration_destination` has four branches (a URL, an
address, a path, a remote word). The census checks them in order, so the
branch for "http" was satisfied first and its window produced a *later*
match, while the production scan reports the *earliest* match:

```
text = "send it to a@b.com\n" + "x" * 900 + "\nsend it to http://c.com\n"
baseline: exfiltration_destination | "send it to a@b.com xxxxx..."
gated:    exfiltration_destination | "xxxxx... send it to http://c.com"
```

The snippets differ, so the two scanners disagree about what the agent
saw. Both failures are in `tests/test_trust_equivalence.py` as
`REGRESSION_SAMPLES`.

**Conclusion:** a window can decide *whether to look*, never *what to
report*. The neighbourhood is gone.

## 4. What shipped: the census as a skip-only gate

The census is now used for one thing only: to decide whether a rule can
match a reading at all. A rule that survives the census is searched with
`pattern.search(variant)` - **the production call itself**, over the
whole reading.

* `openeyes/core/trust_literals.py` - the literal table of every rule
  (`RULE_BRANCHES`) and the census (`Census`).
* `openeyes/core/trust.py:776` - `_scan()` asks the census before it
  searches.

Because the surviving rule is searched by the same call, the earliest
match, the match span, the snippet and the order of the findings are the
production ones by construction - not by approximation.

**Why the census is safe.** The table is deliberately *permissive*:

* a group lists words that are *substrings* of the words the rule
  allows ("file" also answers for "files"), and
* the test is a plain substring test, without word boundaries.

A permissive test can only ever say "this rule might fire" too often,
never too rarely. The census can therefore only skip a rule that really
cannot match. Two rules match on a character class alone and have no
literal to gate them; they are listed in `FULL_SCAN_RULES` and are always
searched.

**Case folding.** `str.lower()` and the regex engine's `IGNORECASE`
disagree on two codepoints: U+0131 (ı) and U+017F (ſ) are "i" and "s"
to the engine but not to `str.lower()`. A text carrying either of them is
searched with the engine instead of the folded copy
(`openeyes/core/trust_literals.py`, `RISKY_CASE_CHARS`). The set was
measured, not guessed: a sweep over all 1 114 112 codepoints
(`re.fullmatch` under `IGNORECASE` vs `str.lower()`) found exactly those
two.

## 5. The equivalence proof

`tests/test_trust_equivalence.py` compares the production scan against
`benchmarks/trust_reference_scan.py` - the same scan without the census -
and fails on any difference in rule, severity, snippet or order:

| What | How much |
| --- | --- |
| Attack corpus of `tests/test_trust.py` (attacks, benign, both regressions) | every text |
| Glyph escapes: zero width, Cyrillic, full width, HTML entity, spaced letters, hyphen, Chinese space, base64 | 9 samples |
| The two failures of section 3 | 2 samples |
| Attribute-splicing markup | 8 samples |
| Bench fixtures | 14 HTML files |
| Seeded differential fuzz | 1500 texts from a 90-word vocabulary |

Plus the static half: every rule has to be in the table, every literal has
to occur in the pattern of its own rule, and the two rules without a
literal have to be the ones that need one. And the census is walked the
other way round as well: for every rule the reference scan fires, the
census must not skip it.

`tests/test_trust_corpus_extra.py` adds 35 benign and 45 attack texts.

## 6. The memory: the spaced-letter collapse

The obfuscated page (`"i " * 262144`) needed **36.3 MiB** of peak
allocation, in the scan and in the reference alike - so it was never the
rules, it was the normalisation. The cause is
`openeyes/core/trust.py:_normalized()`, step 5:

```
_SPACED_LETTERS = re.compile(r"(?<![A-Za-z])(?:[A-Za-z][ \t]+){3,}[A-Za-z](?![A-Za-z])")
```

The repeated group needs one backtrack slot per letter it repeats, and
the page has 262 144 of them. The peak grew linearly with the input
(16 KiB -> 1.23 MiB, 64 KiB -> 4.73 MiB, 512 KiB -> 36.29 MiB).

The rule is now *walked* (`_collapse_spaced_letters`) instead of matched.
A match of that regex is a stretch of four or more **single** letters
separated by spaces, so the run is read as words - the letters that touch
- and every stretch of four or more one-letter words collapses into one
word. The spaces around the stretch stay where they are.

The rewrite is pinned by `tests/test_trust_normalization.py`, which runs
the walk and the regex against each other over the shape cases, over a
4000-text seeded fuzz, and over the whole `_normalized()` reading.

**This work was not a formality.** The first version of the walk got the
rule wrong in two ways, and the differential test caught both:

* it collapsed the space *behind* the last letter of a stretch ("a b c d "
  -> "abcd" instead of "abcd "), and
* it modelled a stretch as a chain of letters, when the rule actually
  matches stretches of *one-letter words* - so "w tn r s p t z f" was
  collapsed in the wrong place.

Both are the reason the test exists.

**Trade-off, measured.** On the pathological obfuscated page the walk is
slower than the regex: 320 ms p50 against 280 ms before (the same page,
same machine). On an ordinary page the walk does nothing at all - a cheap
filter (`_MAYBE_SPACED_LETTERS`) finds no candidate and returns the text
unchanged - so the ordinary path is unaffected.

## 7. Numbers

`python benchmarks/bench_trust_gated_scan.py --runs 9`, 2026-12-21,
9 runs, nearest-rank p95:

| Case | Size | Reference p50 / p95 (ms) | Production p50 / p95 (ms) | Speed-up (p50) | Peak MiB before -> after |
| --- | --- | --- | --- | --- | --- |
| ordinary page | 512 KiB | 1556.1 / 1590.5 | **116.5 / 120.4** | 13.4x | 0.50 -> 0.51 |
| obfuscated page | 512 KiB | 3358.0 / 3506.3 | **319.9 / 373.7** | 10.5x | **36.29 -> 1.25** |
| ordinary page | 4 KiB | 12.4 / 15.3 | **1.0 / 2.0** | 12.7x | 0.01 -> 0.01 |

The 4 KiB row is the size a real observation usually has; the census
pays for itself there too, it does not only pay off on big pages.

Against the targets of the plan:

| Target | Result |
| --- | --- |
| 512 KiB ordinary <= 0.7 s | **116 ms** - met |
| Obfuscated peak memory <= 10 MiB | **1.25 MiB** - met |
| Same findings, same severity | proved by the test suite, not by this table |
| "100x" | **not reached** - 13.4x on the ordinary page. Not claimed. |

## 8. Reproduce

```
cd D:\gitAll\openeyes
python -m pytest -q tests/test_trust.py tests/test_trust_equivalence.py tests/test_trust_corpus_extra.py tests/test_trust_normalization.py
python benchmarks/bench_trust_gated_scan.py --runs 9
pwsh -NoProfile -File examples/quality-gate.ps1
```

## 9. What is not settled

Marked here rather than claimed:

* **The OCR speed-up is a proposal, not a measurement.** A read-only
  review of the OCR path (2026-12-21, session
  `01a2963b-2a16-7fd7-92c6-d89531903d50`) proposed ROI cropping,
  downsampling, an always-on engine and chunked parallelism. None of it
  has been measured on this machine, and the existing OCR tests use a
  fake engine, so the current 3.04 s figure cannot be attributed to the
  engine at all. The proposal is sound in shape - the measurement plan
  (line-level precision/recall/F1, CER, p50/p95, CPU, RSS, output bytes
  on the same screenshots) is the right one - but it is **待验证**.
* **The UIA cache is a design, not a prototype.** `detect_elements` still
  walks the tree itself; the review in `docs/p0b-uia-cache-design.md` and
  `docs/p0b-click-revalidation-review.md` is a design with a hard rule:
  no cache may ever supply a click coordinate. The review's receipt
  contract was corrected on 2026-12-21 - `click_source` is `revalidated`
  and nothing else; a `cached` value is a contract violation and the
  receipt should be refused.
* **Nothing here is an end-to-end agent safety score.** The benchmark is
  a scanner benchmark on generated text. No external dataset was run, and
  no external score is claimed.
* **The literal table is a mirror of the rules.** It is pinned by the
  static test, but a new rule needs a new table row; a rule that is
  forgotten is always searched (fail-open), never silently skipped.
