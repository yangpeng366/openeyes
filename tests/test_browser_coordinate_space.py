"""The browser backends report one coordinate space: the viewport.

The CDP and WebDriver BiDi backends must answer the same numbers for the
same element. Both evaluate the same DOM probe rendered in the viewport
space - the page scroll is not added - so a caller that switches protocols
sees one page model, and a click at the reported centre lands on the
element as it is on the screen.
"""
from __future__ import annotations

from unittest.mock import MagicMock

from openeyes.backends import bidi
from openeyes.backends import cdp as cdpmod
from openeyes.backends.dom_probe import dom_js


def _bidi_scan_script() -> str:
    """The probe string the BiDi scan sends to the page."""
    conn = bidi.BidiConnection.__new__(bidi.BidiConnection)
    conn.context_id = "tab"
    conn.contexts = [{"context": "tab", "url": "https://example.test",
                      "parent": None}]
    conn.evaluate = MagicMock(return_value=[])
    conn._elements = []
    bidi.scan_dom(conn)
    return conn.evaluate.call_args.args[0]


def test_the_two_backends_evaluate_the_same_probe():
    """One probe text, one coordinate space: nothing to disagree about."""
    viewport_probe = dom_js("viewport")
    assert viewport_probe == cdpmod._DOM_JS
    assert _bidi_scan_script() == cdpmod._DOM_JS


def test_the_probe_is_rendered_for_the_viewport_space():
    assert 'var COORD_SPACE = "viewport";' in cdpmod._DOM_JS
    assert 'var COORD_SPACE = "document";' not in cdpmod._DOM_JS
