"""Behavioural tests for the DOM probe's frame walk.

The probe is JavaScript, so these tests run it in Node against a small DOM
stand-in: two documents, two frame elements and the lookups the probe makes.
What is under test is the *walk* - the light DOM, then the open shadow roots,
then the same-origin child documents - and not a browser's selector engine.

The stand-in keeps the rules the walk depends on: a document answers
``querySelectorAll("*")`` with every element it holds and
``querySelectorAll("iframe,frame")`` with the frames only, a host answers
``shadowRoot`` with its root or with null when the root is closed, a frame
answers ``contentDocument`` with the child document or with null when the
child is cross-origin, and an element reports the box it sits in.

A test that only counted elements would pass with a broken walk: these check
the name, the **box on the page** and the focus that come with them. The box
is the point - a control in a frame is only clickable if its place in the
parent is added to its place in the child.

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

from openeyes.backends import cdp, dom_probe  # noqa: E402
from openeyes.backends.dom_probe import dom_js  # noqa: E402

NODE = shutil.which("node")

#: The stand-in for the page: a light button, a same-origin frame whose
#: child document holds the control, and a cross-origin frame.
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
    value: opts.value,
    isConnected: true,
    shadowRoot: opts.shadow || null,
    parentElement: opts.parent || null,
    clientLeft: opts.clientLeft || 0,
    clientTop: opts.clientTop || 0,
    contentDocument: opts.doc || null,
    contentWindow: opts.win || null,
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
  if (sel.charAt(0) === ".") return String(el.className || "").split(/\\s+/).indexOf(sel.slice(1)) >= 0;
  if (sel.indexOf("iframe") >= 0) return el.tagName === "IFRAME" || el.tagName === "FRAME";
  if (sel.indexOf(",") >= 0) return !!el._interactive;
  return el.tagName.toLowerCase() === sel.toLowerCase();
}
function makeDoc(elements) {
  var body = null;
  var doc = {
    activeElement: null,
    body: null,
    querySelectorAll: function (sel) {
      if (sel === "*") return elements.slice();
      return elements.filter(function (e) { return matches(e, sel); });
    },
    querySelector: function (sel) {
      var all = elements.filter(function (e) { return matches(e, sel); });
      return all.length ? all[0] : null;
    },
  };
  for (var i = 0; i < elements.length; i++) {
    if (elements[i].tagName === "BODY") { body = elements[i]; elements[i]._root = doc; }
  }
  doc.body = body;
  for (var j = 0; j < elements.length; j++) elements[j]._root = doc;
  return doc;
}

var body = makeEl("body");
var lightButton = makeEl("button", {id: "light", text: "visible-button", interactive: true, parent: body});
lightButton.value = "visible-value";
var frame = makeEl("iframe", {id: "bench-frame", parent: body,
  rect: {left: 30, top: 40, width: 200, height: 100}, clientLeft: 1, clientTop: 1});
var foreign = makeEl("iframe", {id: "foreign", parent: body,
  rect: {left: 300, top: 40, width: 100, height: 50}});

var childBody = makeEl("body");
var childButton = makeEl("button", {id: "confirm", interactive: true, parent: childBody,
  rect: {left: 5, top: 6, width: 40, height: 12},
  attrs: {"aria-label": "iframe-confirm"}});
var childDoc = makeDoc([childBody, childButton]);
var childWin = {getComputedStyle: function () { return {visibility: "visible", display: "block"}; },
  scrollX: 0, scrollY: 0};
frame.contentDocument = childDoc;
frame.contentWindow = childWin;
// A cross-origin frame refuses the read outright, the way a browser does.
Object.defineProperty(foreign, "contentDocument", {
  get: function () { throw new Error("SecurityError: cross-origin frame"); },
});
foreign.contentWindow = null;

var document = makeDoc([body, lightButton, frame, foreign]);
var window = {
  getComputedStyle: function () { return {visibility: "visible", display: "block"}; },
  scrollX: 0,
  scrollY: 40,
};
childDoc.activeElement = childButton;
"""


def _run(script: str, tmp_path: Path) -> dict:
    """Run *script* in Node and return what it printed."""
    path = tmp_path / "probe.js"
    path.write_text(script, encoding="utf-8")
    proc = subprocess.run([NODE, str(path)], capture_output=True, text=True,
                          timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _probe_script(space: str = "document") -> str:
    """The stand-in plus the real probe, printing its answer."""
    return (
        SHIM
        + "const __answer = " + dom_js(space) + ";\n"
        + "console.log(JSON.stringify(__answer));\n"
    )


def _focus_script(selector: str) -> str:
    """The stand-in plus the real focus query, printing its answer."""
    expression = cdp._FOCUS_JS_TMPL.replace("arguments[0]", json.dumps(selector))
    return (
        SHIM
        + "const __answer = " + expression + ";\n"
        + "console.log(JSON.stringify(__answer));\n"
    )


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_probe_sees_the_control_inside_a_same_origin_frame(tmp_path):
    """The control in the child document is an element like any other."""
    rows = _run(_probe_script(), tmp_path)
    names = [row["name"] for row in rows]
    assert names == ["visible-button", "iframe-confirm"], names

    frame_row = rows[1]
    assert frame_row["tag"] == "button"
    assert frame_row["automation_id"] == "confirm"
    # The box is the box *on the page*: the control's place in the child
    # document plus the frame's place in the parent, and the frame's border
    # sits outside its content box, which is what clientLeft reports.
    # The document space includes the page's scroll: the page is scrolled
    # 40 px, so the control sits 87 px down the page and 47 px down the
    # screen.
    assert frame_row["bbox"] == {"x": 36, "y": 87, "w": 40, "h": 12}, frame_row
    assert frame_row["center"] == {"x": 56, "y": 93}, frame_row
    # The chain ends at the frame's own body, so the frame is named.
    assert frame_row["parent_chain"] == ["iframe", "body"], frame_row
    # The focused control is the one inside the frame, not the frame itself.
    assert frame_row["focused"] is True, frame_row


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_a_cross_origin_frame_stays_out_of_sight(tmp_path):
    """A frame the page cannot read stays out of the answer."""
    rows = _run(_probe_script(), tmp_path)
    names = [row["name"] for row in rows]
    # The same-origin control is there; the cross-origin one is not, and the
    # refusal did not cost the walk the rest of the page.
    assert names == ["visible-button", "iframe-confirm"], names


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_viewport_space_leaves_the_page_scroll_out(tmp_path):
    """The viewport space is what it says: no scroll added."""
    rows = _run(_probe_script("viewport"), tmp_path)
    frame_row = rows[1]
    assert frame_row["bbox"] == {"x": 36, "y": 47, "w": 40, "h": 12}, frame_row


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_two_spaces_differ_by_exactly_the_page_scroll(tmp_path):
    """The gap between the two spaces is the scroll - 40 px here."""
    document = _run(_probe_script("document"), tmp_path)
    viewport = _run(_probe_script("viewport"), tmp_path)
    scroll = 40  # SHIM's window.scrollY
    assert document[1]["center"]["y"] - viewport[1]["center"]["y"] == scroll
    assert document[1]["center"]["x"] == viewport[1]["center"]["x"]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_finder_reports_where_the_element_is_on_the_screen(tmp_path):
    """The click point is a screen point: the page's scroll is not in it."""
    script = (
        SHIM
        + "const __o = " + dom_probe.FIND_BY_SELECTOR_JS + ";\n"
        + "const __hit = __o.find(\"#confirm\", 56, 53);\n"
        + "console.log(JSON.stringify({vx: __hit.vx, vy: __hit.vy}));\n"
    )
    answer = _run(script, tmp_path)
    # The frame's own place (30 + 1) plus the control's centre in the child
    # (5 + 20, 6 + 6) - and no scroll, because a click goes to the screen.
    assert answer["vy"] == 53, answer
    assert answer["vx"] == 56, answer


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_focus_query_reaches_into_a_same_origin_frame(tmp_path):
    """The selector that focuses a control looks into the frames too."""
    answer = _run(_focus_script("#confirm"), tmp_path)
    assert answer == {"ok": True, "tag": "button"}, answer


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_focus_query_reports_a_name_it_cannot_find(tmp_path):
    """A name that is nowhere stays a refusal, not a wrong element."""
    answer = _run(_focus_script("#nope"), tmp_path)
    assert answer == {"ok": False, "msg": "no element"}, answer


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_probe_reports_the_value_of_a_control(tmp_path):
    """The DOM probe already read the value - it now reaches Element."""
    rows = _run(_probe_script("viewport"), tmp_path)
    assert rows[0]["value"] == "visible-value"
    assert dom_probe.make_element(rows[0]).value == "visible-value"
