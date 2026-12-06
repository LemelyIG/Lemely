"""Bulk-upload batches as a browser sees them: each paper's link, the counts, the recent row.

Pure builders over rows the repositories already returned (cover linking, Task 7). Nothing here
reads the database, so every rule can be tested on plain rows.

A paper's *effective* link is the stored one, read at request time against the uploader's
roster: a student who has since left every class of the uploader is no longer shown, nor offered
as a results target, and the paper counts as needing a name. A scanned name never reaches this
module; names come from the roster.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lemely.db.models.enums import UploadStatus
from lemely.db.released_attempt import stored_candidates
from lemely.web.schemas_marking import (
    BatchDTO,
    BatchPaperDTO,
    ClassResultDTO,
    LinkDTO,
    LinkedStudentDTO,
    RecentUploadDTO,
    StudentOptionDTO,
    StudentOptionsDTO,
)
from lemely.web.services.marking_progress import recent_upload_dto, upload_results_link

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping, Sequence

    from lemely.db.teacher_paper_repo import RosterStudent, TeacherPaperRow, UploadGroup
    from lemely.db.upload_batch_repo import BatchRow
    from lemely.web.schemas_marking import LinkStateLiteral

#: Links whose student is shown, and which count as "ready" when the paper is finished.
_LINKED = frozenset({"auto", "confirmed"})
#: Links that wait for the teacher. ``declined`` is the teacher's own call, so it is not here.
NEEDS_NAME = frozenset({"weak", "no_match", "no_name", "read_failed"})


def _still_being_read(row: TeacherPaperRow) -> bool:
    return row.status in (UploadStatus.pending, UploadStatus.processing) and not row.stale


def effective_link(
    row: TeacherPaperRow, roster: Mapping[uuid.UUID, RosterStudent]
) -> LinkDTO | None:
    """The link to show for ``row``, or ``None`` for a paper that is in no batch."""
    if row.batch_id is None:
        return None
    state = row.link_state
    if state is None:
        if row.cover_read_started_at is not None:
            # A failed read was re-opened: persisted apart from grading status, so a paper that
            # is already graded still reads ``reading``. A worker that never finished is lost
            # once the window passes, and the teacher may retry again.
            return LinkDTO(state="read_failed" if row.cover_retry_stale else "reading")
        return LinkDTO(state="reading" if _still_being_read(row) else "no_name")
    if state in _LINKED:
        student = None if row.student_id is None else roster.get(row.student_id)
        if student is None:
            return LinkDTO(state="no_match")
        return LinkDTO(
            state=_state(state),
            student=LinkedStudentDTO(
                studentId=str(student.student_id), displayName=student.display_name
            ),
        )
    return LinkDTO(state=_state(state))


def _state(state: str) -> LinkStateLiteral:
    # The column holds exactly the states of ``LinkStateLiteral``; pydantic checks the value.
    return state  # type: ignore[return-value]


def _is_linked(link: LinkDTO | None) -> bool:
    return link is not None and link.student is not None


def is_not_shown(row: TeacherPaperRow, link: LinkDTO | None, *, batch_released: bool) -> bool:
    """Finished and linked in a released batch, yet the student's copy was never written."""
    return (
        batch_released
        and row.status is UploadStatus.complete
        and _is_linked(link)
        and row.result_attempt_id is None
    )


def batch_paper_dto(
    row: TeacherPaperRow,
    roster: Mapping[uuid.UUID, RosterStudent],
    *,
    batch_released: bool,
    show_link: bool = True,
) -> BatchPaperDTO:
    """One paper of a batch as the uploader sees it."""
    link = effective_link(row, roster) if show_link else None
    stale_run = row.status is UploadStatus.processing and row.stale
    return BatchPaperDTO(
        paperId=str(row.id),
        status="failed" if stale_run else row.status.value,
        link=link,
        released=batch_released and row.result_attempt_id is not None,
        notShown=is_not_shown(row, link, batch_released=batch_released),
    )


def _counts(rows: Sequence[TeacherPaperRow], links: Sequence[LinkDTO | None]) -> tuple[int, int]:
    """(papers that need the teacher to name a student, papers ready to release)."""
    needs = sum(1 for link in links if link is not None and link.state in NEEDS_NAME)
    ready = sum(
        1
        for row, link in zip(rows, links, strict=True)
        if row.status is UploadStatus.complete and _is_linked(link)
    )
    return needs, ready


def ready_to_release(
    rows: Sequence[TeacherPaperRow], roster: Mapping[uuid.UUID, RosterStudent]
) -> int:
    """How many of ``rows`` a release would show a student: the batch's own ``readyToRelease``."""
    return _counts(rows, [effective_link(r, roster) for r in rows])[1]


def batch_dto(
    batch: BatchRow,
    rows: Sequence[TeacherPaperRow],
    roster: Mapping[uuid.UUID, RosterStudent],
    *,
    show_links: bool = True,
    class_results: Sequence[ClassResultDTO] = (),
) -> BatchDTO:
    """A batch with its live papers and the two counts the review step needs.

    ``show_links=False`` is the read-only view of a school admin: each paper's run status
    only, no link, no per-paper release state, no counts and no class results. The batch's own
    ``released`` and ``releasedAt`` are shown to everyone who can read the batch.
    ``class_results`` is what ``cover_link.batch_class_results`` found for the viewer.
    """
    released = batch.released_at is not None
    if show_links:
        needs, ready = _counts(rows, [effective_link(r, roster) for r in rows])
        papers = [batch_paper_dto(r, roster, batch_released=released) for r in rows]
    else:
        needs = ready = 0
        papers = [batch_paper_dto(r, {}, batch_released=False, show_link=False) for r in rows]
    return BatchDTO(
        batchId=str(batch.id),
        released=released,
        releasedAt=batch.released_at.isoformat() if batch.released_at else None,
        papers=papers,
        namesNeedYou=needs,
        readyToRelease=ready,
        classResults=list(class_results) if show_links else [],
    )


def student_options(
    row: TeacherPaperRow, roster: Sequence[RosterStudent], link: LinkDTO | None
) -> StudentOptionsDTO:
    """The roster to choose from: the matcher's suggestions first, then the rest by name."""
    by_id = {s.student_id: s for s in roster}
    suggested = [by_id[sid] for sid, _ in stored_candidates(row.link_candidates) if sid in by_id]
    rest = [s for s in roster if s not in suggested]
    options = [
        StudentOptionDTO(
            studentId=str(s.student_id),
            displayName=s.display_name,
            className=s.class_name,
            suggested=s in suggested,
        )
        for s in (*suggested, *rest)
    ]
    return StudentOptionsDTO(link=link or LinkDTO(state="no_name"), options=options)


# -- the recent-uploads row --------------------------------------------------------------------

_KIND_ORDER = ("marking", "queued", "stopped", "no_scheme", "refused", "marked")


def recent_group_dto(
    group: UploadGroup,
    *,
    open_reviews: Mapping[uuid.UUID, int],
    uploader_name: str | None,
    is_uploader: bool,
    roster: Mapping[uuid.UUID, RosterStudent],
    taught_classes: set[uuid.UUID],
    class_results: Sequence[ClassResultDTO] = (),
) -> RecentUploadDTO:
    """One recent-uploads row for a batch (or for a paper that has none).

    The batch id is shown to every viewer. The link, release state, the "names need you" and
    "ready to release" counts, the results target and the class results are the uploader's own:
    a school admin or colleague reading a batch gets none of them.
    """
    rows = group.papers
    single = len(rows) == 1
    results = None
    if is_uploader and single:
        row = rows[0]
        if group.batch_id is None:
            results = upload_results_link(row, taught_classes)
        else:
            results = upload_results_link(
                row, taught_classes, released=group.released, taught_students=set(roster)
            )
    parts = [
        recent_upload_dto(r, open_reviews.get(r.id, 0), uploader_name, results if single else None)
        for r in rows
    ]
    base = parts[0]
    if group.batch_id is None:
        return base
    base = base.model_copy(update={"batchId": str(group.batch_id)})
    if not single:
        base = _aggregate(base, parts, rows)
    if not is_uploader:
        return base
    links = [effective_link(r, roster) for r in rows]
    needs, ready = _counts(rows, links)
    return base.model_copy(
        update={
            "namesNeedYou": needs,
            "readyToRelease": ready,
            "released": group.released,
            "link": links[0] if single else None,
            "classResults": list(class_results) if group.released else [],
            "notShown": any(
                is_not_shown(r, link, batch_released=group.released)
                for r, link in zip(rows, links, strict=True)
            ),
        }
    )


def _aggregate(
    base: RecentUploadDTO, parts: Sequence[RecentUploadDTO], rows: Sequence[TeacherPaperRow]
) -> RecentUploadDTO:
    """The row of a batch of several papers, from the rows of each paper."""
    kinds = {p.kind for p in parts}
    kind = next(k for k in _KIND_ORDER if k in kinds)
    marked = [p for p in parts if p.kind == "marked"]
    return base.model_copy(
        update={
            "title": parts[0].title,
            "code": next((p.code for p in parts if p.code is not None), None),
            "uploadedAt": max(r.created_at for r in rows),
            "papers": len(parts),
            "kind": kind,
            "done": len(marked),
            "total": len(parts),
            "toReview": sum(p.toReview or 0 for p in marked) if marked else None,
            "results": None,
        }
    )
