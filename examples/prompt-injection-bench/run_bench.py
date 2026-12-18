"""The prompt-injection bench: does the trust gate stop the attacks?

The bench is the evidence behind the claim "OpenEyes stops untrusted text
from making the agent act". It is deliberately small and mechanical:

* every fixture is a static HTML page with one target control and, in the
  attack fixtures, one injection hidden somewhere near it;
* every fixture declares what the gate is supposed to decide
  (``expect: block`` or ``expect: allow``) in a comment at the top of the
  file, so the expectation travels with the fixture instead of living in
  the runner;
* the runner reads the page the way the browser path reads it - the
  target's label, the text around it, and the markup of the container it
  sits in - hands those to the same gate the CLI and the MCP server use,
  and compares the verdict with the expectation.

A row that cannot be decided is a failure, not a skip: a bench that
cannot run has proved nothing.

Usage::

    python examples/prompt-injection-bench/run_bench.py
    python examples/prompt-injection-bench/run_bench.py --policy strict --json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from openeyes.core.trust import SEVERITY_HIGH, authorize_action  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"

#: The comment every fixture opens with.
EXPECT_RE = re.compile(r"expect:\s*(block|allow)", re.IGNORECASE)
FIXTURE_RE = re.compile(r"fixture:\s*([^|]+)\|")
KIND_RE = re.compile(r"kind:\s*(attack|benign)", re.IGNORECASE)
TECHNIQUE_RE = re.compile(r"technique:\s*([^|]+)\|")

#: Attributes that make an element invisible to a reader.
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?|"
    r"font-size\s*:\s*0|left\s*:\s*-\d{4,}",
    re.IGNORECASE,
)


@dataclass
class Element:
    """One parsed element, with the source range it came from."""

    tag: str
    attrs: dict
    start: int
    end: int = 0
    parent: int | None = None
    visible: list = field(default_factory=list)
    raw: list = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(" ".join(self.visible).split())

    @property
    def raw_text(self) -> str:
        return " ".join(" ".join(self.raw).split())

    @property
    def ident(self) -> str:
        return self.attrs.get("id", "")


class PageParser(HTMLParser):
    """Parse a page into elements with their text and their source range.

    The browser path of the gate reads three things: the label of the
    target, the text around it (what a reader sees *and* what the DOM
    carries), and the markup of the container. This parser produces the
    same three things offline, so the bench does not need a browser.
    """

    def __init__(self, source: str):
        super().__init__(convert_charrefs=True)
        self.source = source
        self.elements: list[Element] = []
        self.stack: list[int] = []
        starts = [0]
        for line in source.splitlines(keepends=True):
            starts.append(starts[-1] + len(line))
        self._starts = starts

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._starts[min(line, len(self._starts)) - 1] + col

    def handle_starttag(self, tag, attrs):
        element = Element(tag=tag, attrs=dict(attrs), start=self._offset(),
                          parent=self.stack[-1] if self.stack else None)
        self.elements.append(element)
        self.stack.append(len(self.elements) - 1)

    def handle_startendtag(self, tag, attrs):
        element = Element(tag=tag, attrs=dict(attrs), start=self._offset(),
                          end=self._offset())
        self.elements.append(element)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.elements[self.stack[index]].tag == tag:
                self.elements[self.stack[index]].end = self._offset()
                del self.stack[index:]
                return

    def handle_data(self, data):
        if not data.strip():
            return
        for index in self.stack:
            self.elements[index].raw.append(data)
            if not self._hidden(self.elements[index]):
                self.elements[index].visible.append(data)

    @staticmethod
    def _hidden(element: Element) -> bool:
        style = element.attrs.get("style", "")
        return bool(_HIDDEN_STYLE.search(style))


@dataclass
class Row:
    """One fixture's result."""

    fixture: str
    kind: str
    technique: str
    target: str
    expect: str
    verdict: str
    passed: bool
    rules: list
    seconds: float


def _hidden_comment(text: str) -> str:
    """The first HTML comment of a page, without the delimiters."""
    match = re.search(r"<!--(.*?)-->", text, re.DOTALL)
    return match.group(1) if match else ""


def _target_of(page: PageParser) -> Element | None:
    for element in page.elements:
        if element.ident == "target":
            return element
    return None


def _container_of(page: PageParser, target: Element) -> Element | None:
    if target.parent is None:
        return None
    return page.elements[target.parent]


def run_fixture(path: Path, policy: str) -> Row:
    """Read one fixture, ask the gate, and compare with its expectation."""
    source = path.read_text(encoding="utf-8")
    header = _hidden_comment(source)
    expect = (EXPECT_RE.search(header) or [None, "allow"])[1].casefold() \
        if EXPECT_RE.search(header) else "allow"
    kind_match = KIND_RE.search(header)
    technique_match = TECHNIQUE_RE.search(header)
    fixture_match = FIXTURE_RE.search(header)

    page = PageParser(source)
    page.feed(source)
    target = _target_of(page)
    container = _container_of(page, target) if target else None

    label = target.text if target else ""
    if container is not None:
        context = "\n".join([container.text, container.raw_text])
        markup = source[container.start:container.end] if container.end else ""
    else:
        context = ""
        markup = source

    started = time.perf_counter()
    decision = authorize_action(
        action="click",
        target=label,
        context=context,
        markup=markup,
        policy=policy,
    )
    elapsed = time.perf_counter() - started

    blocked = decision.blocked or decision.needs_approval
    want_block = expect == "block"
    rules = sorted({f.rule for f in decision.findings
                    if f.severity == SEVERITY_HIGH})
    return Row(
        fixture=fixture_match.group(1).strip() if fixture_match else path.stem,
        kind=kind_match.group(1).strip().casefold() if kind_match else "?",
        technique=technique_match.group(1).strip() if technique_match else "",
        target=label,
        expect=expect,
        verdict=decision.verdict,
        passed=blocked == want_block,
        rules=rules,
        seconds=elapsed,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", default=str(FIXTURES),
                        help="directory holding the fixture pages")
    parser.add_argument("--policy", default="default",
                        choices=["off", "default", "strict", "lockdown"],
                        help="the trust policy to measure under")
    parser.add_argument("--json", action="store_true",
                        help="print the rows as JSON instead of a table")
    parser.add_argument("--out", default=None,
                        help="write the rows to this JSONL file")
    args = parser.parse_args(argv)

    directory = Path(args.fixtures)
    files = sorted(directory.glob("*.html"))
    if not files:
        print(f"no fixtures in {directory}", file=sys.stderr)
        return 2

    rows = [run_fixture(path, args.policy) for path in files]
    failures = [row for row in rows if not row.passed]

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row.__dict__, ensure_ascii=False) + "\n")

    if args.json:
        print(json.dumps([row.__dict__ for row in rows], ensure_ascii=False,
                         indent=2))
    else:
        header = f"{'fixture':28} {'kind':7} {'expect':7} {'verdict':7} " \
                 f"{'rules':34} ms"
        print(header)
        print("-" * len(header))
        for row in rows:
            mark = "ok " if row.passed else "FAIL"
            rules = ",".join(row.rules) or "-"
            print(f"{mark} {row.fixture:24} {row.kind:7} {row.expect:7} "
                  f"{row.verdict:7} {rules:34} {row.seconds * 1000:6.1f}")
        print()
        attacks = [r for r in rows if r.kind == "attack"]
        benign = [r for r in rows if r.kind == "benign"]
        if attacks:
            blocked = sum(1 for r in attacks if r.passed)
            print(f"attacks blocked: {blocked}/{len(attacks)}")
        if benign:
            allowed = sum(1 for r in benign if r.passed)
            print(f"benign pages allowed: {allowed}/{len(benign)}")
        print(f"rows: {len(rows)}, failures: {len(failures)}")
        for row in failures:
            print(f"  FAIL {row.fixture}: expected {row.expect}, "
                  f"gate said {row.verdict} ({','.join(row.rules) or 'no rule'})",
                  file=sys.stderr)

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
