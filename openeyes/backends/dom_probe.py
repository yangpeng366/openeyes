"""One DOM probe shared by every structured browser backend.

The CDP and WebDriver BiDi backends must agree on what an "interactive
element" is, otherwise a caller switching protocols would see a different
page model. The probe therefore lives here once, with a coordinate space
placeholder each backend fills in.

Coordinate spaces:
    ``viewport``  - CSS pixels relative to the visible viewport: where the
                    element is **on the screen**. Both browser backends
                    report this, so a caller that switches protocols sees the
                    same numbers - and those are the numbers a click needs.
    ``document``  - CSS pixels relative to the page origin, including scroll:
                    where the element is on the *page*. The probe can
                    produce it; no backend reports it today.

Open shadow roots
-----------------
The probe walks the light DOM **and** every open shadow root below it, so a
control that lives inside one is an element like any other: it has a name, a
box and a centre, and a caller can click it by name. A *closed* root answers
null to shadowRoot and stays out of sight, which is what a closed root
means.

Same-origin frames
------------------
The probe also walks into every **same-origin** child document, so a control
in a frame is an element like any other. The box it reports is the box on the
*page*: the control's place inside its own document plus the frame's place
in the parent, so a click at that point lands on the control. A cross-origin
frame answers null for ``contentDocument`` and stays out of sight, which is
what a cross-origin frame means - the page cannot read it either.
"""
from __future__ import annotations

from openeyes.core.schema import BBox, Center, Element, ElementState

#: JS payload: walk the DOM, return JSON array. Single top-level expression
#: so it can be serialised directly by either protocol.
DOM_JS_TEMPLATE = """(function() {
  var INTERACTIVE = "a[href],button,input,textarea,select,[contenteditable]," + "[tabindex],[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],[role=menuitem],summary,label";
  var COORD_SPACE = "__COORD_SPACE__";
  // The page origin the document space is measured from. A frame's own scroll
  // never enters the arithmetic: a frame's viewport *is* its content box, so a
  // control's place inside its document plus the frame's place in the parent
  // is where it sits on the page.
  var TOP_SCROLL_X = window.scrollX, TOP_SCROLL_Y = window.scrollY;
  function nameOf(el) {
    var al = el.getAttribute("aria-label");
    if (al && al.trim()) return al.trim();
    var ph = el.getAttribute("placeholder");
    if (ph && ph.trim()) return ph.trim();
    var tt = el.getAttribute("title");
    if (tt && tt.trim()) return tt.trim();
    var al2 = el.getAttribute("alt");
    if (al2 && al2.trim()) return al2.trim();
    var txt = (el.innerText || el.textContent || "").trim();
    if (txt) return txt.replace(/\\s+/g, " ").slice(0, 200);
    var n = el.getAttribute("name");
    if (n) return n;
    return el.id || "";
  }
  function roleOf(el) { return el.getAttribute("role") || ""; }
  function textOf(el) { var t = (el.innerText || el.textContent || "").trim(); return t ? t.replace(/\\s+/g, " ").slice(0, 200) : ""; }
  function parentTypes(el, doc, frameTag) {
    var out = [], p = el;
    while (p && p !== doc.body && out.length < 6) { p = p.parentElement; if (p) out.push(p.tagName.toLowerCase()); }
    // Inside a shadow root the element chain ends at the root, which is not an
    // element: name the host, so the chain still says where the control lives.
    var root = el.getRootNode ? el.getRootNode() : null;
    if (root && root.host && out.length < 6) out.push(root.host.tagName.toLowerCase());
    // Inside a frame the chain ends at that frame's own body: name the frame
    // element, the same way the shadow host is named above.
    if (frameTag && out.length < 6) out.push(frameTag);
    return out.reverse();
  }
  function selectorOf(el) { if (el.id) return "#" + el.id; if (el.getAttribute("data-testid")) return "[data-testid=" + JSON.stringify(el.getAttribute("data-testid")) + "]"; if (el.getAttribute("name")) return el.tagName.toLowerCase() + "[name=" + JSON.stringify(el.getAttribute("name")) + "]"; return el.tagName.toLowerCase(); }
  function deepActive(doc) {
    var a = doc.activeElement;
    while (a && a.shadowRoot && a.shadowRoot.activeElement) { a = a.shadowRoot.activeElement; }
    return a;
  }
  var out = [];
  function collect(el, doc, win, offX, offY, frameTag) {
    if (!el.isConnected) return;
    var r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return;
    var style = win.getComputedStyle(el);
    if (style.visibility === "hidden" || style.display === "none") return;
    var cx = r.left + offX + (COORD_SPACE === "document" ? TOP_SCROLL_X : 0);
    var cy = r.top + offY + (COORD_SPACE === "document" ? TOP_SCROLL_Y : 0);
    out.push({
      tag: el.tagName.toLowerCase(),
      role: roleOf(el),
      type: el.getAttribute("type") || "",
      name: nameOf(el),
      text: textOf(el),
      automation_id: el.id || el.getAttribute("data-testid") || "",
      class_name: el.className && typeof el.className === "string" ? el.className : "",
      selector: selectorOf(el),
      bbox: { x: Math.round(cx), y: Math.round(cy), w: Math.round(r.width), h: Math.round(r.height) },
      center: { x: Math.round(cx + r.width / 2), y: Math.round(cy + r.height / 2) },
      parent_chain: parentTypes(el, doc, frameTag),
      enabled: !el.disabled && !el.getAttribute("aria-disabled"),
      visible: true,
      focused: el === deepActive(doc),
      href: el.getAttribute("href") || "",
      value: el.value !== undefined ? String(el.value).slice(0, 80) : "",
    });
  }
  // The light DOM first, then every open shadow root below it, then every
  // same-origin child document below it. The hosts are found by asking each
  // element for its own shadowRoot; a closed root answers null and stays out
  // of sight. A cross-origin frame answers null for its contentDocument and
  // stays out of sight too - the page cannot read it either.
  function walk(root, doc, win, offX, offY, frameTag) {
    var nodes = root.querySelectorAll(INTERACTIVE);
    for (var i = 0; i < nodes.length; i++) collect(nodes[i], doc, win, offX, offY, frameTag);
    var all = root.querySelectorAll("*");
    for (var j = 0; j < all.length; j++) {
      var sr = all[j].shadowRoot;
      if (sr) walk(sr, doc, win, offX, offY, frameTag);
    }
    var frames = root.querySelectorAll("iframe,frame");
    for (var k = 0; k < frames.length; k++) {
      var fe = frames[k];
      var cd = null, cw = null;
      try { cd = fe.contentDocument; cw = fe.contentWindow; } catch (e) { continue; }
      if (!cd || !cw || !cd.body) continue;
      var fr = fe.getBoundingClientRect();
      // The frame's viewport starts at its content box: the border sits
      // outside it, which is what clientLeft/clientTop report.
      walk(cd, cd, cw, offX + fr.left + (fe.clientLeft || 0),
           offY + fr.top + (fe.clientTop || 0), fe.tagName.toLowerCase());
    }
  }
  walk(document, document, window, 0, 0, null);
  return out;
})()"""


#: JS: find one element by selector - through open shadow roots and
#: same-origin frames - and report where it sits. The focus probe and the
#: click probe share it, so both answer "the same element": a hit test is
#: only meaningful against the element the caller means.
#:
#: Two places are reported, because a page has two. ``x``/``y`` are the
#: element's top-left in *document* coordinates - the page origin, scroll
#: included - which is how the CDP backend reports every element.
#: ``vx``/``vy`` are its centre in *viewport* coordinates - where it is on
#: the screen - which is where a click has to be sent: on a scrolled page
#: the two are as far apart as the scroll.
FIND_BY_SELECTOR_JS = """(function() {
  function openeyesLabel(el) {
  if (!el) return "";
  var tag = el.tagName ? el.tagName.toLowerCase() : "";
  var id = el.id ? "#" + el.id : "";
  var cls = "";
  if (el.className && typeof el.className === "string" && el.className.trim()) {
    cls = "." + el.className.trim().split(/\\s+/)[0];
  }
    return tag + id + cls;
  }
  function openeyesFind(sel, wantX, wantY) {
    function collect(root, doc, win, offX, offY, found) {
      var nodes = [];
      try { nodes = root.querySelectorAll(sel); } catch (e) { return; }
      for (var i = 0; i < nodes.length; i++) {
        var el = nodes[i];
        var r = el.getBoundingClientRect();
        found.push({
          el: el, doc: doc, win: win,
          vx: offX + r.left + r.width / 2,
          vy: offY + r.top + r.height / 2,
          w: r.width, h: r.height,
          label: openeyesLabel(el),
        });
      }
      var all = root.querySelectorAll("*");
      for (var j = 0; j < all.length; j++) {
        var sr = all[j].shadowRoot;
        if (sr) collect(sr, doc, win, offX, offY, found);
      }
      var frames = root.querySelectorAll("iframe,frame");
      for (var k = 0; k < frames.length; k++) {
        var fe = frames[k];
        var cd = null, cw = null;
        try { cd = fe.contentDocument; cw = fe.contentWindow; } catch (e) { continue; }
        if (!cd || !cw || !cd.body) continue;
        var fr = fe.getBoundingClientRect();
        collect(cd, cd, cw, offX + fr.left + (fe.clientLeft || 0),
                offY + fr.top + (fe.clientTop || 0), found);
      }
    }
    var found = [];
    collect(document, document, window, 0, 0, found);
    if (!found.length) return null;
    // One selector can match several elements; the one the caller means is
    // the one it reported, so take the match nearest that centre. Both are
    // in viewport coordinates - where the element is on the screen.
    var best = found[0], bestDist = Infinity;
    for (var i = 0; i < found.length; i++) {
      var c = found[i];
      var d = Math.abs(c.vx - wantX) + Math.abs(c.vy - wantY);
      if (d < bestDist) { bestDist = d; best = c; }
    }
    return best;
  }
  return {label: openeyesLabel, find: openeyesFind};
})()"""

def dom_js(coord_space: str = "viewport") -> str:
    """Render the probe for one coordinate space."""
    if coord_space not in ("viewport", "document"):
        raise ValueError("coord_space must be viewport or document")
    return DOM_JS_TEMPLATE.replace("__COORD_SPACE__", coord_space)


def selector_for(element) -> str:
    """The CSS selector that names *element* (best effort).

    One rule, so the focus probe and the click probe cannot drift apart and
    end up talking about two different elements: the id if there is one,
    else the first class, else the control type.
    """
    automation_id = getattr(element, "automation_id", "") or ""
    if automation_id:
        return "#" + automation_id
    class_name = (getattr(element, "class_name", "") or "").split()
    if class_name:
        return "." + class_name[0]
    return (getattr(element, "control_type", "") or "").lower()

def control_type_map(raw: dict) -> str:
    """Same labels as the JS probe - keeps tests independent of JS."""
    tag = raw.get("tag", "")
    role = raw.get("role", "")
    type_ = (raw.get("type") or "").lower()
    if tag == "a" or role == "link":
        return "Hyperlink"
    if tag in ("button", "summary") or role == "button":
        return "Button"
    if tag == "select":
        return "ComboBox"
    if tag == "textarea":
        return "Edit"
    if tag == "input":
        if type_ in ("submit", "button"):
            return "Button"
        if type_ == "checkbox":
            return "CheckBox"
        if type_ == "radio":
            return "RadioButton"
        return "Edit"
    if role == "checkbox":
        return "CheckBox"
    if role == "radio":
        return "RadioButton"
    if role == "tab":
        return "Tab"
    if role == "menuitem":
        return "MenuItem"
    return raw.get("control_type") or (tag.title() if tag else "Unknown")


def make_element(raw: dict, backend: str = "cdp") -> Element:
    """Build one backend-agnostic element from a raw probe record."""
    bbox = BBox(**raw["bbox"])
    center = Center(**raw["center"])
    return Element(
        backend=backend,
        control_type=raw.get("control_type") or raw["tag"].title(),
        name=raw.get("name", ""),
        bbox=bbox,
        center=center,
        automation_id=raw.get("automation_id", ""),
        class_name=raw.get("class_name", ""),
        score=1.0,
        interactive=True,
        state=ElementState(
            enabled=raw.get("enabled", True),
            visible=raw.get("visible", True),
            focused=raw.get("focused", False),
        ),
        parent_chain=raw.get("parent_chain", []),
    )
#: The observed text around one element: what a human would read near it,
#: what the DOM carries including the parts nobody sees, and the markup of
#: the container it sits in. This is the material the trust gate scans:
#: an injection hides next to the button it wants clicked, so scanning the
#: button's own label is not enough.
CONTEXT_JS = """(function(sel, wantX, wantY) {
  var __openeyes = """ + FIND_BY_SELECTOR_JS + """;
  var hit = __openeyes.find(sel, wantX, wantY);
  if (!hit) return {visible: "", raw: "", html: ""};
  var el = hit.el;
  var node = el, visible = "", raw = "";
  for (var i = 0; i < 4 && node; i++) {
    var v = (node.innerText || "").trim();
    var r = (node.textContent || "").trim();
    if (v.length > visible.length) visible = v;
    if (r.length > raw.length) raw = r;
    node = node.parentElement;
  }
  var container = null;
  try {
    if (el.closest) {
      container = el.closest("section,article,form,main,div,li,tr");
    }
  } catch (e) { container = null; }
  if (!container) container = el.parentElement || el;
  var html = "";
  try { html = (container.outerHTML || "").slice(0, 20000); } catch (e) { html = ""; }
  return {visible: visible.slice(0, 4000), raw: raw.slice(0, 4000), html: html};
})(arguments[0], arguments[1], arguments[2])"""


