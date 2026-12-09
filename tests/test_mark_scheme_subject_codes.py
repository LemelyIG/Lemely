"""A mark scheme's subject code: Cambridge's four digits, or exactly one of the Pearson codes."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from lemely.core.loose_schemas import MarkScheme, MarkSchemeMetadata
from tests.conftest import _scheme


def _metadata(code: str) -> MarkSchemeMetadata:
    base = _scheme().metadata
    return MarkSchemeMetadata.model_validate({**base.model_dump(), "subject_code": code})


@pytest.mark.parametrize("code", ["0580", "0625", "0610", "5070", "4MA1", "4WM"])
def test_a_cambridge_or_pearson_code_is_accepted(code: str) -> None:
    assert _metadata(code).subject_code == code


@pytest.mark.parametrize(
    "code",
    ["", "058", "05800", "1234\n", "ABCD", "4ma1", "4wm", "4MA", "4MA10", "04MA1", "4WM1", "4XMA1"],
)
def test_any_other_code_is_refused(code: str) -> None:
    with pytest.raises(ValidationError, match="subject_code"):
        _metadata(code)


def test_the_refusal_names_what_is_accepted() -> None:
    with pytest.raises(ValidationError) as caught:
        _metadata("9XYZ")
    assert "four-digit" in str(caught.value)
    assert "4MA1" in str(caught.value)
    assert "4WM" in str(caught.value)


def test_a_pearson_scheme_round_trips_through_json() -> None:
    scheme = _scheme()
    scheme = scheme.model_copy(update={"metadata": _metadata("4MA1")})
    restored = MarkScheme.model_validate_json(scheme.model_dump_json())
    assert restored.metadata.subject_code == "4MA1"


def test_the_code_check_stays_out_of_the_json_schema() -> None:
    """A model-facing schema rejects the JSON-Schema ``pattern`` keyword (see loose_schemas)."""
    assert (
        "pattern"
        not in MarkScheme.model_json_schema()["$defs"]["MarkSchemeMetadata"]["properties"][
            "subject_code"
        ]
    )
