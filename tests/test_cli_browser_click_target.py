"""A browser click that names no target must not act.

``eyes browser click --go`` used to fall back to the first element the DOM
scan returned, so a malformed tool call still clicked something - on this
machine it clicked a cookie banner on another tab. The native click refuses
the same call, and the MCP surface has no such fallback, so the CLI is where
the hole was.
"""
from __future__ import annotations

import json

from click.testing import CliRunner

from openeyes.cli.main import cli
from openeyes.core.schema import BBox, Center, Element, ElementState


def _element(name: str) -> Element:
    return Element(
        backend="cdp",
        control_type="Button",
        name=name,
        bbox=BBox(0, 0, 100, 30),
        center=Center(50, 15),
        state=ElementState(enabled=True, visible=True, focused=False),
    )


class _FakeBackend:
    """Just enough browser for the click path."""

    def __init__(self):
        self.clicked: list[str] = []

    def connect(self, **kwargs):
        return object()

    def scan_dom(self, conn):
        return [_element("Transfer"), _element("Archive")]

    def context_around(self, conn, chosen):
        return {}

    def click_center(self, conn, chosen):
        self.clicked.append(chosen.name)
        return {"method": "mouse"}


def _run(*args):
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


def test_browser_click_without_a_target_refuses_and_clicks_nothing(monkeypatch):
    backend = _FakeBackend()
    monkeypatch.setattr("openeyes.cli.main._backend", lambda protocol: backend)

    result = _run("--json", "browser", "click", "--port", "9411", "--go")

    assert result.exit_code != 0
    assert backend.clicked == []
    payload = json.loads(result.stdout)
    assert "hint" in payload["error"]


def test_browser_click_with_a_name_still_clicks(monkeypatch):
    backend = _FakeBackend()
    monkeypatch.setattr("openeyes.cli.main._backend", lambda protocol: backend)

    result = _run("--json", "browser", "click", "--port", "9411",
                  "--name-contains", "Transfer", "--go")

    assert result.exit_code == 0
    assert backend.clicked == ["Transfer"]
