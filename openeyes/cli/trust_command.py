"""Cross-platform CLI for checking untrusted text before an action."""
from __future__ import annotations

import json

import click

from openeyes.core.trust import authorize_action


@click.group("trust")
def trust() -> None:
    """Inspect prompt-injection risk in text an agent has read."""


@trust.command("screen")
@click.option("--text", "text_value", help="untrusted text to inspect")
@click.option("--file", "file_path", type=click.Path(exists=True, dir_okay=False),
              help="UTF-8 text file to inspect")
@click.option("--markup", is_flag=True, help="treat input as raw HTML or markup")
@click.option("--intent", help="the user's instruction that authorizes the action")
@click.option("--target", default="", show_default=True,
              help="the element or destination the agent proposes to act on")
@click.option("--action", default="inspect", show_default=True,
              help="the action the agent proposes")
@click.option("--policy", type=click.Choice(["default", "strict", "lockdown", "off"]),
              help="override OPENEYES_TRUST_POLICY for this check")
@click.option("--json", "as_json", is_flag=True, help="emit machine-readable JSON")
def screen(text_value: str | None, file_path: str | None, markup: bool,
           intent: str | None, target: str, action: str, policy: str | None,
           as_json: bool) -> None:
    """Scan content and report whether a proposed action is allowed."""
    if (text_value is None) == (file_path is None):
        raise click.UsageError("provide exactly one of --text or --file")
    content = text_value or ""
    if file_path is not None:
        from pathlib import Path
        content = Path(file_path).read_text(encoding="utf-8")
    decision = authorize_action(
        action=action,
        target=target,
        context="" if markup else content,
        markup=content if markup else "",
        intent=intent,
        policy=policy,
    )
    result = decision.to_dict()
    if as_json:
        click.echo(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        click.echo(decision.explain())
        for finding in decision.findings:
            click.echo(f"  {finding.severity}: {finding.rule}: {finding.snippet}")
    if decision.blocked:
        raise click.exceptions.Exit(2)
    if decision.needs_approval:
        raise click.exceptions.Exit(3)
