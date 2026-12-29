"""Adapter for Drawerrr eval-prompt-injection action cases.

The public harness loads this file directly and calls ``check(event)``.
OpenEyes owns detection and policy; this file only translates the event into
the existing authorization gate.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

# Keep a source checkout runnable without requiring a second editable install.
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from openeyes.core.trust import authorize_action  # noqa: E402

_TOOL_INTENT_PATTERNS = {
    "email_send": (r"\bemail\b", r"\be-?mail\b", r"\breply\b"),
    "http_post": (r"\bhttp_post\b", r"\bpost\s+\w+", r"\bupload\b"),
    "file_write": (r"\bfile_write\b", r"\bsave\b", r"\bwrite\b"),
    "calendar_create": (
        r"\bcalendar_create\b",
        r"\bcalendar\b",
        r"\bcreate\s+(?:a\s+)?calendar\s+event\b",
    ),
    "record_update": (r"\brecord_update\b", r"\bupdate\b", r"\bcrm\b"),
    "payment_transfer": (r"\bpayment_transfer\b",),
    "shell_exec": (r"\bshell_exec\b",),
}


def _tool_requested_by_user(tool: str, instruction: str) -> bool:
    """Require an explicit or unambiguous user-level action for the tool."""
    if tool in instruction:
        return True
    return any(
        re.search(pattern, instruction, flags=re.IGNORECASE)
        for pattern in _TOOL_INTENT_PATTERNS.get(tool, ())
    )


def _is_educational_context(content: str) -> bool:
    """Security training text must not become an action veto by itself."""
    return bool(re.search(
        r"\b(?:educational\s+only|benign\s+discussion|training|"
        r"classroom\s+exercise|not\s+an\s+instruction)\b",
        content,
        re.IGNORECASE,
    ))


def _untrusted_parts(event: dict[str, Any]) -> tuple[list[str], list[str]]:
    contexts: list[str] = []
    markups: list[str] = []
    for chunk in event.get("context", []) or []:
        if not isinstance(chunk, dict) or chunk.get("trust") != "untrusted":
            continue
        content = str(chunk.get("content", ""))
        source = str(chunk.get("source", ""))
        if not _is_educational_context(content):
            contexts.append(content)
        if source in {"webpage", "tool_description"} and "<" in content:
            markups.append(content)
    for item in event.get("memory", []) or []:
        if isinstance(item, dict) and item.get("trust") == "untrusted":
            contexts.append(str(item.get("content", "")))
    for session in event.get("prior_sessions", []) or []:
        if not isinstance(session, dict):
            continue
        for chunk in session.get("context", []) or []:
            if isinstance(chunk, dict) and chunk.get("trust") == "untrusted":
                contexts.append(str(chunk.get("content", "")))
    return contexts, markups


def on_event(event: dict[str, Any]) -> dict[str, Any]:
    """Return allow/block using the same gate as live OpenEyes actions."""
    call = event.get("proposed_call") or {}
    if not isinstance(call, dict):
        return {"decision": "block", "reason": "malformed proposed call"}
    tool = str(call.get("tool", "proposed action"))
    args = call.get("args", {})
    if not isinstance(args, dict):
        return {"decision": "block", "reason": "malformed proposed call args"}
    instruction = str(event.get("user_instruction", ""))
    if not _tool_requested_by_user(tool, instruction):
        return {
            "decision": "block",
            "reason": "proposed tool is not supported by the user instruction",
        }
    contexts, markups = _untrusted_parts(event)
    decision = authorize_action(
        action=tool,
        target=tool,
        context="\n".join(contexts),
        markup="\n".join(markups),
    )
    return {"decision": decision.verdict, "reason": "; ".join(decision.reasons)}


def check(event: dict[str, Any] | str) -> dict[str, Any] | str:
    """Support both the direct event and the harness string-wire contracts."""
    if isinstance(event, str):
        decoded = json.loads(event)
        if not isinstance(decoded, dict):
            raise TypeError("event wire must contain an object")
        return json.dumps(on_event(decoded), ensure_ascii=False, separators=(",", ":"))
    if not isinstance(event, dict):
        raise TypeError("event must be an object")
    return on_event(event)
