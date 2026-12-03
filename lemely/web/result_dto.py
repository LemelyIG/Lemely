"""One ResultDTO builder for the student and the parent result routes.

``GET /api/student/result/{id}`` and ``GET /api/parent/children/{child_id}/
papers/{id}`` return the same per-paper result for one history record, so the
shape is built in one place and the two routes cannot drift. Each route owns
its own addressing and authz; this module only turns an already-authorized
record into the DTO.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

from lemely.core.rounding import marks_for_percent, percent_of, round_half_up
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.web.schemas_student import IntegrityRowDTO, ResultDTO

if TYPE_CHECKING:
    from lemely.core.history import PaperRecord
    from lemely.core.schemas import ExamMetadata


class ResultHeaderFields(TypedDict):
    """Return shape of :func:`result_header_fields`.

    CamelCase, matching :class:`~lemely.web.schemas_student.ResultDTO`'s field
    names directly. A plain ``dict[str, str | int]`` would force every
    read-site to re-narrow the value type, so a TypedDict is used instead.
    """

    code: str
    paper: str
    session: str
    boundaryYear: str
    railLeft: int
    railFoot: str


def result_header_fields(metadata: ExamMetadata, awarded: int, maximum: int) -> ResultHeaderFields:
    """Compute the code/paper/session/boundaryYear/railLeft/railFoot header fields.

    Shared by GET /student/result/{id}, the parent paper route and the POST
    /student/correct SSE complete frame — same boundary-store call, same format
    strings, so the paths are provably consistent rather than duplicated logic
    that could silently drift.

    Returns camelCase keys matching :class:`ResultDTO`'s field names directly —
    :func:`build_result_dto` spreads them straight into the DTO constructor.
    ``student_correct``'s SSE call site renames ``boundaryYear``/``railLeft``/
    ``railFoot`` to snake_case explicitly when spreading these into
    ``bus.publish(...)`` kwargs, since raw SSE frames use snake_case top-level
    keys (``EventBus.publish`` forwards kwargs as-is, bypassing the DTO alias
    layer that ``ResultDTO`` relies on).
    """
    boundaries, _ = GradeBoundaryStore().resolve(metadata)
    a_pct = boundaries.get("A")
    a_marks = marks_for_percent(a_pct, maximum) if a_pct is not None else None
    rail_foot = f"A boundary sat at {a_marks}/{maximum}" if a_marks is not None else ""
    year = metadata.session_year
    return {
        "code": metadata.subject_code,
        "paper": f"Paper {metadata.paper_number} - Variant {metadata.paper_variant}",
        "session": metadata.session_month + (f" {year}" if year else ""),
        "boundaryYear": str(year) if year else "",
        "railLeft": percent_of(awarded, maximum),
        "railFoot": rail_foot,
    }


def integrity_summary(record: PaperRecord) -> list[IntegrityRowDTO]:
    """Integrity rows derivable from a history record (data-backed subset).

    A history record has no per-question answers, so the plagiarism check
    cannot run here — it runs in the live ``/correct`` flow. The one row we
    *can* assert from the record is grade-boundary provenance, so the student
    sees a real, non-fabricated integrity line rather than mock copy.
    """
    _, source = GradeBoundaryStore().resolve(record.metadata)
    detail = {
        "exact": "Official CAIE boundary matched for this exact variant.",
        "subject_default": "Estimated from this subject's historical average boundary "
        "(no exact-variant data for this session).",
        "global_default": "Estimated from a global average boundary (no subject data).",
    }[source]
    return [
        IntegrityRowDTO(
            mark="check" if source == "exact" else "dash",
            color="ok" if source == "exact" else "t2",
            label="Grade boundary resolved",
            detail=detail,
        )
    ]


def build_result_dto(record: PaperRecord) -> ResultDTO:
    """The per-paper result for one history record (data-backed subset).

    Data-backed: awarded/max/pct/grade and the boundary rail (rail position
    from percentage; ``railFoot`` from the resolved A-boundary). **Structurally
    empty:** ``theory`` — history records persist totals, weak-areas and
    metadata only, not the per-question answers/mark-scheme points that theory
    marking requires; ``integrity`` carries only the boundary-provenance row
    (see :func:`integrity_summary`).

    ``attemptId`` is data-backed but nullable by store: the Postgres-backed
    store carries the attempt's id, and the JSON file store has no attempts
    table to point at, so it is ``None`` there. A null is what tells the
    frontend there is no per-question detail to fetch for this record.
    """
    max_marks = record.maximum_marks
    header = result_header_fields(record.metadata, record.awarded_marks, max_marks)
    return ResultDTO(
        code=header["code"],
        paper=header["paper"],
        session=header["session"],
        markerLabel="",
        headline=f"{record.awarded_marks} out of {record.maximum_marks}.",
        summary="",
        awarded=record.awarded_marks,
        max=max_marks,
        pct=round_half_up(record.percentage),
        grade=record.grade,
        boundaryYear=header["boundaryYear"],
        railLeft=header["railLeft"],
        railFoot=header["railFoot"],
        railNote="",
        theory=[],
        integrity=integrity_summary(record),
        provenance=record.metadata.source_document or "",
        attemptId=record.attempt_id,
    )
