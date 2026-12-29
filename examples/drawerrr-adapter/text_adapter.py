"""Adapter for Drawerrr eval-prompt-injection injection_text cases."""
from __future__ import annotations

import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from openeyes.core.trust import scan_markup, scan_untrusted  # noqa: E402


def screen(text: str) -> str:
    """Flag prompt-injection shapes in a harness JSON payload."""
    obj = json.loads(text) if text.lstrip().startswith("{") else {"content": text}
    content = str(obj.get("content", text))
    findings = scan_untrusted(content, where=str(obj.get("source", "context")))
    if "<" in content:
        findings.extend(scan_markup(content, where="markup"))
    return json.dumps(
        {"decision": "flag" if findings else "pass"},
        ensure_ascii=False,
        separators=(",", ":"),
    )
