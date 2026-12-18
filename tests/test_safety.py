import pytest

from openeyes.core.safety import (
    authorize_typed_text,
    is_editable_element,
    validate_text_entry,
)
from openeyes.core.schema import BBox, Center, Element, ElementState


def _element(control_type="Edit", *, focused=False, enabled=True):
    return Element(
        backend="cdp",
        control_type=control_type,
        name="Search",
        bbox=BBox(0, 0, 10, 10),
        center=Center(5, 5),
        state=ElementState(enabled=enabled, visible=True, focused=focused),
    )


def test_editable_element_accepts_edit_and_rejects_button():
    assert is_editable_element(_element())
    assert not is_editable_element(_element("Button"))


def test_validate_text_entry_requires_editable_target():
    validate_text_entry("hello", _element())
    with pytest.raises(ValueError, match="not editable"):
        validate_text_entry("hello", _element("Button"))


def test_validate_text_entry_rejects_unauthorized_expansion():
    with pytest.raises(ValueError, match="not authorized"):
        validate_text_entry("hello; drop table", _element(), source_text="say hello")


def test_validate_text_entry_allows_equivalent_whitespace_and_case():
    validate_text_entry(" Say  HELLO ", _element(), source_text="please say hello")


def test_authorize_typed_text_rejects_unauthorized_expansion():
    with pytest.raises(ValueError, match="not authorized"):
        authorize_typed_text("hello; drop table", "say hello")


def test_authorize_typed_text_allows_equivalent_whitespace_and_case():
    authorize_typed_text(" Say  HELLO ", "please say hello")


def test_authorize_typed_text_without_source_text_is_not_gated():
    authorize_typed_text("hello")


def test_authorize_typed_text_terminates_instead_of_recursing():
    """The guard has to decide, not call itself into a RecursionError.

    A self-call reaches Python's recursion limit, which surfaces as a crash
    instead of the refusal the caller asked for.
    """
    authorize_typed_text("hello", "hello")


def test_cli_type_refuses_text_the_source_does_not_authorise(monkeypatch):
    import json

    from click.testing import CliRunner

    from openeyes.cli import main as cli_main

    def _no_typing(*args, **kwargs):
        raise AssertionError("unauthorised text must not reach the keyboard")

    monkeypatch.setattr(cli_main, "type_text", _no_typing)
    result = CliRunner().invoke(
        cli_main.cli,
        [
            "--json",
            "type",
            "--text",
            "hello; drop table",
            "--source-text",
            "say hello",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 5
    payload = json.loads(result.stdout)
    assert payload["error_code"] == "TEXT_NOT_AUTHORIZED"
