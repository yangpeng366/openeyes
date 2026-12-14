"""Behavioural tests for the DOM probe's shadow-root walk.

The probe is JavaScript, so these tests run it in Node against a small DOM
stand-in: the elements, the two roots and the two lookups the probe makes.
What is under test is the *walk* - the light DOM first, then every open
shadow root below it - and not a browser's selector engine.

The stand-in keeps the rules the walk depends on: a root answers
``querySelectorAll("*")`` with every element it holds and
``querySelectorAll(<interactive selector>)`` with the interactive ones only, a
host answers ``shadowRoot`` with its root or with null when the root is
closed, and ``getRootNode()`` answers the root an element really lives in.
A test that only counted elements would pass with a broken walk; these check
the name, the box and the focus that come with them.

Skipped when Node is not installed: the gate must not grow a hard dependency
on a runtime the project does not otherwise need.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from openeyes.backends import cdp  # noqa: E402
from openeyes.backends.dom_probe import dom_js  # noqa: E402

NODE = shutil.which("node")

#: The stand-in for the page. ``__MODE__`` is "open" or "closed".
SHIM = """
function makeEl(tag, opts) {
  opts = opts || {};
  return {
    tagName: tag.toUpperCase(),
    id: opts.id || "",
    className: opts.cls || "",
    innerText: opts.text || "",
    textContent: opts.text || "",
    disabled: false,
    value: undefined,
    isConnected: true,
    shadowRoot: opts.shadow || null,
    parentElement: opts.parent || null,
    _attrs: opts.attrs || {},
    _rect: opts.rect || {left: 10, top: 20, width: 40, height: 12},
    _interactive: !!opts.interactive,
    _root: null,
    getAttribute: function (n) {
      return Object.prototype.hasOwnProperty.call(this._attrs, n) ? this._attrs[n] : null;
    },
    getBoundingClientRect: function () { return this._rect; },
    getRootNode: function () { return this._root; },
  };
}

// The stand-in answers a selector the way a browser does: an id, a class,
// a tag name, or the list of interactive elements.
function matches(el, sel) {
  if (sel.charAt(0) === "#") return el.id === sel.slice(1);
  if (sel.charAt(0) === ".") return String(el.className || "").split(/\s+/).indexOf(sel.slice(1)) >= 0;
  if (sel.indexOf(",") >= 0) return !!el._interactive;
  return el.tagName.toLowerCase() === sel.toLowerCase();
}
function makeRoot(elements, host) {
  return {
    host: host || null,
    querySelectorAll: function (sel) {
      if (sel === "*") return elements.slice();
      return elements.filter(function (e) { return matches(e, sel); });
    },
    querySelector: function (sel) {
      var all = elements.filter(function (e) { return matches(e, sel); });
      return all.length ? all[0] : null;
    },
  };
}

var body = makeEl("body");
var lightButton = makeEl("button", {id: "light", text: "visible-button", interactive: true, parent: body});
var host = makeEl("div", {id: "gate", parent: body});
var shadowButton = makeEl("button", {id: "toggle", text: "shadow-toggle", interactive: true});
var shadowRoot = makeRoot([shadowButton], host);
if ("__MODE__" === "open") { host.shadowRoot = shadowRoot; }

var documentRoot = makeRoot([body, lightButton, host], null);
var document = {
  activeElement: null,
  body: body,
  querySelectorAll: function (sel) { return documentRoot.querySelectorAll(sel); },
  querySelector: function (sel) { return documentRoot.querySelector(sel); },
};
var window = {
  getComputedStyle: function () { return {visibility: "visible", display: "block"}; },
  scrollX: 0,
  scrollY: 0,
};
body._root = document;
lightButton._root = document;
host._root = document;
shadowButton._root = shadowRoot;
document.activeElement = shadowButton;
"""


def _run(script: str, tmp_path: Path) -> dict:
    """Run *script* in Node and return what it printed."""
    path = tmp_path / "probe.js"
    path.write_text(script, encoding="utf-8")
    proc = subprocess.run([NODE, str(path)], capture_output=True, text=True,
                          timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _probe_script(mode: str) -> str:
    """The stand-in plus the real probe, printing its answer."""
    return (
        SHIM.replace("__MODE__", mode)
        + "const __answer = " + dom_js("document") + ";\n"
        + "console.log(JSON.stringify(__answer));\n"
    )


def _focus_script(mode: str, selector: str) -> str:
    """The stand-in plus the real focus query, printing its answer."""
    expression = cdp._FOCUS_JS_TMPL.replace("arguments[0]", json.dumps(selector))
    return (
        SHIM.replace("__MODE__", mode)
        + "const __answer = " + expression + ";\n"
        + "console.log(JSON.stringify(__answer));\n"
    )


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_probe_sees_the_control_inside_an_open_shadow_root(tmp_path):
    """The control in the shadow root is an element like any other."""
    rows = _run(_probe_script("open"), tmp_path)
    names = [row["name"] for row in rows]
    assert names == ["visible-button", "shadow-toggle"], names
    shadow = rows[1]
    assert shadow["tag"] == "button"
    assert shadow["automation_id"] == "toggle"
    assert shadow["bbox"] == {"x": 10, "y": 20, "w": 40, "h": 12}
    # The chain stops at the shadow root, so it names the host instead.
    assert shadow["parent_chain"] == ["div"], shadow["parent_chain"]
    # The active element is the control inside the root, not its host.
    assert shadow["focused"] is True, shadow


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_a_closed_shadow_root_stays_out_of_sight(tmp_path):
    """A closed root answers null, so nothing of it is reported."""
    rows = _run(_probe_script("closed"), tmp_path)
    names = [row["name"] for row in rows]
    assert names == ["visible-button"], names


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_focus_query_reaches_into_an_open_shadow_root(tmp_path):
    """The selector that focuses a control looks into the roots too."""
    answer = _run(_focus_script("open", "#toggle"), tmp_path)
    assert answer == {"ok": True, "tag": "button"}, answer


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_focus_query_reports_a_name_it_cannot_find(tmp_path):
    """A name that is nowhere stays a refusal, not a wrong element."""
    answer = _run(_focus_script("open", "#nope"), tmp_path)
    assert answer == {"ok": False, "msg": "no element"}, answer
