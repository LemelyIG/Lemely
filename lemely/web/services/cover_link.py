"""Read a teacher paper's cover and link it to a student on the uploader's roster.

Runs inside the marking job, after the response and beside the marking, so nothing here may
stop it: every failure is recorded on the paper (``read_failed``) and the job carries on.

The candidate name is a minor's personal data. It lives in this module's local variables for
the length of one call and is handed to :func:`~lemely.core.cover_match.decide`, nothing else.
It is never logged, stored, cached, published or put in an exception message, and neither is
anything derived from it. A failure is logged by exception type only (never ``str(exc)`` or a
traceback): the exception of a failed read can quote the reply, and a database error carries the
parameters of its statement. A read that fails, or is not clear, never links a paper.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import structlog

from lemely.core.class_exams import ExamIdentity
from lemely.core.cover_match import MatchOutcome, assign_batch, decide
from lemely.runtime.events import EventType, bus
from lemely.web.schemas_marking import ClassResultDTO

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from lemely.core.schemas import ExamMetadata
    from lemely.db.teacher_paper_repo import TeacherPaperRepository, TeacherPaperRow
    from lemely.db.upload_batch_repo import BatchRow
    from lemely.io.scan_metadata import ScanMetadataExtractor

log = structlog.get_logger(__name__)

#: The only text a failed cover read puts on the bus. Fixed, so it can never carry a name.
COVER_READ_FAILED_MESSAGE = "Could not read this paper's cover."

#: Pages of the scan sent when the exam is already known (only the name is wanted) and when it is
#: not (the exam fields sit on the cover too).
_PAGES_KNOWN_EXAM = 1
_PAGES_UNKNOWN_EXAM = 2

_NO_NAME = MatchOutcome("no_name", None, (), 0.0, 0.0)


def read_and_match(
    paper_id: uuid.UUID,
    scan_path: Path,
    *,
    repo: TeacherPaperRepository,
    extractor: ScanMetadataExtractor,
    known: ExamMetadata | None,
    retry_token: datetime | None = None,
) -> ExamMetadata | None:
    """Read the cover in one model call, store the match and return the exam to mark against.

    The one call also returns the exam, so it replaces the exam-only detection call: it sends
    one page when ``known`` (the paper already has its exam) and two otherwise, and stores the
    exam it read only when the paper had none. Returns ``known`` when it was given, else the
    exam read (``None`` when it could not be read).

    The match is made against the uploader's own classes. Within a batch, a paper that reads as
    a student another paper holds is stored ``weak`` and the holder is demoted in the same
    transaction (``record_match``'s locked conflict path), which never overwrites a choice the
    teacher made. Never raises: a failure marks the paper ``read_failed``.
    """
    row = repo.get(paper_id)
    if row is None:
        return known  # deleted: nothing to link, and no reason to pay for the call
    started = time.monotonic()
    try:
        pages = _PAGES_KNOWN_EXAM if known is not None else _PAGES_UNKNOWN_EXAM
        cover = extractor.read_cover(scan_path, pages=pages)
    except Exception as exc:
        fail_cover_read(paper_id, repo, exc, retry_token=retry_token)
        return known
    log.info(
        "cover_read",
        paper_id=str(paper_id),
        name_read=cover.candidate_name is not None,
        call_seconds=round(time.monotonic() - started, 3),
    )
    metadata = known if known is not None else cover.metadata
    try:
        if known is None and cover.metadata is not None:
            repo.set_metadata(paper_id, cover.metadata, retry_token=retry_token)
        _match(paper_id, row, cover.candidate_name, repo, retry_token=retry_token)
    except Exception as exc:
        fail_cover_read(paper_id, repo, exc, retry_token=retry_token)
    return metadata


def record_unread(
    paper_id: uuid.UUID, repo: TeacherPaperRepository, *, retry_token: datetime | None = None
) -> None:
    """Note that no name was read because detection is not configured. Never raises."""
    try:
        repo.record_match(paper_id, _NO_NAME, retry_token=retry_token)
    except Exception as exc:
        fail_cover_read(paper_id, repo, exc, retry_token=retry_token)


def fail_cover_read(
    paper_id: uuid.UUID,
    repo: TeacherPaperRepository,
    exc: BaseException,
    *,
    retry_token: datetime | None = None,
) -> None:
    """Record a failed read: the paper is ``read_failed`` and the log has the type only.

    ``mark_read_failed`` writes only a paper that has not been read, so a match already stored
    (or the teacher's own choice) is never replaced. Marking carries on. This function cannot
    raise, so a failure to record the failure still leaves the marking undisturbed.
    """
    log.warning("cover_read_failed", paper_id=str(paper_id), error_type=type(exc).__name__)
    bus.publish(EventType.WARNING, paper_id=str(paper_id), message=COVER_READ_FAILED_MESSAGE)
    try:
        repo.mark_read_failed(paper_id, retry_token=retry_token)
    except Exception as inner:
        log.warning(
            "cover_read_failed_unrecorded", paper_id=str(paper_id), error_type=type(inner).__name__
        )


def _match(
    paper_id: uuid.UUID,
    row: TeacherPaperRow,
    name: str | None,
    repo: TeacherPaperRepository,
    *,
    retry_token: datetime | None = None,
) -> None:
    """Score ``name`` against the uploader's roster and store the outcome."""
    if row.batch_id is None:
        return  # only a batch paper is linked
    roster = repo.cover_roster(row.uploaded_by)
    outcome = decide(name, roster)
    siblings = [(pid, o) for pid, o in repo.batch_outcomes(row.batch_id) if pid != paper_id]
    assigned = assign_batch([o for _, o in siblings] + [outcome])
    # The original outcome, not its demoted form: when another paper holds the student,
    # ``record_match`` stores this one ``weak`` and demotes the holder in the same transaction.
    stored = repo.record_match(paper_id, outcome, retry_token=retry_token)
    log.info(
        "cover_match",
        paper_id=str(paper_id),
        state=stored or "unchanged",
        best=round(outcome.best, 2),
        margin=round(outcome.margin, 2),
        roster_size=len(roster),
    )
    if stored != assigned[-1].state:
        return  # this paper's outcome was not stored, so it is no ground to rewrite another's
    for (sibling_id, before), after in zip(siblings, assigned[:-1], strict=True):
        if after.state != before.state:
            repo.record_match(sibling_id, after)


# -- where "Open" goes for a released batch -------------------------------------------------------


def _exam_key(row: TeacherPaperRow) -> str | None:
    """The class-exam key (L8) of a paper's marking, or ``None`` when it names no exam.

    Read from the report, because that is the metadata the student's copy was written with and
    so the exam L8 files it under; the paper's own metadata is the fallback.
    """
    meta = row.report.correction.metadata if row.report is not None else row.metadata
    if meta is None:
        return None
    return ExamIdentity(
        meta.subject_code,
        meta.paper_number,
        meta.paper_variant,
        meta.session_month,
        meta.session_year,
    ).key


def class_results_of(
    rows: Sequence[TeacherPaperRow],
    classes_by_student: Mapping[uuid.UUID, Sequence[tuple[uuid.UUID, str]]],
) -> list[ClassResultDTO]:
    """One entry per ``(class, exam)`` holding a paper of ``rows``, the biggest first.

    Only a paper with a live student copy counts (``result_attempt_id``), and it counts in every
    class of the uploader that the student sits in: each paper lives under its own student's
    class. ``classes_by_student`` holds the uploader's classes only. Sorted by papers
    descending, then class name.
    """
    counts: dict[tuple[uuid.UUID, str, str], int] = {}
    for row in rows:
        if row.result_attempt_id is None or row.student_id is None:
            continue
        key = _exam_key(row)
        if key is None:
            continue
        for class_id, class_name in classes_by_student.get(row.student_id, ()):
            slot = (class_id, class_name, key)
            counts[slot] = counts.get(slot, 0) + 1
    ordered = sorted(
        counts.items(), key=lambda kv: (-kv[1], kv[0][1].casefold(), str(kv[0][0]), kv[0][2])
    )
    return [
        ClassResultDTO(classId=str(class_id), className=class_name, examKey=key, papers=papers)
        for (class_id, class_name, key), papers in ordered
    ]


def batch_class_results(
    batch: BatchRow,
    rows: Sequence[TeacherPaperRow],
    viewer_id: uuid.UUID,
    *,
    repo: TeacherPaperRepository,
) -> list[ClassResultDTO]:
    """Where the batch's released marking sits in the viewer's class results.

    ``[]`` unless the batch is released and the viewer is its uploader: a school admin or a
    colleague reading the batch is shown no class of someone else's. ``rows`` are the batch's
    live papers.
    """
    if batch.released_at is None or batch.uploaded_by != viewer_id:
        return []
    students = {r.student_id for r in rows if r.result_attempt_id and r.student_id}
    return class_results_of(rows, repo.student_classes_taught_by(viewer_id, students))
