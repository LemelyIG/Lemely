"""Pearson codes and the January label accepted by the shared exam-metadata models (L9a).

Cambridge's four-digit codes and its four session labels keep their values and order.
Pure unit tests: no database.
"""

from __future__ import annotations

from typing import get_args

import pytest
from pydantic import ValidationError

from lemely.core.exam_codes import (
    EXAM_SUBJECT_CODE_RE,
    PEARSON_SUBJECT_CODES,
    SessionMonthLabel,
)
from lemely.core.question_papers import QuestionPaperMetadata
from lemely.core.schemas import ExamMetadata, SubjectResult
from lemely.db.models.enums import (
    SESSION_MONTH_CHOICES,
    SESSION_MONTH_LABELS,
    ExamBoard,
    SessionMonth,
    session_month_choices,
)
from lemely.io.metadata import parse_caie_filename_metadata
from lemely.web.schemas_marking import SessionMonthLiteral

_PEARSON = ["4MA1", "4WM"]
_CAMBRIDGE = ["0580", "0610", "0625", "5070", "9709", "0606"]
_NOT_CODES = [
    "",
    "4MA",
    "4MA2",
    "4ma1",
    "4WM1",
    "4WMA",
    "4XMA",
    "4XMA1",
    "4XMAF",
    "4XMAH",
    "4MA1 ",
    " 4MA1",
    "4MA1\n",
    "ABCD",
    "058",
    "05800",
    "0580x",
]

# --- the one list of codes ------------------------------------------------------------


def test_the_pearson_codes_are_exactly_these() -> None:
    assert sorted(PEARSON_SUBJECT_CODES) == ["4MA1", "4WM"]


@pytest.mark.parametrize("code", _PEARSON + _CAMBRIDGE)
def test_the_code_pattern_accepts_cambridge_digits_and_exactly_the_pearson_codes(
    code: str,
) -> None:
    assert EXAM_SUBJECT_CODE_RE.fullmatch(code)


@pytest.mark.parametrize("code", _NOT_CODES)
def test_the_code_pattern_refuses_anything_else(code: str) -> None:
    assert not EXAM_SUBJECT_CODE_RE.fullmatch(code)


# --- ExamMetadata ------------------------------------------------------------------------


def _meta(**kw: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "subject_code": "0580",
        "paper_number": 1,
        "paper_variant": 2,
        "session_month": "May/June",
        "session_year": 2023,
    }
    fields.update(kw)
    return fields


@pytest.mark.parametrize("code", _PEARSON)
def test_exam_metadata_accepts_a_pearson_code_with_a_january_session(code: str) -> None:
    meta = ExamMetadata(**_meta(subject_code=code, session_month="January", session_year=2019))  # type: ignore[arg-type]
    assert (meta.subject_code, meta.session_month) == (code, "January")


@pytest.mark.parametrize("code", _CAMBRIDGE)
def test_exam_metadata_still_accepts_cambridge_codes(code: str) -> None:
    assert ExamMetadata(**_meta(subject_code=code)).subject_code == code  # type: ignore[arg-type]


@pytest.mark.parametrize("code", ["4MA2", "4ma1", "4WM1", "ABCD", "058", "4MA1\n"])
def test_exam_metadata_refuses_a_code_that_is_neither(code: str) -> None:
    with pytest.raises(ValidationError, match="subject_code"):
        ExamMetadata(**_meta(subject_code=code))  # type: ignore[arg-type]


@pytest.mark.parametrize("label", ["january", "Jan", "JANUARY", "June"])
def test_exam_metadata_refuses_a_session_label_that_is_not_one_of_ours(label: str) -> None:
    with pytest.raises(ValidationError):
        ExamMetadata(**_meta(session_month=label))  # type: ignore[arg-type]


def test_subject_result_and_question_paper_metadata_take_the_same_codes() -> None:
    for code in _PEARSON:
        assert SubjectResult.validate_subject_code(code) == code
        paper = QuestionPaperMetadata(
            subject_code=code,
            paper_number=1,
            paper_variant=2,
            session_month="January",
            session_year=2019,
            is_mcq=False,
        )
        assert paper.subject_code == code
    for bad in ("4MA2", "ABCD"):
        with pytest.raises(ValueError, match="subject_code"):
            SubjectResult.validate_subject_code(bad)


# --- the session label --------------------------------------------------------------------


def test_the_label_type_keeps_the_cambridge_labels_in_order_and_adds_january() -> None:
    assert get_args(SessionMonthLabel) == ("May/June", "Oct/Nov", "Feb/Mar", "Specimen", "January")
    assert get_args(SessionMonthLiteral) == get_args(SessionMonthLabel)


def test_every_session_month_has_a_label_and_january_reads_as_january() -> None:
    assert set(SESSION_MONTH_LABELS) == set(SessionMonth)
    assert SESSION_MONTH_LABELS[SessionMonth.january] == "January"
    assert list(SESSION_MONTH_LABELS.items())[:4] == [
        (SessionMonth.may_june, "May/June"),
        (SessionMonth.oct_nov, "Oct/Nov"),
        (SessionMonth.feb_mar, "Feb/Mar"),
        (SessionMonth.specimen, "Specimen"),
    ]


_CAMBRIDGE_CHOICES = [
    SessionMonth.may_june,
    SessionMonth.oct_nov,
    SessionMonth.feb_mar,
    SessionMonth.specimen,
]


def test_a_cambridge_subject_offers_its_four_months_and_never_january() -> None:
    assert list(session_month_choices(ExamBoard.caie)) == _CAMBRIDGE_CHOICES
    assert list(SESSION_MONTH_CHOICES) == _CAMBRIDGE_CHOICES
    assert SessionMonth.january not in session_month_choices(ExamBoard.caie)


def test_a_pearson_subject_also_offers_january_after_the_cambridge_four() -> None:
    """Jan 2019-2023 4MA1 papers exist, so a student must be able to pick that sitting by hand."""
    assert list(session_month_choices(ExamBoard.edexcel)) == [
        *_CAMBRIDGE_CHOICES,
        SessionMonth.january,
    ]


def test_any_other_board_gets_the_cambridge_four() -> None:
    assert list(session_month_choices(ExamBoard.oxford_aqa)) == _CAMBRIDGE_CHOICES


def test_a_cambridge_filename_still_reads_with_the_same_label() -> None:
    meta = parse_caie_filename_metadata("0625_s23_ms_42.pdf")
    assert (meta.session_month, meta.session_year) == ("May/June", 2023)


def test_a_january_result_page_has_a_session_label() -> None:
    """``_SHORT_MONTH[...]`` raised ``KeyError`` for a month it did not list."""
    from lemely.web.routers.paper_result import _SHORT_MONTH

    assert set(_SHORT_MONTH) == set(SessionMonth)
    assert _SHORT_MONTH[SessionMonth.january] == "Jan"
    assert _SHORT_MONTH[SessionMonth.may_june] == "May/Jun"


def test_the_schema_a_model_is_sent_still_names_only_the_cambridge_months() -> None:
    """Validation takes January; the pinned scan-path schema does not change until L9b does."""
    schema = ExamMetadata.model_json_schema()
    assert schema["properties"]["session_month"]["enum"] == [
        "May/June",
        "Oct/Nov",
        "Feb/Mar",
        "Specimen",
    ]
    assert ExamMetadata(**_meta(subject_code="4MA1", session_month="January")).session_month == (  # type: ignore[arg-type]
        "January"
    )
