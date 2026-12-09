"""Grade boundaries: component and option thresholds (D7 keys)."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING, ClassVar, Literal

from lemely.db.models.enums import ExamBoard, SessionMonth
from lemely.db.models.thresholds import ComponentThreshold, OptionThreshold
from lemely.db.pearson_paper import is_pearson_subject
from lemely.reference_admin.datasets._table import Finding, Kind, Payload, TableDataset
from lemely.reference_admin.urls import https_host, on_domain

if TYPE_CHECKING:
    import enum
    from collections.abc import Mapping

    import sqlalchemy as sa
    from sqlalchemy.orm import Session

    from lemely.reference_admin.types import RowState

Board = Literal["caie", "edexcel", "oxford_aqa"]
Month = Literal["may_june", "oct_nov", "feb_mar", "specimen"]
#: Pearson's January series (migration 0081). Only boundaries and exam dates take it, and only
#: for Edexcel (:func:`january_findings`); mark schemes and corpus files keep :data:`Month`.
BoundaryMonth = Literal["may_june", "oct_nov", "feb_mar", "specimen", "january"]

#: Best first. "U" is the absence of a grade, never a threshold.
GRADES = ("A*", "A", "B", "C", "D", "E", "F", "G")
#: The ciegt mirror: its numbers were never checked against Cambridge's PDF.
UNVERIFIED_HOST = "ciegt.pooruli.com"


class ComponentPayload(Payload):  # type: ignore[explicit-any]  # pydantic plugin
    kind: Literal["component"]
    board: Board
    subject_code: str
    session_month: BoundaryMonth
    session_year: int
    paper_number: int
    paper_variant: int
    max_mark: int
    thresholds: dict[str, int]
    verified: bool
    source_url: str


class OptionPayload(Payload):  # type: ignore[explicit-any]  # pydantic plugin
    kind: Literal["option"]
    board: Board
    subject_code: str
    session_month: BoundaryMonth
    session_year: int
    option_code: str
    component_numbers: list[int]
    max_mark_after_weighting: int | None
    thresholds: dict[str, int]
    parse_incomplete: bool
    source_url: str


def threshold_findings(
    thresholds: Mapping[str, int], ceiling: int | None, *, allow_a_star: bool
) -> list[Finding]:
    """Every mark in ``1..ceiling``; a better grade never needs fewer marks."""
    if not thresholds:
        return [Finding("thresholds", "at least one grade is required")]
    findings = []
    unknown = sorted(set(thresholds) - set(GRADES))
    if unknown:
        findings.append(Finding("thresholds", f"unknown grades: {', '.join(unknown)}"))
    if not allow_a_star and "A*" in thresholds:
        findings.append(Finding("thresholds", "a component threshold has no A*"))
    for grade, mark in thresholds.items():
        if mark < 1 or (ceiling is not None and mark > ceiling):
            limit = f"1..{ceiling}" if ceiling is not None else "at least 1"
            findings.append(Finding("thresholds", f"{grade} is {mark}; must be {limit}"))
    ordered = [(g, thresholds[g]) for g in GRADES if g in thresholds]
    for (better, high), (worse, low) in pairwise(ordered):
        if high < low:
            findings.append(Finding("thresholds", f"{better} ({high}) is below {worse} ({low})"))
        elif high == low:
            findings.append(
                Finding("thresholds", f"{better} and {worse} share {high} marks", "warning")
            )
    return findings


def is_pearson_row(board: Board, subject_code: str) -> bool:
    """An Edexcel row for one of Pearson's subjects: the board column alone proves nothing."""
    return board == "edexcel" and is_pearson_subject(subject_code)


def january_findings(board: Board, subject_code: str, month: BoundaryMonth) -> list[Finding]:
    """Only Pearson's Edexcel subjects sit a January series; no other row may name one."""
    if month == "january" and not is_pearson_row(board, subject_code):
        return [Finding("sessionMonth", "only Edexcel sits a January series")]
    return []


def source_findings(source_url: str, *, verified: bool) -> list[Finding]:
    host = https_host(source_url)
    if host is None:
        return [Finding("sourceUrl", "the source must be an https URL with a plain host name")]
    if verified and on_domain(host, UNVERIFIED_HOST):
        return [Finding("verified", f"a row sourced from {UNVERIFIED_HOST} is never verified")]
    return []


class ComponentKind(Kind):
    name = "component"
    table: ClassVar[sa.Table] = ComponentThreshold.__table__  # type: ignore[assignment]
    model = ComponentPayload
    key_fields = (
        "kind",
        "board",
        "subjectCode",
        "sessionMonth",
        "sessionYear",
        "paperNumber",
        "paperVariant",
    )
    enums: ClassVar[Mapping[str, type[enum.Enum]]] = {
        "board": ExamBoard,
        "session_month": SessionMonth,
    }

    def rules(self, session: Session, model: Payload, before: RowState | None) -> list[Finding]:
        assert isinstance(model, ComponentPayload)  # noqa: S101 -- this kind's model
        findings = []
        if model.max_mark < 1:
            findings.append(Finding("maxMark", "max mark must be positive"))
        # Cambridge's component tables have no A*; a Pearson Higher paper reaches it.
        findings += threshold_findings(
            model.thresholds,
            max(model.max_mark, 1),
            allow_a_star=is_pearson_row(model.board, model.subject_code),
        )
        findings += january_findings(model.board, model.subject_code, model.session_month)
        return findings + source_findings(model.source_url, verified=model.verified)


class OptionKind(Kind):
    name = "option"
    table: ClassVar[sa.Table] = OptionThreshold.__table__  # type: ignore[assignment]
    model = OptionPayload
    key_fields = ("kind", "board", "subjectCode", "sessionMonth", "sessionYear", "optionCode")
    enums: ClassVar[Mapping[str, type[enum.Enum]]] = {
        "board": ExamBoard,
        "session_month": SessionMonth,
    }

    def rules(self, session: Session, model: Payload, before: RowState | None) -> list[Finding]:
        assert isinstance(model, OptionPayload)  # noqa: S101 -- this kind's model
        findings = []
        if not model.component_numbers:
            findings.append(Finding("componentNumbers", "an option names its components"))
        ceiling = model.max_mark_after_weighting
        if ceiling is not None and ceiling < 1:
            findings.append(Finding("maxMarkAfterWeighting", "must be positive when known"))
            ceiling = None
        findings += threshold_findings(model.thresholds, ceiling, allow_a_star=True)
        findings += january_findings(model.board, model.subject_code, model.session_month)
        return findings + source_findings(model.source_url, verified=False)


DATASET = TableDataset("grade_boundaries", "Grade boundaries", [ComponentKind(), OptionKind()])
