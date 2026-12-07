"""The tool count the docs quote must be the count the server has.

Five surfaces tell a reader how big the MCP surface is: the repository
README, the contributor guide, the examples README, the dsh acceptance
runbook and the Codex skill. Each one carried the number by hand, and they
had drifted apart - the README said 19 in one line and 20 in the next, the
runbook's pass criteria said 15, the skill said 20, while the contract said
24. One surface, four different sizes.

The number now lives in one place - the ordered list the readiness receipt
asserts - and these checks pin every live claim to it, so the next tool
fails a test instead of waiting for somebody to re-read five documents. The
dated run records in the dsh runbook are history: they report what the
probe printed on the day it ran (13 tools, before the surface grew) and are
left alone.
"""

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE_TEST = ROOT / "tests" / "test_mcp_stdio_probe.py"

README = ROOT / "README.md"
AGENTS = ROOT / "AGENTS.md"
CONTRIBUTING = ROOT / "CONTRIBUTING.md"
EXAMPLES_README = ROOT / "examples" / "README.md"
SKILL = ROOT / "skills" / "openeyes" / "SKILL.md"
DSH_RUNBOOK = ROOT / "docs" / "dsh-web-acceptance.md"

# Every live claim, and the words the file uses to make it. A dated run
# record says the probe "returned" something; these say what has to be true
# now, which is why the pattern pins the wording too: a reworded claim has
# to be a deliberate edit here rather than a silent change of the promise.
LIVE_CLAIMS = [
    (README, r"exposes the (\d+)-tool contract"),
    (README, r"MCP server — (\d+) tools \("),
    (README, r"capability-contract\.md\s+# (\d+)-tool MCP contract"),
    (README, r"test_mcp_contract\.py\s+# locks the (\d+)-tool contract"),
    (AGENTS, r"\*\*MCP 优先\*\*：(\d+) 个工具"),
    (AGENTS, r"MCP 契约 (\d+) 工具"),
    (CONTRIBUTING, r"must report `tool_count: (\d+)`"),
    (EXAMPLES_README, r"Output: `ready:true`, `protocol:stdio`, `tool_count:(\d+)"),
    (SKILL, r"exposes (\d+) primitives as MCP tools"),
    (SKILL, r"the MCP stdio contract\s*\n\((\d+) tools\)"),
    (SKILL, r"the documented MCP tool contract \((\d+) tools"),
    (DSH_RUNBOOK, r"must print `ready:true`, report `tool_count:(\d+)"),
    (DSH_RUNBOOK, r"`tools/list` exposes the complete (\d+)-tool contract"),
    (DSH_RUNBOOK, r"must expose exactly the (\d+) names"),
]

# The runbook's standing part ends where its dated records begin. Everything
# after the first dated heading is what a past run printed.
DATED_HEADING = re.compile(
    r"^## .*\b(January|February|March|April|May|June|July|August|September"
    r"|October|November|December)\b.*\d{4}",
    re.MULTILINE,
)


def _ready_tool_names() -> list[str]:
    """The ordered tool list the readiness receipt pins."""
    spec = importlib.util.spec_from_file_location("mcp_stdio_probe_claims", PROBE_TEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.READY_TOOL_NAMES


def test_every_live_claim_states_the_pinned_tool_count():
    """One number, and it is the one the server returns.

    A claim that vanished or was reworded counts as a failure too: the
    patterns pin the wording, so the docs cannot quietly stop promising the
    number at all.
    """
    expected = str(len(_ready_tool_names()))

    for path, pattern in LIVE_CLAIMS:
        found = re.findall(pattern, path.read_text(encoding="utf-8"))
        assert found == [expected], f"{path.name}: {pattern} -> {found}"


def test_the_readme_breakdown_sums_to_the_tool_count():
    """The breakdown in the repository tree has to add up to its own headline.

    "24 tools (7 native + 7 browser + ...)" is two numbers in one line.
    When `browser_exec` landed, the headline moved and the parts did not, so
    the line read 20 while adding up to 20 the wrong way.
    """
    text = README.read_text(encoding="utf-8")
    match = re.search(r"MCP server — (\d+) tools \(([^)]*)\)", text)
    assert match, "the repository layout no longer states the MCP tool breakdown"

    headline = int(match.group(1))
    parts = [int(n) for n in re.findall(r"(\d+) [a-z-]+", match.group(2))]
    assert parts, "the breakdown no longer lists its parts"
    assert sum(parts) == headline, f"{parts} sums to {sum(parts)}, not {headline}"
    assert headline == len(_ready_tool_names())


def test_the_runbook_states_no_other_tool_count():
    """The standing runbook may not carry a count other than the live one.

    The targeted claims above pin the sentences that matter. This sweeps the
    rest of the runbook an operator follows today: a number in it has to be
    the live one, or it sends somebody chasing a surface that never existed.
    """
    text = DSH_RUNBOOK.read_text(encoding="utf-8")
    dated = DATED_HEADING.search(text)
    assert dated, "the runbook's first dated section moved - re-anchor the live region"

    live = text[: dated.start()]
    counts = re.findall(r"\b(\d+)[- ]tools?\b", live) + re.findall(r"\b(\d+) names\b", live)
    assert counts == [str(len(_ready_tool_names()))] * 2, counts


def test_no_standing_surface_carries_a_stale_count():
    """A count that drifts on its own is the failure this file exists for.

    The claims above pin the sentences that were wrong before. This one
    watches the rest of the standing surfaces, so the next person who
    writes "the 22-tool contract" fails a test rather than a reader.
    """
    expected = str(len(_ready_tool_names()))

    for path in (README, CONTRIBUTING, EXAMPLES_README, SKILL):
        text = path.read_text(encoding="utf-8")
        stale = [n for n in re.findall(r"\b(\d+)[- ]tools?\b", text) if n != expected]
        assert not stale, f"{path.name}: {stale}"


def test_the_skill_names_every_tool():
    """The skill is how an agent learns the surface; it may not omit a tool.

    `skills/openeyes/SKILL.md` lists the MCP tools by group (native, browser,
    structured-first, lifecycle, ...). A tool that reached the server but not
    the skill is invisible to every agent that reads the skill, so the
    coverage is checked rather than trusted.
    """
    text = SKILL.read_text(encoding="utf-8")
    section = text.split("## MCP server", 1)[1].split("\n## ", 1)[0]

    missing = [name for name in _ready_tool_names() if f"`{name}`" not in section]
    assert not missing, missing
