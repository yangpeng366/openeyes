"""The capability contract's tool matrix must track the pinned MCP tool list.

The contract is what a host reads before it trusts the server, and it used to
claim 24 tools while listing 20. The four it forgot were the ones a host
calls to tell "the window is busy" from "the window is idle" - so the gap
was invisible: nothing compared the table with the tool list, and the audit
had to be redone by hand every time the surface moved.

The pinned list in ``tests/test_mcp_stdio_probe.py`` is the contract itself:
the readiness receipt asserts the server returns exactly those names in that
order. This module checks the document against that list, so an added,
renamed, dropped or reordered tool fails a test instead of waiting for
somebody to re-read the prose.
"""

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "docs" / "capability-contract.md"
PROBE_TEST = ROOT / "tests" / "test_mcp_stdio_probe.py"

SAFETY_CLASSES = {"read", "write", "high-risk"}
# A side-effecting tool has to say how it stays inert. These are the switches
# the repository uses for that: `dry_run` (native), `go` (browser), `live`
# (replay).
EXECUTION_SWITCHES = ("dry_run", "go", "live")


def _ready_tool_names() -> list[str]:
    """The ordered tool list the readiness receipt pins."""
    spec = importlib.util.spec_from_file_location("mcp_stdio_probe_contract", PROBE_TEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.READY_TOOL_NAMES


def _matrix_rows() -> list[list[str]]:
    """The rows of the contract's tool matrix, in document order."""
    text = CONTRACT.read_text(encoding="utf-8")
    section = text.split("## Tool matrix", 1)[1].split("\n## ", 1)[0]

    rows: list[list[str]] = []
    for line in section.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if not cells or set("".join(cells)) <= set("- :"):
            continue  # the separator row
        if cells[0] == "Tool":
            continue  # the header row
        rows.append(cells)
    return rows


def test_matrix_lists_every_tool_in_the_order_the_server_returns_them():
    """Row order is the contract, not a formatting choice.

    A host that pins the receipt's ``tool_names`` positionally breaks on a
    reorder that leaves the count alone, so the table has to carry the same
    order the server hands out.
    """
    rows = _matrix_rows()
    names = [row[0].strip("`") for row in rows]

    assert names == _ready_tool_names()


def test_every_matrix_row_declares_its_shape():
    """Each row names a surface, a safety class, a switch and an effect.

    The class column is what a host reads to decide what a tool may do, and
    the switch column is what keeps it inert. A read tool with no switch is
    the honest shape; a write or high-risk tool without one of the repository
    switches would read as "actuates by default".
    """
    for row in _matrix_rows():
        assert len(row) == 5, row
        tool, surface, safety_class, switch, effect = row

        assert tool.startswith("`") and tool.endswith("`"), tool
        assert surface, tool
        assert safety_class in SAFETY_CLASSES, tool
        assert effect, tool

        if safety_class == "read":
            assert switch == "none", tool
        else:
            assert any(f"`{name}=" in switch for name in EXECUTION_SWITCHES), tool


def test_the_tool_count_in_the_prose_matches_the_matrix():
    """The two counts in the prose are numbers a host copies verbatim.

    The contract tells an operator to require "exactly the 24 names in the
    matrix above". If the matrix and that sentence drift apart, the operator
    is left checking a list the document itself does not contain.
    """
    text = CONTRACT.read_text(encoding="utf-8")
    expected = len(_ready_tool_names())

    intro = re.search(r"describes the (\d+) tools exposed by", text)
    assert intro, "the contract no longer states how many tools it describes"
    assert int(intro.group(1)) == expected

    checklist = re.search(r"require exactly the (\d+) names in the matrix above", text)
    assert checklist, "the acceptance checklist no longer pins the tool count"
    assert int(checklist.group(1)) == expected
