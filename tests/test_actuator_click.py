"""Safety contract for the cross-platform click facade."""
from __future__ import annotations

import pytest

from openeyes.core import actuator


def test_guarded_click_does_not_retry_after_type_error(monkeypatch):
    calls = []

    class Backend:
        @staticmethod
        def click_xy(*_args, **_kwargs):
            calls.append("attempt")
            raise TypeError("backend failed after entering click path")

    monkeypatch.setattr(actuator, "_backend", lambda: Backend)

    with pytest.raises(TypeError, match="entering click path"):
        actuator.click_xy(10, 20, before_press=lambda: True)

    assert calls == ["attempt"]


def test_legacy_click_fallback_still_supports_old_backends(monkeypatch):
    calls = []

    class Backend:
        @staticmethod
        def click_xy(x, y, button="left", double=False):
            calls.append((x, y, button, double))

    monkeypatch.setattr(actuator, "_backend", lambda: Backend)

    assert actuator.click_xy(10, 20, button="right", double=True) is None
    assert calls == [(10, 20, "right", True)]
