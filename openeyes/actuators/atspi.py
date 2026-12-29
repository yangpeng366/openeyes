"""Focused text input through the Linux AT-SPI editable-text interface."""
from __future__ import annotations

import time


def _pyatspi():
    from openeyes.backends.atspi import _pyatspi
    return _pyatspi()


def type_text(text: str, interval: float = 0.0) -> None:
    """Insert literal text at the focused accessible text caret."""
    if not text:
        return
    pyatspi = _pyatspi()
    pending = [pyatspi.Registry.getDesktop(0)]
    while pending:
        node = pending.pop()
        try:
            focused = node.getState().contains(pyatspi.STATE_FOCUSED)
        except Exception:
            focused = False
        if focused:
            try:
                editable = node.queryEditableText()
                text_iface = node.queryText()
                caret = max(0, int(text_iface.caretOffset))
            except Exception:
                editable = None
            if editable is not None:
                chunks = [text] if interval <= 0 else list(text)
                offset = caret
                for index, chunk in enumerate(chunks):
                    if not editable.insertText(offset, chunk, len(chunk)):
                        raise ValueError(
                            "the focused AT-SPI text control refused input")
                    offset += len(chunk)
                    if interval > 0 and index + 1 < len(chunks):
                        time.sleep(interval)
                return
        try:
            children = [
                node.getChildAtIndex(i) for i in range(node.childCount)
            ]
        except Exception:
            children = []
        pending.extend(reversed(children))
    raise ValueError("no focused editable AT-SPI text control was found")


def click_xy(*_args, **_kwargs):
    raise NotImplementedError(
        "Linux coordinate clicks are not implemented; use an AT-SPI selector"
    )


def move_to(*_args, **_kwargs):
    raise NotImplementedError("Linux pointer movement is not implemented")


def cursor_pos():
    raise NotImplementedError("Linux cursor position is not implemented")


def send_hotkey(*_args, **_kwargs):
    raise NotImplementedError("Linux hotkeys are not implemented")


def drag(*_args, **_kwargs):
    raise NotImplementedError("Linux drag input is not implemented")


def scroll(*_args, **_kwargs):
    raise NotImplementedError("Linux scrolling is not implemented")
