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

from lemely.core.cover_match import MatchOutcome, assign_batch, decide
from lemely.runtime.events import EventType, bus

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from lemely.core.schemas import ExamMetadata
    from lemely.db.teacher_paper_repo import TeacherPaperRepository, TeacherPaperRow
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
) -> ExamMetadata | None:
    """Read the cover in one model call, store the match and return the exam to mark against.

    The one call also returns the exam, so it replaces the exam-only detection call: it sends
    one page when ``known`` (the paper already has its exam) and two otherwise, and stores the
    exam it read only when the paper had none. Returns ``known`` when it was given, else the
    exam read (``None`` when it could not be read).

    The match is made against the uploader's own classes. Within a batch, siblings that read as
    the same student are all made ``weak`` before anything is written, and a sibling that was
    ``auto`` is rewritten through the same conditional write, which never overwrites a choice
    the teacher made. Never raises: a failure marks the paper ``read_failed``.
    """
    row = repo.get(paper_id)
    if row is None:
        return known  # deleted: nothing to link, and no reason to pay for the call
    started = time.monotonic()
    try:
        pages = _PAGES_KNOWN_EXAM if known is not None else _PAGES_UNKNOWN_EXAM
        cover = extractor.read_cover(scan_path, pages=pages)
    except Exception as exc:
        fail_cover_read(paper_id, repo, exc)
        return known
    log.info(
        "cover_read",
        paper_id=str(paper_id),
        name_read=cover.candidate_name is not None,
        call_seconds=round(time.monotonic() - started, 3),
    )
    metadata = known
    try:
        if known is None and cover.metadata is not None:
            repo.set_metadata(paper_id, cover.metadata)
            metadata = cover.metadata
        _match(paper_id, row, cover.candidate_name, repo)
    except Exception as exc:
        fail_cover_read(paper_id, repo, exc)
    return metadata


def record_unread(paper_id: uuid.UUID, repo: TeacherPaperRepository) -> None:
    """Note that no name was read because detection is not configured. Never raises."""
    try:
        repo.record_match(paper_id, _NO_NAME)
    except Exception as exc:
        fail_cover_read(paper_id, repo, exc)


def fail_cover_read(paper_id: uuid.UUID, repo: TeacherPaperRepository, exc: BaseException) -> None:
    """Record a failed read: the paper is ``read_failed`` and the log has the type only.

    ``mark_read_failed`` writes only a paper that has not been read, so a match already stored
    (or the teacher's own choice) is never replaced. Marking carries on. This function cannot
    raise, so a failure to record the failure still leaves the marking undisturbed.
    """
    log.warning("cover_read_failed", paper_id=str(paper_id), error_type=type(exc).__name__)
    bus.publish(EventType.WARNING, paper_id=str(paper_id), message=COVER_READ_FAILED_MESSAGE)
    try:
        repo.mark_read_failed(paper_id)
    except Exception as inner:
        log.warning(
            "cover_read_failed_unrecorded", paper_id=str(paper_id), error_type=type(inner).__name__
        )


def _match(
    paper_id: uuid.UUID, row: TeacherPaperRow, name: str | None, repo: TeacherPaperRepository
) -> None:
    """Score ``name`` against the uploader's roster and store the outcome."""
    if row.batch_id is None:
        return  # only a batch paper is linked
    roster = repo.cover_roster(row.uploaded_by)
    outcome = decide(name, roster)
    siblings = [(pid, o) for pid, o in repo.batch_outcomes(row.batch_id) if pid != paper_id]
    assigned = assign_batch([o for _, o in siblings] + [outcome])
    stored = repo.record_match(paper_id, assigned[-1])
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
