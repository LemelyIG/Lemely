"""The threshold source rules shared by the ingest script and the automation (Task 5)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lemely.db.models.enums import SessionMonth
from lemely.io import ciegt
from lemely.io.ciegt import ComponentRow, rows_from_payload
from lemely.io.threshold_pdf import ParsedComponent, ParsedOption
from lemely.reference_admin.datasets.boundaries import ComponentPayload, OptionPayload
from lemely.reference_admin.sources import thresholds as sources
from lemely.reference_admin.sources.thresholds import (
    DroppedGrade,
    UnverifiedReason,
    UnverifiedRow,
    plan_session,
)
from lemely.reference_admin.types import JsonDict

FIXTURE = Path(__file__).parent / "fixtures" / "ciegt_0625.json"
PDF = "https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/0580_s24_gt.pdf"


def row(**overrides: object) -> ComponentRow:
    values: dict[str, object] = {
        "subject_code": "0580",
        "session_month": SessionMonth.may_june,
        "session_year": 2024,
        "paper_number": 2,
        "paper_variant": 2,
        "max_mark": 100,
        "thresholds": {"A": 70, "B": 55, "F": 0},
        "source_url": PDF,
    }
    values.update(overrides)
    return ComponentRow(**values)  # type: ignore[arg-type]


def test_fetch_rows_uses_the_injected_fetch() -> None:
    body = FIXTURE.read_bytes()
    asked: list[str] = []

    def fetch(url: str) -> bytes:
        asked.append(url)
        return body

    rows = ciegt.fetch_rows("0625", fetch=fetch)
    assert asked == ["https://ciegt.pooruli.com/igcse/0625/__data.json"]
    assert rows == rows_from_payload(json.loads(body), "0625")


def test_script_uses_the_shared_verify_row() -> None:
    from scripts import ingest_thresholds

    assert ingest_thresholds.verify_row is sources.verify_row


def test_verified_component_cites_the_document_and_takes_its_values() -> None:
    parsed: tuple[list[ParsedComponent], list[ParsedOption]] = (
        [ParsedComponent(paper_number=2, paper_variant=2, max_mark=96, thresholds={"A": 71})],
        [],
    )
    [candidate] = plan_session("0580", [row()], parsed).drafts
    change = candidate.change
    assert (change.dataset, change.op) == ("grade_boundaries", "upsert")
    assert change.key == {
        "kind": "component",
        "board": "caie",
        "subjectCode": "0580",
        "sessionMonth": "may_june",
        "sessionYear": 2024,
        "paperNumber": 2,
        "paperVariant": 2,
    }
    assert change.payload is not None
    assert change.payload["thresholds"] == {"A": 71}
    assert change.payload["maxMark"] == 96
    assert change.payload["verified"] is True
    assert change.payload["sourceUrl"] == candidate.source_url == PDF
    ComponentPayload.model_validate(change.payload)


def test_without_a_document_the_row_is_unverified_and_cites_ciegt() -> None:
    [candidate] = plan_session("0580", [row()], None).drafts
    payload = candidate.change.payload
    assert payload is not None
    assert payload["verified"] is False
    assert payload["thresholds"] == {"A": 70, "B": 55}
    assert payload["maxMark"] == 100
    assert candidate.source_url == payload["sourceUrl"] == "https://ciegt.pooruli.com/igcse/0580"


def test_options_cite_the_document_with_parse_incomplete() -> None:
    option = ParsedOption(
        option_code="BX",
        component_numbers=[2, 4],
        max_mark_after_weighting=200,
        thresholds={"A*": 160},
        parse_incomplete=True,
    )
    candidates = plan_session("0580", [row()], ([], [option])).drafts
    component, opt = candidates
    assert component.change.payload is not None
    assert component.change.payload["verified"] is False
    assert opt.change.key == {
        "kind": "option",
        "board": "caie",
        "subjectCode": "0580",
        "sessionMonth": "may_june",
        "sessionYear": 2024,
        "optionCode": "BX",
    }
    assert opt.change.payload is not None
    assert opt.change.payload["parseIncomplete"] is True
    assert (
        opt.source_url
        == opt.change.payload["sourceUrl"]
        == ciegt.gt_pdf_url("0580", SessionMonth.may_june, 2024)
    )
    OptionPayload.model_validate(opt.change.payload)


def test_rows_from_two_sessions_are_refused() -> None:
    with pytest.raises(ValueError, match="one session"):
        plan_session("0580", [row(), row(session_year=2023)], None)


def test_rows_of_another_subject_are_refused() -> None:
    with pytest.raises(ValueError, match="one session"):
        plan_session("0606", [row()], None)


COMPONENT_KEY: JsonDict = {
    "kind": "component",
    "board": "caie",
    "subjectCode": "0580",
    "sessionMonth": "may_june",
    "sessionYear": 2024,
    "paperNumber": 2,
    "paperVariant": 2,
}


def component(**overrides: object) -> ParsedComponent:
    values: dict[str, object] = {
        "paper_number": 2,
        "paper_variant": 2,
        "max_mark": 100,
        "thresholds": {"A": 71},
    }
    values.update(overrides)
    return ParsedComponent(**values)  # type: ignore[arg-type]


def test_grades_the_document_does_not_publish_are_listed_as_dropped() -> None:
    plan = plan_session("0580", [row()], ([component()], []))
    assert plan.dropped == [
        DroppedGrade(COMPONENT_KEY, "B", 55, "not_in_document"),
        DroppedGrade(COMPONENT_KEY, "F", 0, "not_in_document"),
    ]
    assert plan.unverified == []


def test_unverified_zero_grade_is_listed_as_dropped() -> None:
    plan = plan_session("0580", [row()], None)
    assert plan.dropped == [DroppedGrade(COMPONENT_KEY, "F", 0, "not_above_zero")]


@pytest.mark.parametrize(
    ("parsed", "reason"),
    [
        (None, "no_document"),
        (([], []), "document_unreadable"),
        (([component(paper_variant=3)], []), "not_in_document"),
        (([component(thresholds={})], []), "unreliable_parse"),
        (([component(has_unrecognised_cell=True)], []), "unreliable_parse"),
    ],
)
def test_each_unverified_row_says_why(
    parsed: tuple[list[ParsedComponent], list[ParsedOption]] | None, reason: UnverifiedReason
) -> None:
    plan = plan_session("0580", [row()], parsed)
    assert plan.unverified == [UnverifiedRow(COMPONENT_KEY, reason)]
    [draft] = plan.drafts
    assert draft.change.payload is not None
    assert draft.change.payload["verified"] is False
