"""Grade-threshold rules shared by the ingest script and the thresholds automation.

Moved out of ``scripts/ingest_thresholds.py`` (A12): which ciegt values survive
the official document, and the drafts one session's rows become.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import structlog

from lemely.io.ciegt import ComponentRow, ciegt_page_url, gt_pdf_url
from lemely.reference_admin.automations.types import Candidate
from lemely.reference_admin.types import Change

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pydantic import JsonValue

    from lemely.db.models.enums import SessionMonth
    from lemely.io.threshold_pdf import ParsedComponent, ParsedOption
    from lemely.reference_admin.types import DatasetId, JsonDict

logger = structlog.get_logger(__name__)

DATASET: DatasetId = "grade_boundaries"

#: Why a row stayed unverified: no document for the session, a document with
#: no readable component, one silent on this component, or one whose reading
#: of it is empty or has an unrecognised cell.
UnverifiedReason = Literal[
    "no_document", "document_unreadable", "not_in_document", "unreliable_parse"
]
#: Why a ciegt grade is not in the draft: a verified row keeps only grades the
#: document publishes; any row drops thresholds at or below zero marks.
DropReason = Literal["not_in_document", "not_above_zero"]


@dataclass(frozen=True)
class DroppedGrade:
    key: JsonDict
    grade: str
    value: int
    reason: DropReason


@dataclass(frozen=True)
class UnverifiedRow:
    key: JsonDict
    reason: UnverifiedReason


@dataclass(frozen=True)
class SessionPlan:
    """One subject-session's drafts, and what a person should see listed."""

    drafts: list[Candidate]
    dropped: list[DroppedGrade]
    unverified: list[UnverifiedRow]


def verify_row(
    row: ComponentRow, parsed: list[ParsedComponent] | None
) -> tuple[dict[str, int], bool, int]:
    """Return ``(thresholds, verified, max_mark)`` for one ciegt row.

    With a document that both names this component and parsed it reliably:
    keep only grades it publishes, taking the document's value wherever the
    two differ, and take the document's ``max_mark`` too. Every percentage
    divides by ``max_mark`` (:func:`lemely.io.grade_boundaries._percentages`),
    so it is exactly as much a claim about "what Cambridge published" as any
    grade threshold is -- a verified row that kept ciegt's ``max_mark`` would
    cite Cambridge for a number Cambridge was never checked against.

    Without a document (missing PDF, or a pre-2014 watermark that defeats text
    extraction), or with one that says nothing about this specific component:
    drop only thresholds at or below zero raw marks, which is not a boundary
    any document publishes, keep ciegt's own ``max_mark``, and mark the row
    unverified.

    A document that *does* name this component but could not be reliably
    parsed -- its thresholds came out empty, or at least one grade cell was an
    unrecognised glyph rather than a real value or a recognised
    not-applicable marker -- is treated the same way: unverified, not
    verified. An empty or partially-garbled parse stored as verified is worse
    than no parse at all, because it is invisible: a dropped "A" cell would
    silently cap every Extended candidate at B while still claiming Cambridge
    as its source.

    The rule for which grades survive a verified row is deliberately "does the
    official document publish this grade", never "does this number look
    derived". Cambridge's own 2012 document states that G is set as many marks
    below the F threshold as the E threshold is above it -- Cambridge derives
    G by formula itself, so a formulaic-looking value is not evidence of
    fabrication. Only the document's own silence on a grade is.
    """
    thresholds, max_mark, reason = _verify(row, parsed)
    return thresholds, reason is None, max_mark


def _verify(
    row: ComponentRow, parsed: list[ParsedComponent] | None
) -> tuple[dict[str, int], int, UnverifiedReason | None]:
    """:func:`verify_row`'s answer, with why the row is unverified (``None``: verified)."""
    if parsed is None:
        return {g: v for g, v in row.thresholds.items() if v > 0}, row.max_mark, "no_document"

    official = next(
        (
            c
            for c in parsed
            if (c.paper_number, c.paper_variant) == (row.paper_number, row.paper_variant)
        ),
        None,
    )
    if official is None:
        # The document was readable but says nothing about this component.
        # Keeping the row unverified is honest; deleting it would lose coverage
        # over a parsing gap.
        return {g: v for g, v in row.thresholds.items() if v > 0}, row.max_mark, "not_in_document"

    if not official.thresholds or official.has_unrecognised_cell:
        logger.warning(
            "threshold.verify.unreliable_parse",
            paper_number=row.paper_number,
            paper_variant=row.paper_variant,
            empty=not official.thresholds,
            has_unrecognised_cell=official.has_unrecognised_cell,
        )
        return {g: v for g, v in row.thresholds.items() if v > 0}, row.max_mark, "unreliable_parse"

    if official.max_mark != row.max_mark:
        logger.warning(
            "threshold.verify.max_mark_mismatch",
            paper_number=row.paper_number,
            paper_variant=row.paper_variant,
            document_max_mark=official.max_mark,
            ciegt_max_mark=row.max_mark,
        )

    return dict(official.thresholds), official.max_mark, None


def boundary_key(
    kind: str, subject_code: str, month: SessionMonth, year: int, **rest: JsonValue
) -> JsonDict:
    """The console's key of one boundary row (D7)."""
    return {
        "kind": kind,
        "board": "caie",
        "subjectCode": subject_code,
        "sessionMonth": month.value,
        "sessionYear": year,
        **rest,
    }


def component_key(row: ComponentRow) -> JsonDict:
    return boundary_key(
        "component",
        row.subject_code,
        row.session_month,
        row.session_year,
        paperNumber=row.paper_number,
        paperVariant=row.paper_variant,
    )


def plan_session(
    subject: str,
    rows: Sequence[ComponentRow],
    parsed: tuple[list[ParsedComponent], list[ParsedOption]] | None,
) -> SessionPlan:
    """The drafts one subject-session becomes, by the script's rules.

    ``rows`` are ciegt's rows of that one session; ``parsed`` is
    :func:`~lemely.io.threshold_pdf.parse_threshold_pdf`'s reading of the
    session's official document, ``None`` when there was none. Components
    follow :func:`verify_row`: a verified row cites the document, any other
    the ciegt page its numbers came from. Options come only from the document
    and cite it, ``parse_incomplete`` included. Every ciegt grade left out of
    a draft, and every row left unverified, is listed with its reason.
    """
    sessions = {(r.subject_code, r.session_month, r.session_year) for r in rows}
    if len(sessions) != 1 or next(iter(sessions))[0] != subject:
        raise ValueError(f"plan_session needs rows of one session of {subject}")
    _, month, year = next(iter(sessions))
    components, options = parsed or ([], [])
    pdf_url = gt_pdf_url(subject, month, year)

    plan = SessionPlan(drafts=[], dropped=[], unverified=[])
    for row in rows:
        thresholds, max_mark, reason = _verify(row, components or None)
        if reason == "no_document" and parsed is not None:
            reason = "document_unreadable"
        verified = reason is None
        source_url = row.source_url if verified else ciegt_page_url(subject)
        key = component_key(row)
        if reason is not None:
            plan.unverified.append(UnverifiedRow(key, reason))
        plan.dropped.extend(
            DroppedGrade(key, grade, value, "not_in_document" if verified else "not_above_zero")
            for grade, value in row.thresholds.items()
            if grade not in thresholds
        )
        payload: JsonDict = {
            **key,
            "maxMark": max_mark,
            "thresholds": dict(thresholds),
            "verified": verified,
            "sourceUrl": source_url,
        }
        plan.drafts.append(Candidate(Change(DATASET, key, "upsert", payload), source_url))
    for option in options:
        key = boundary_key("option", subject, month, year, optionCode=option.option_code)
        payload = {
            **key,
            "componentNumbers": list(option.component_numbers),
            "maxMarkAfterWeighting": option.max_mark_after_weighting,
            "thresholds": dict(option.thresholds),
            "parseIncomplete": option.parse_incomplete,
            "sourceUrl": pdf_url,
        }
        plan.drafts.append(Candidate(Change(DATASET, key, "upsert", payload), pdf_url))
    return plan
