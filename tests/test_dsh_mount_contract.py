import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRAGMENT = ROOT / "examples" / "dsh-openeyes-mcp.yml"


def _fragment_mount_cwd() -> str:
    """The working directory the MCP mount starts the server from."""
    fragment = FRAGMENT.read_text(encoding="utf-8")
    match = re.search(r"cwd:\s*(\S+)", fragment)
    assert match, "the fragment no longer names a working directory"
    return match.group(1)


def test_dsh_fragment_uses_repository_local_stdio_server():
    fragment = FRAGMENT.read_text(encoding="utf-8")

    assert "id: mcp-openeyes" in fragment
    assert "name: '@deepseek-ai/dsh-mcp-client'" in fragment
    assert "transport: stdio" in fragment
    assert "command: python" in fragment
    assert "- 'openeyes.mcp.server'" in fragment
    assert "failOnStartupError: true" in fragment


def test_the_mount_points_at_this_checkout():
    """The mount starts the server from this directory; if it points
    elsewhere the host loses every mcp__openeyes__* tool without saying why.

    `cwd` decides where the server process starts and `failOnStartupError`
    turns a missing directory into a startup failure, so the drive letter has
    to be the one this checkout lives on: the external dock can be offline,
    and a fragment left pointing at it takes the whole MCP surface with it.
    """
    mount = _fragment_mount_cwd()
    assert Path(mount).name == "openeyes"
    if os.environ.get("GITHUB_ACTIONS"):
        pytest.skip("CI checks the tree out elsewhere; only the name is meaningful there")
    assert os.path.normcase(os.path.abspath(mount)) == os.path.normcase(os.path.abspath(ROOT)), mount


def test_dsh_preflight_is_read_only_and_has_dump_config_gate():
    script = (ROOT / "examples" / "dsh-preflight.ps1").read_text(encoding="utf-8")
    contract = (ROOT / "docs" / "capability-contract.md").read_text(encoding="utf-8")

    assert "& npm" not in script
    assert "& dsh plugin" not in script
    assert "Test-Path -LiteralPath $pluginPackagePath" in script
    assert "$expectedVersion = '0.2.2-rc.5'" in script
    assert "dsh_mcp_client = $pluginVersion -eq $expectedVersion" in script
    assert "dsh_version_matches" in script
    assert "dsh_version" in script
    assert "missing_prerequisites" in script
    assert "next_action" in script
    assert "npm install -g @deepseek-ai/dsh@$expectedVersion" in script
    assert "dsh plugin --profile web add @deepseek-ai/dsh-mcp-client@$expectedVersion" in script
    assert "Then rerun: pwsh -NoProfile -File examples\\dsh-preflight.ps1" in script
    assert "dsh-mcp-client@0.2.2-rc.5" in contract
    assert "dsh@0.2.2-rc.5" in contract
    assert "--dump-config" in script
    assert "exit 2" in script
    assert "mcp_mount_cwd" in script
    assert "mcp_mount_cwd_exists" in script
    assert "mcp_mount_cwd" in contract
