"""Teacher paper persistence (spec 2026-09-03 §4.2). Writer of ``teacher_papers`` run state.

Deletion, restore and purge write ``deleted_at`` elsewhere
(:class:`~lemely.db.deletion_repo.TeacherPaperDeletionService`,
:func:`~lemely.web.purge.purge_expired_teacher_papers`); every run-state write
here skips a deleted row, and :meth:`TeacherPaperRepository.finish` refuses one.

It is also the writer of the **console-sourced** half of ``review_queue``
(migration ``0034``): :meth:`TeacherPaperRepository.finish` stores a finished
run's report and queues that run's flagged questions in one transaction. That
pairing is the point — the grading console derives a paper's "Review" badge
from ``report_json`` while the review queue lists ``review_queue`` rows, so
writing one without the other is exactly how a flagged paper came to show
"Review" on its card while the queue stayed empty.

:class:`TeacherPaperRepository` replaces the in-process ``_PaperStore`` that
backed the teacher grading console before this table existed: every field the
grading worker mutates on a run is a column, so any Cloud Run instance can
answer the polled routes from the row, and a restart loses nothing. Two
things follow directly from that:

1. **``claim_run`` is one conditional ``UPDATE``, not a read then a write.**
   Cloud Run may scale the teacher API to more than one instance, and two of
   them can receive the regrade request for the same paper at nearly the same
   moment. The claim has to be a single statement whose ``WHERE`` clause and
   ``SET`` clause run under the same row lock, so Postgres — not a Python
   ``if`` — decides which caller's update actually matches zero-or-one row.
   The loser's ``UPDATE`` reevaluates the (by-then-committed) row and matches
   nothing, so ``rowcount`` is the only signal callers need: exactly one
   claimer sees ``True``.
2. **A ``processing`` row is reclaimable once it goes stale.** ``updated_at``
   moves on every write this repository makes to a row (``set_stage``,
   ``set_progress``, and so on), so it is the run's liveness signal. A row
   stuck in ``processing`` past ``stale_after`` — a dead worker, a crashed
   instance — is exactly as claimable as a fresh ``pending`` row; there is no
   separate "abandoned" state to model.

**Visibility (DS11)** is enforced inside the query, never filtered on rows
already fetched: a viewer sees a paper if they uploaded it, if they hold a
``school_admin`` membership in a school where the uploader holds a
``teacher`` membership, or if their platform role is ``platform_admin``.
:meth:`get` is the one exception — it has **no** visibility filter, because
its only caller is the grading worker acting on the run it already claimed,
not a person browsing the console; giving it a filter would make a background
job depend on who happened to trigger it.

There is no ORM ``relationship()`` between :class:`~lemely.db.models.teacher_papers.TeacherPaper`
and :class:`~lemely.db.models.users.User`, in either direction — Task 4's
review flagged this specifically. Every method here reaches ``uploaded_by``
and ``student_id`` as plain FK columns.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol, cast

import sqlalchemy as sa
import structlog
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError

from lemely.core.analytics import summarize_weaknesses
from lemely.core.cover_match import MatchOutcome, RosterCandidate, demoted_to_weak
from lemely.core.loose_schemas import MarkScheme
from lemely.core.schemas import AccuracyReport, CorrectionResult, ExamMetadata
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import (
    ReviewStatus,
    Role,
    UploadStatus,
)
from lemely.db.models.missing_pages import MarkingGeneration, ResultPublication
from lemely.db.models.ops import ConsoleQuestionOverride, ReviewQueueItem
from lemely.db.models.orgs import ClassEnrollment, SchoolClass
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.models.users import User
from lemely.db.released_attempt import (
    ReleasedAttemptRetryError,
    batch_has_student,
    batch_holds_student,
    lock_paper_chain,
    retry_on_abort,
    stored_candidates,
    sync_keeping_the_marking,
    sync_released_attempt_in,
    withdraw_released_attempt_in,
)
from lemely.db.review_queue_rules import review_reasons_for
from lemely.db.upload_batch_repo import BatchNotFoundError, BatchReleasedError
from lemely.db.uploader_scope import uploader_visible

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from sqlalchemy.orm import Session, sessionmaker
    from sqlalchemy.sql import ColumnElement

    from lemely.db.attempt_repo import AttemptRepository


class _HasRowcount(Protocol):
    """The one attribute :func:`_rowcount` needs off a DML result."""

    @property
    def rowcount(self) -> int:
        """Number of rows the statement affected."""
        ...


def _rowcount(result: object) -> int:
    """Rows affected by an UPDATE.

    ``Session.execute`` is typed as returning ``Result``, which has no
    ``rowcount``; what a DML statement actually returns at runtime is a
    ``CursorResult``, which does. Narrowing through a one-attribute
    ``Protocol`` (matching ``lemely/db/notification_repo.py``) rather than
    ``cast("CursorResult[Any]", ...)`` keeps this inside mypy's
    no-explicit-``Any`` rule.
    """
    return int(cast("_HasRowcount", result).rowcount or 0)


#: What a winning run claim writes: the row is ``processing``, stamped with the run's start time
#: (its token), at the first stage, with the last run's progress and error cleared. Shared by
#: :meth:`TeacherPaperRepository.claim_run` and :meth:`TeacherPaperRepository.claim_first_run`,
#: which differ only in which rows they admit.
_RUN_START_VALUES: dict[str, object] = {
    "status": UploadStatus.processing,
    "run_started_at": sa.func.now(),
    "stage": "detect",
    "progress_index": None,
    "progress_total": None,
    "error": None,
}


class TeacherPaperDeletedError(Exception):
    """The paper was deleted (or purged) while a run on it was in flight.

    Raised by :meth:`TeacherPaperRepository.finish` rather than writing a report
    and review items onto a row the teacher can no longer see (design §13).
    """


class TeacherRunSupersededError(Exception):
    """A newer claim owns the paper: this run's ``run_started_at`` token no longer matches.

    Raised by :meth:`TeacherPaperRepository.finish` under the row lock, so the run
    that lost the paper to a re-run writes nothing (billing phase 04 Task 10).
    """


log = structlog.get_logger(__name__)


class ResultsLinkError(Exception):
    """A results link names a class or an attempt the paper's owner has no claim on."""


def _can_write_match(current: str | None, incoming: str) -> bool:
    """May a background match of state ``incoming`` replace a row in state ``current``?

    An unread paper or a failed read takes any match. An ``auto`` row may only be demoted to
    ``weak`` (two covers read as one student). ``confirmed``, ``declined`` and every other
    state stand, and nothing is promoted back to ``auto``.
    """
    return current is None or current == "read_failed" or (current == "auto" and incoming == "weak")


class StudentNotInClassesError(Exception):
    """The student is not in the uploader's classes, or the actor is not the uploader."""


class BatchStudentTakenError(Exception):
    """Another paper in the same batch already holds this student."""


_MATCH_STATES = frozenset({"auto", "weak", "no_match", "no_name", "no_roster"})


def _stored_outcome(row: TeacherPaper) -> MatchOutcome:
    """The match a paper's row holds, as the pure matcher sees it (no margin is stored)."""
    candidates = stored_candidates(row.link_candidates)
    best = max((score for _, score in candidates), default=0.0)
    return MatchOutcome(
        row.link_state,  # type: ignore[arg-type]
        row.student_id,
        candidates,
        best,
        0.0,
    )


def _candidates_json(outcome: MatchOutcome) -> list[dict[str, object]]:
    return [{"studentId": str(sid), "score": score} for sid, score in outcome.candidates]


# A write about the cover (its read, its match, the link) must not move the paper's
# ``updated_at``: that column is also the grading run's liveness clock, and a refresh would
# make a dead run look live and refuse the regrade the teacher asks for next.
_KEEP_RUN_CLOCK = {"updated_at": TeacherPaper.updated_at}


def _write_match(
    session: Session,
    paper_id: uuid.UUID,
    state: str,
    student_id: uuid.UUID | None,
    candidates: list[dict[str, object]],
) -> None:
    writable = [TeacherPaper.link_state.is_(None), TeacherPaper.link_state == "read_failed"]
    if state == "weak":
        writable.append(TeacherPaper.link_state == "auto")
    session.execute(
        sa.update(TeacherPaper)
        .where(
            TeacherPaper.id == paper_id,
            TeacherPaper.deleted_at.is_(None),
            or_(*writable),
        )
        .values(
            link_state=state,
            student_id=student_id,
            link_candidates=candidates,
            cover_read_started_at=None,  # the read concluded
            **_KEEP_RUN_CLOCK,
        )
    )


def demote_auto_holders(
    session: Session,
    paper_id: uuid.UUID,
    batch_id: uuid.UUID | None,
    student_id: uuid.UUID,
    attempts: AttemptRepository,
) -> None:
    """Make ``weak`` any other paper in the batch that holds ``auto`` the student ``student_id``.

    Two covers that read as one student mean one of them is wrong, and nothing here can say
    which. When a paper that reads as the student has just been stored ``weak`` (a cover that
    lost to a holder, or a restored paper that is itself a claim), a holder that is only an
    ``auto`` match must not stay linked either: it is demoted with the same conditional write,
    its student stays first in its candidates, and its attempt is retired in this transaction.
    A ``confirmed`` holder is the teacher's choice and is never touched. The caller has locked
    the batch row, so every other writer of the batch waits.
    """
    stmt = (
        select(TeacherPaper.id)
        .where(
            TeacherPaper.batch_id == batch_id,
            TeacherPaper.student_id == student_id,
            TeacherPaper.link_state == "auto",
            TeacherPaper.id != paper_id,
            TeacherPaper.deleted_at.is_(None),
        )
        .order_by(TeacherPaper.id)
    )
    for holder_id in session.scalars(stmt).all():
        holder = lock_paper_chain(session, holder_id)
        if holder is None or holder.link_state != "auto":
            continue
        demoted = demoted_to_weak(_stored_outcome(holder))
        _write_match(session, holder_id, "weak", None, _candidates_json(demoted))
        session.flush()
        session.refresh(holder)
        sync_released_attempt_in(session, holder, attempts)


_BATCH_STUDENT_INDEX = "uq_teacher_papers_batch_student"


def is_batch_student_clash(exc: IntegrityError) -> bool:
    """Is this the one-paper-per-student-per-batch unique index firing?"""
    return _BATCH_STUDENT_INDEX in str(exc.orig)


def _enrolled_in_uploaders_classes(
    session: Session,
    teacher_id: uuid.UUID,
    student_ids: Collection[uuid.UUID],
    *,
    lock: bool = False,
) -> set[uuid.UUID]:
    """Which of ``student_ids`` are enrolled in a class this teacher runs.

    With ``lock``, lock matching classes in id order with ``FOR SHARE``, then their
    enrolments with ``FOR KEY SHARE``. Reassignment and unenrolment must wait for the write.
    """
    if not student_ids:
        return set()
    stmt = (
        select(ClassEnrollment.student_id)
        .join(SchoolClass, SchoolClass.id == ClassEnrollment.class_id)
        .where(SchoolClass.teacher_id == teacher_id, ClassEnrollment.student_id.in_(student_ids))
    )
    if lock:
        class_ids = list(
            session.scalars(
                select(SchoolClass.id)
                .where(
                    SchoolClass.teacher_id == teacher_id,
                    SchoolClass.id.in_(
                        select(ClassEnrollment.class_id).where(
                            ClassEnrollment.student_id.in_(student_ids)
                        )
                    ),
                )
                .order_by(SchoolClass.id)
                .with_for_update(read=True, of=SchoolClass)
            )
        )
        stmt = (
            stmt.where(SchoolClass.id.in_(class_ids))
            .order_by(ClassEnrollment.id)
            .with_for_update(read=True, key_share=True, of=ClassEnrollment)
        )
    return set(session.scalars(stmt))


@dataclass(frozen=True, slots=True)
class TeacherPaperRow:
    """Detached snapshot of a paper. ``stale`` is computed against the repo's window."""

    id: uuid.UUID
    uploaded_by: uuid.UUID
    student_id: uuid.UUID | None
    storage_path: str
    scheme_storage_path: str | None
    original_filename: str | None
    content_type: str | None
    status: UploadStatus
    stage: str | None
    progress: tuple[int, int] | None
    metadata: ExamMetadata | None
    mark_scheme: MarkScheme | None
    report: AccuracyReport | None
    error: str | None
    run_started_at: datetime | None
    created_at: datetime
    updated_at: datetime
    stale: bool
    result_class_id: uuid.UUID | None = None
    result_exam_key: str | None = None
    result_attempt_id: uuid.UUID | None = None
    batch_id: uuid.UUID | None = None
    link_state: str | None = None
    link_candidates: list[object] | None = None
    cover_read_started_at: datetime | None = None
    cover_retry_stale: bool = False
    """``cover_read_started_at`` is when a failed cover read was re-opened (NULL: no retry
    pending); ``cover_retry_stale`` is that retry having outlived the repo's window."""


@dataclass(frozen=True, slots=True)
class UploadGroup:
    """One recent-uploads row: a batch's live papers (or a legacy paper with no batch)."""

    batch_id: uuid.UUID | None
    released: bool
    papers: tuple[TeacherPaperRow, ...]


@dataclass(frozen=True, slots=True)
class RosterStudent:
    """A student in a teacher's classes, with the first class (by name) they sit in."""

    student_id: uuid.UUID
    display_name: str
    class_name: str


def _review_items_for(paper_id: uuid.UUID, report: AccuracyReport) -> Iterator[ReviewQueueItem]:
    """Yield one open review row per flagged question of a console-graded paper.

    The predicate itself is :func:`~lemely.db.review_queue_rules.review_reasons_for`
    — the *same* function :meth:`~lemely.db.attempt_repo.AttemptRepository.persist_correction`
    calls for a student attempt, so the two sources cannot disagree about what
    "needs review" means. That includes the US-039 unflagged-blank exemption:
    a genuine blank must not queue here any more than it queues on the
    attempt path, else a console-graded paper with several unattempted parts
    reproduces the "8 queue items a teacher bulk-dismisses" scenario the
    product owner rejected.

    ``question_result_id`` stays NULL — a console paper has no
    ``question_results`` rows — and ``question_id`` carries the mark scheme's
    own id instead (migration ``0034``).
    """
    for question in report.correction.questions:
        for reason in review_reasons_for(question):
            yield ReviewQueueItem(
                teacher_paper_id=paper_id,
                question_id=question.question_id,
                reason=reason,
            )


#: What `report_json` leaves out so code from before the answer-binding branch can
#: still load it: the pre-branch models forbid unknown keys, and a Cloud Run
#: revision rollback would otherwise fail `GET /papers` for every teacher who had
#: marked a paper in between. The gate result is in the server log (`binding_gate_result`,
#: `binding_held`); plan 1B stores it properly, with its own migration. Nothing reads
#: either key back from a stored report.
_NOT_STORED = {
    "correction": {"binding": True, "questions": {"__all__": {"addresses_question": True}}}
}


def _stored_report(report: AccuracyReport) -> dict[str, object]:
    """``report`` as stored in ``report_json``: the pre-branch shape, without the binding fields."""
    return report.model_dump(mode="json", exclude=_NOT_STORED)  # type: ignore[arg-type]  # nested exclude


def claim_run_in(session: Session, paper_id: uuid.UUID, *, stale_after: timedelta) -> bool:
    """:meth:`TeacherPaperRepository.claim_run` inside the caller's transaction.

    The same single conditional UPDATE, with no commit or rollback of its own: a caller that
    claims the paper and then writes more (the missing-pages main claim inserts its generation)
    commits or rolls back all of it together.
    """
    cutoff = datetime.now(UTC) - stale_after
    stmt = (
        sa.update(TeacherPaper)
        .where(
            TeacherPaper.id == paper_id,
            # An UPDATE carries no loader criterion, so a deleted paper is
            # excluded here, not by the session listener.
            TeacherPaper.deleted_at.is_(None),
            or_(
                TeacherPaper.status.in_(
                    [UploadStatus.pending, UploadStatus.failed, UploadStatus.complete]
                ),
                sa.and_(
                    TeacherPaper.status == UploadStatus.processing,
                    TeacherPaper.updated_at < cutoff,
                ),
            ),
        )
        .values(**_RUN_START_VALUES)
    )
    return _rowcount(session.execute(stmt)) == 1


def _record_key(
    teacher_paper_id: uuid.UUID | None, upload_id: uuid.UUID | None
) -> tuple[str, uuid.UUID]:
    """The column that names the one record (a paper or an upload) and its id."""
    if teacher_paper_id is not None and upload_id is None:
        return "teacher_paper_id", teacher_paper_id
    if upload_id is not None and teacher_paper_id is None:
        return "upload_id", upload_id
    raise ValueError("name exactly one of teacher_paper_id and upload_id")


def retire_feature_generations_in(
    session: Session,
    *,
    teacher_paper_id: uuid.UUID | None = None,
    upload_id: uuid.UUID | None = None,
) -> None:
    """A real result now exists: no main partial or unknown generation may stand beside it.

    Design v17 §4.2, the generation half. Call it inside the transaction that commits the
    official result, after the record's lock (the paper, or the upload) and before any
    review-row or attempt write, because v17 §4.1 takes the record's generations by id after the
    record and before those rows. The record's generations are locked in id order, then:

    * the current main partial or unknown generation becomes ``replaced``, keeping its content;
    * a main claim or draft that never finished becomes ``superseded`` and its content is
      cleared, which is the state the table's ``cleared`` check demands of a row that ended
      without a result. An expired claim goes the same way: its worker is fenced out either way.

    Side rows, rows that already ended and complete-scope rows are left alone. This is cleanup
    that only restricts, so it reads no feature switch and runs whether the feature is on or off.
    On a record with no generations it locks and matches nothing. Nothing here is caught: an
    error fails the caller's transaction like any other write in it.
    """
    column, record_id = _record_key(teacher_paper_id, upload_id)
    on_record = getattr(MarkingGeneration, column) == record_id
    session.execute(
        sa.select(MarkingGeneration.id)
        .where(on_record)
        .order_by(MarkingGeneration.id)
        .with_for_update()
    )
    main_feature = (
        on_record,
        MarkingGeneration.lane == "main",
        MarkingGeneration.scope != "complete",
    )
    session.execute(
        sa.update(MarkingGeneration)
        .where(*main_feature, MarkingGeneration.state == "current")
        .values(state="replaced")
        .execution_options(synchronize_session=False)
    )
    session.execute(
        sa.update(MarkingGeneration)
        .where(*main_feature, MarkingGeneration.state.in_(("claimed", "draft")))
        .values(
            state="superseded",
            # SQL NULL, not the JSON ``null`` an unadorned ``None`` would store.
            report=sa.null(),
            report_sha256=None,
            resolved_inputs=sa.null(),
            scope_snapshot=sa.null(),
            mark_scheme=sa.null(),
            metadata_=sa.null(),
            page_crops=sa.null(),
            progress=sa.null(),
            awarded_marks=None,
            supplied_marks=None,
            flagged_leaf_ids=[],
            review_row_ids=[],
            finished_at=sa.func.coalesce(MarkingGeneration.finished_at, sa.func.clock_timestamp()),
        )
        .execution_options(synchronize_session=False)
    )


def retire_partial_publications_in(
    session: Session,
    *,
    teacher_paper_id: uuid.UUID | None = None,
    upload_id: uuid.UUID | None = None,
) -> None:
    """Retire the record's live partial publication with reason ``official_result``.

    Design v17 §4.2, the publication half, and the last step of the official write: v17 §4.1
    takes publications after the attempt and review rows. The unique index allows one live
    partial per record, so this locks that one row. Official publications are not touched. Like
    :func:`retire_feature_generations_in` it reads no switch and does not catch an error.
    """
    column, record_id = _record_key(teacher_paper_id, upload_id)
    session.execute(
        sa.update(ResultPublication)
        .where(
            getattr(ResultPublication, column) == record_id,
            ResultPublication.kind == "partial",
            ResultPublication.retired_at.is_(None),
        )
        .values(retired_at=sa.func.clock_timestamp(), retire_reason="official_result")
        .execution_options(synchronize_session=False)
    )


def teacher_paper_visible(viewer_id: uuid.UUID, viewer_role: Role) -> ColumnElement[bool]:
    """The DS11 visibility predicate for :class:`TeacherPaper`, as a WHERE clause.

    Module-level rather than a private method because
    :class:`~lemely.db.review_repo.ReviewService` scopes console-sourced
    review-queue rows by the *same* rule (migration ``0034``): a console review
    item is visible exactly when its paper is. Two definitions of "visible
    paper" that could drift apart is precisely the bug this avoids — the
    review queue must never show a paper the grading console would not.
    """
    return uploader_visible(TeacherPaper.uploaded_by, viewer_id, viewer_role)


class TeacherPaperRepository:
    """CRUD plus the cross-instance run claim for :class:`TeacherPaper`."""

    def __init__(self, session_factory: sessionmaker[Session], *, stale_after: timedelta) -> None:
        """Bind to a ``sessionmaker``.

        ``stale_after`` (``GradingSettings.stale_run_after_seconds``) is
        injected rather than read from settings directly, so tests can use a
        short window instead of sleeping (spec §4.2).
        """
        self._sm = session_factory
        self._stale_after = stale_after

    # -- visibility (DS11) --------------------------------------------------

    def _visible(self, viewer_id: uuid.UUID, viewer_role: Role) -> ColumnElement[bool]:
        return teacher_paper_visible(viewer_id, viewer_role)

    def get(self, paper_id: uuid.UUID) -> TeacherPaperRow | None:
        """The paper with no visibility filter — for the grading worker, never a route."""
        with self._sm() as session:
            row = session.get(TeacherPaper, paper_id)
            return None if row is None else self._snapshot(row)

    def get_visible(
        self, paper_id: uuid.UUID, *, viewer_id: uuid.UUID, viewer_role: Role
    ) -> TeacherPaperRow | None:
        """The paper if the viewer may see it, else ``None`` (never an existence oracle)."""
        stmt = select(TeacherPaper).where(
            TeacherPaper.id == paper_id, self._visible(viewer_id, viewer_role)
        )
        with self._sm() as session:
            row = session.scalars(stmt).one_or_none()
            return None if row is None else self._snapshots_with_overrides(session, [row])[0]

    def list_visible(
        self, *, viewer_id: uuid.UUID, viewer_role: Role, limit: int | None = None
    ) -> list[TeacherPaperRow]:
        """The papers the viewer may see, newest first (``id`` breaks a ``created_at`` tie).

        ``limit`` is applied in the query, so only the newest ``limit`` rows are loaded and
        snapshotted. ``None`` returns every visible paper.
        """
        stmt = (
            select(TeacherPaper)
            .where(self._visible(viewer_id, viewer_role))
            .order_by(TeacherPaper.created_at.desc(), TeacherPaper.id.desc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        with self._sm() as session:
            return self._snapshots_with_overrides(session, list(session.scalars(stmt)))

    def open_review_counts(self, paper_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Open review-queue items per paper, in one query.

        Counts open ``review_queue`` rows, not the flags in ``report_json``: resolving or
        dismissing an item never rewrites the report, so the report would keep claiming work
        that is already done. It counts what the teacher's queue lists, so a question flagged
        for two reasons (two rows) counts twice. A paper with none open is absent.

        There is no visibility filter: pass ids a visibility-scoped read such as
        :meth:`list_visible` returned.
        """
        return self._count_open_reviews(paper_ids, distinct_questions=False)

    def open_review_question_counts(self, paper_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Distinct questions with open items per paper. Pass visibility-scoped paper ids."""
        return self._count_open_reviews(paper_ids, distinct_questions=True)

    def _count_open_reviews(
        self, paper_ids: Collection[uuid.UUID], *, distinct_questions: bool
    ) -> dict[uuid.UUID, int]:
        if not paper_ids:
            return {}
        counted = (
            sa.distinct(ReviewQueueItem.question_id) if distinct_questions else ReviewQueueItem.id
        )
        stmt = (
            select(
                ReviewQueueItem.teacher_paper_id,
                sa.func.count(counted),
            )
            .where(
                ReviewQueueItem.teacher_paper_id.in_(paper_ids),
                ReviewQueueItem.status == ReviewStatus.open,
            )
            .group_by(ReviewQueueItem.teacher_paper_id)
        )
        with self._sm() as session:
            return {pid: n for pid, n in session.execute(stmt) if pid is not None}

    def oldest_open_review_item_ids(
        self, paper_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, uuid.UUID]:
        """Each paper's oldest open review-queue item id, in one query (none open: absent).

        No visibility filter: pass ids a visibility-scoped read such as :meth:`list_visible`
        returned.
        """
        if not paper_ids:
            return {}
        stmt = (
            select(ReviewQueueItem.teacher_paper_id, ReviewQueueItem.id)
            .where(
                ReviewQueueItem.teacher_paper_id.in_(paper_ids),
                ReviewQueueItem.status == ReviewStatus.open,
            )
            .distinct(ReviewQueueItem.teacher_paper_id)
            .order_by(
                ReviewQueueItem.teacher_paper_id,
                ReviewQueueItem.created_at,
                ReviewQueueItem.id,
            )
        )
        with self._sm() as session:
            return {pid: iid for pid, iid in session.execute(stmt) if pid is not None}

    def released_batch_ids(self, batch_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        """Which of ``batch_ids`` are released, in one query.

        No visibility filter: pass the ``batch_id`` of rows a visibility-scoped read returned.
        """
        if not batch_ids:
            return set()
        stmt = select(TeacherUploadBatch.id).where(
            TeacherUploadBatch.id.in_(batch_ids), TeacherUploadBatch.released_at.is_not(None)
        )
        with self._sm() as session:
            return set(session.scalars(stmt))

    def uploader_names(self, user_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
        """Display name (else email) per user, for attributing a colleague's paper.

        No visibility filter: pass the ``uploaded_by`` of rows a visibility-scoped read returned.
        """
        if not user_ids:
            return {}
        stmt = select(User.id, User.display_name, User.email).where(User.id.in_(user_ids))
        with self._sm() as session:
            return {uid: name or email for uid, name, email in session.execute(stmt)}

    def classes_taught_by(
        self, teacher_id: uuid.UUID, class_ids: Collection[uuid.UUID]
    ) -> set[uuid.UUID]:
        """Which of ``class_ids`` this teacher runs (a results link is shown only for these)."""
        if not class_ids:
            return set()
        stmt = select(SchoolClass.id).where(
            SchoolClass.id.in_(class_ids), SchoolClass.teacher_id == teacher_id
        )
        with self._sm() as session:
            return set(session.scalars(stmt))

    def list_batch(self, batch_id: uuid.UUID) -> list[TeacherPaperRow]:
        """The live papers of a batch, oldest first. No visibility filter: authorize first."""
        stmt = (
            select(TeacherPaper)
            .where(TeacherPaper.batch_id == batch_id, TeacherPaper.deleted_at.is_(None))
            .order_by(TeacherPaper.created_at, TeacherPaper.id)
        )
        with self._sm() as session:
            return self._snapshots_with_overrides(session, list(session.scalars(stmt)))

    def recent_groups(
        self, *, viewer_id: uuid.UUID, viewer_role: Role, limit: int
    ) -> list[UploadGroup]:
        """The newest ``limit`` uploads the viewer may see, one per batch, newest first.

        A paper with no batch is a group of its own. A group's age is its newest live paper;
        ``id`` breaks a tie. Deleted papers belong to no group (the predicate is explicit).
        """
        group = sa.func.coalesce(TeacherPaper.batch_id, TeacherPaper.id)
        visible = [TeacherPaper.deleted_at.is_(None), self._visible(viewer_id, viewer_role)]
        newest = sa.func.max(TeacherPaper.created_at)
        top = (
            select(group.label("gid"))
            .where(*visible)
            .group_by(group)
            .order_by(newest.desc(), group.desc())
            .limit(limit)
        )
        with self._sm() as session:
            order = list(session.scalars(top))
            if not order:
                return []
            # One statement for the papers and their batch's release state: a release and its
            # copy sync commit together, so the two are read from the same snapshot (two
            # statements could show a released group beside papers read before their copies).
            rows = session.execute(
                select(TeacherPaper, TeacherUploadBatch.released_at.is_not(None))
                .outerjoin(TeacherUploadBatch, TeacherUploadBatch.id == TeacherPaper.batch_id)
                .where(group.in_(order), *visible)
                .order_by(TeacherPaper.created_at, TeacherPaper.id)
            )
            papers: dict[uuid.UUID, list[TeacherPaperRow]] = {gid: [] for gid in order}
            released: set[uuid.UUID] = set()
            for row, is_released in rows:
                gid = row.batch_id or row.id
                papers[gid].append(self._snapshot(row))
                if is_released:
                    released.add(gid)
        # A group whose papers were all deleted between the two reads has none left: skip it.
        return [
            UploadGroup(
                batch_id=None if papers[gid][0].batch_id is None else gid,
                released=gid in released,
                papers=tuple(papers[gid]),
            )
            for gid in order
            if papers[gid]
        ]

    # -- lifecycle ------------------------------------------------------------

    def create(
        self,
        *,
        paper_id: uuid.UUID,
        uploaded_by: uuid.UUID,
        storage_path: str,
        scheme_storage_path: str | None,
        original_filename: str | None,
        content_type: str | None,
        byte_size: int | None,
        batch_id: uuid.UUID | None = None,
        own_batch: bool = False,
        page_crops: list[dict[str, object]] | None = None,
        idempotency_key: str | None = None,
    ) -> uuid.UUID:
        """Insert a ``pending`` row under the caller-generated ``paper_id``.

        ``page_crops`` (the per-page crops a phone capture produced) go in the same insert, so a
        paper never exists without the crops its upload carried.

        ``idempotency_key``, when given, is unique per uploader among live papers
        (``ux_teacher_papers_uploader_idempotency``). A request that lost the race to another
        with the same key gets the winner's id back instead of an error: a caller that wrote
        objects under its own ``paper_id`` first must compare the returned id with it, and
        remove those objects when they differ (they are the loser's, never the winner's: every
        request names its own keys).

        With a ``batch_id`` the batch row is locked ``FOR SHARE`` first: it must be the
        uploader's and still open, and the retention purge (which locks it ``FOR UPDATE``)
        cannot remove it, or the scheme it names, under this insert. ``own_batch=True`` (and no
        ``batch_id``) puts the paper in a new batch of its own, inserted in the same
        transaction, so a single upload is a batch of one and never leaves an empty batch.

        Raises:
            BatchNotFoundError: no such batch, or it is not the uploader's.
            BatchReleasedError: the batch is released, so it takes no more papers.
        """
        try:
            with self._sm.begin() as session:
                if batch_id is None and own_batch:
                    batch_id = uuid.uuid4()
                    session.add(TeacherUploadBatch(id=batch_id, uploaded_by=uploaded_by))
                    session.flush()
                elif batch_id is not None:
                    batch = session.scalars(
                        select(TeacherUploadBatch)
                        .where(TeacherUploadBatch.id == batch_id)
                        .with_for_update(read=True)
                    ).one_or_none()
                    if batch is None or batch.uploaded_by != uploaded_by:
                        raise BatchNotFoundError(str(batch_id))
                    if batch.released_at is not None:
                        raise BatchReleasedError(str(batch_id))
                session.add(
                    TeacherPaper(
                        id=paper_id,
                        uploaded_by=uploaded_by,
                        batch_id=batch_id,
                        storage_path=storage_path,
                        scheme_storage_path=scheme_storage_path,
                        original_filename=original_filename,
                        content_type=content_type,
                        byte_size=byte_size,
                        page_crops=page_crops or None,
                        idempotency_key=idempotency_key,
                    )
                )
        except IntegrityError:
            # Two requests with one key both passed the caller's lookup and both reached the
            # insert: only one wins the unique index, and its row is the answer. With no key, or
            # no row holding it, the conflict is some other constraint's: surface it.
            if idempotency_key is None:
                raise
            winner = self.find_by_idempotency_key(uploaded_by=uploaded_by, key=idempotency_key)
            if winner is None:
                raise
            return winner
        return paper_id

    def find_by_idempotency_key(self, *, uploaded_by: uuid.UUID, key: str) -> uuid.UUID | None:
        """The id of the uploader's live paper stored under ``key``, if any."""
        stmt = select(TeacherPaper.id).where(
            TeacherPaper.uploaded_by == uploaded_by,
            TeacherPaper.idempotency_key == key,
            # The unique index skips deleted rows, so the lookup must too.
            TeacherPaper.deleted_at.is_(None),
        )
        with self._sm() as session:
            return session.scalars(stmt).first()

    def awaiting_first_run(self, paper_id: uuid.UUID) -> bool:
        """``True`` iff the live paper is ``pending`` and no run has ever claimed it.

        What an upload leaves behind when its row was committed but its run never claimed
        it (the claim raised before it won): a paper nothing will mark. A claimed paper
        carries a ``run_started_at`` for good, so a finished, failed or running one is never
        this. A run that claimed the row and then failed to reach the pool is not covered: its
        row is ``processing``.

        A look, not a gate: the row can be claimed right after it. :meth:`claim_first_run` is
        the claim that decides.
        """
        stmt = select(TeacherPaper.id).where(
            TeacherPaper.id == paper_id,
            TeacherPaper.deleted_at.is_(None),
            TeacherPaper.status == UploadStatus.pending,
            TeacherPaper.run_started_at.is_(None),
        )
        with self._sm() as session:
            return session.scalars(stmt).first() is not None

    def claim_run(self, paper_id: uuid.UUID) -> bool:
        """Atomically move the row to ``processing``; ``True`` iff this caller now owns the run.

        One conditional UPDATE, so two instances (or two threads) racing for
        the same paper cannot both win — the database decides, not a lock
        held in this process. A ``processing`` row is reclaimable only once
        its ``updated_at`` is older than the stale window (a dead run).
        """
        with self._sm.begin() as session:
            return claim_run_in(session, paper_id, stale_after=self._stale_after)

    def claim_first_run(self, paper_id: uuid.UUID) -> bool:
        """:meth:`claim_run`, only for a paper no run has ever claimed; ``True`` iff it won.

        One conditional UPDATE whose condition is :meth:`awaiting_first_run`'s: ``pending`` with
        no ``run_started_at``. :meth:`claim_run` also takes a ``failed`` or ``complete`` paper (a
        regrade), so it cannot tell a retry of an upload from a regrade: a retry that looked
        while the first request's run had not claimed yet could take the paper after that run
        ended, and start (and charge) a second one. This claim cannot: a paper that has had a run
        always carries a ``run_started_at``.
        """
        stmt = (
            sa.update(TeacherPaper)
            .where(
                TeacherPaper.id == paper_id,
                TeacherPaper.deleted_at.is_(None),
                TeacherPaper.status == UploadStatus.pending,
                TeacherPaper.run_started_at.is_(None),
            )
            .values(**_RUN_START_VALUES)
        )
        with self._sm.begin() as session:
            result = session.execute(stmt)
            return _rowcount(result) == 1

    def run_token(self, paper_id: uuid.UUID) -> datetime | None:
        """The live paper's ``run_started_at``: the token its current claim stamped.

        Read straight after a winning :meth:`claim_run`: no other claim can take a
        row whose ``updated_at`` the claim has just moved, so this is the winner's.
        ``None`` for a paper never claimed, deleted or unknown.
        """
        with self._sm() as session:
            return session.scalar(
                select(TeacherPaper.run_started_at).where(
                    TeacherPaper.id == paper_id, TeacherPaper.deleted_at.is_(None)
                )
            )

    def confirm_run(self, paper_id: uuid.UUID, run_token: datetime) -> bool:
        """``True`` iff the run holding ``run_token`` still owns the paper; refresh its liveness.

        One conditional ``UPDATE``: it checks ownership (same token, still
        ``processing``, not deleted) and moves ``updated_at`` in the same
        statement. A job that waited in the grading queue past the stale window
        calls this on start, so its row is never reclaimed between that start and
        the run's first progress write. ``False`` means a newer claim took it, it
        was finished or failed, or it was deleted: the run must not touch it.
        """
        stmt = (
            sa.update(TeacherPaper)
            .where(
                TeacherPaper.id == paper_id,
                TeacherPaper.deleted_at.is_(None),
                TeacherPaper.status == UploadStatus.processing,
                TeacherPaper.run_started_at == run_token,
            )
            .values(updated_at=sa.func.now())
        )
        with self._sm.begin() as session:
            return _rowcount(session.execute(stmt)) == 1

    def set_stage(self, paper_id: uuid.UUID, stage: str) -> None:
        """Move to ``stage`` and clear the counter (``updated_at`` moves — liveness)."""
        self._update(paper_id, stage=stage, progress_index=None, progress_total=None)

    def set_progress(self, paper_id: uuid.UUID, index: int, total: int) -> None:
        """Record the per-stage counter."""
        self._update(paper_id, progress_index=index, progress_total=total)

    def set_metadata(
        self, paper_id: uuid.UUID, metadata: ExamMetadata, *, retry_token: datetime | None = None
    ) -> None:
        """Cache detected metadata without advancing the run clock or accepting a stale retry."""
        if retry_token is None:
            self._update(
                paper_id, metadata_json=metadata.model_dump(mode="json"), **_KEEP_RUN_CLOCK
            )
            return
        with self._sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(
                    TeacherPaper.id == paper_id,
                    TeacherPaper.deleted_at.is_(None),
                    TeacherPaper.cover_read_started_at == retry_token,
                )
                .values(metadata_json=metadata.model_dump(mode="json"), **_KEEP_RUN_CLOCK)
            )

    def set_mark_scheme(self, paper_id: uuid.UUID, scheme: MarkScheme) -> None:
        """Cache the resolved scheme so a regrade need not re-parse."""
        self._update(paper_id, mark_scheme_json=scheme.model_dump(mode="json"))

    def finish(
        self, paper_id: uuid.UUID, report: AccuracyReport, *, run_token: datetime | None
    ) -> None:
        """Terminal success: store the report **and** queue its flagged questions.

        The two writes share one transaction on purpose. A paper whose card
        says "Review" while the review queue holds nothing for it is exactly
        the split this repository used to produce — the console read
        ``report_json`` and the queue read ``review_queue``, and only the
        student path ever wrote the latter. Committing the report without its
        review rows would reopen that gap on any crash in between.

        The row is locked first, deleted or not, and a deleted (or purged)
        paper is refused. A teacher's delete takes the same lock
        (:class:`~lemely.db.deletion_repo.TeacherPaperDeletionService`), so the
        two serialize: a run that finishes first leaves open items the delete
        then withdraws, and a delete that commits first makes this raise
        rather than queue reviews on a paper nobody can see (design §13).

        A restore while an old run is still in flight makes the row live again,
        so that run's ``finish`` lands on it, and a new ``claim_run`` may start
        a second run beside it. Both write the same paper; the last ``finish``
        wins. That is benign, and stated so nobody is surprised by it.

        The student's copy of a released paper is written in a savepoint. If that fails the
        teacher's report and ``complete`` status still commit, the old attempt is retired and
        the pointer cleared (never stale marks), a fixed-text line naming only the paper is
        logged, and :meth:`sync_released_attempt` can be retried. A deadlock or serialization
        abort is retried as a whole transaction a few times (that releases the batch and paper
        locks), and the last tries write the report without the student's copy.

        ``run_token`` is the ``run_started_at`` this run's claim stamped. It is
        checked under the same row lock, so a run that a re-run has superseded
        writes nothing: a concurrent ``claim_run`` blocks on that lock and then
        re-evaluates its condition, so check and save are one atomic step.

        Raises:
            TeacherPaperDeletedError: the paper was deleted or purged while
                this run was in flight; nothing was written.
            TeacherRunSupersededError: a newer claim owns the paper; nothing
                was written.
        """
        try:
            copy_failed = retry_on_abort(
                lambda: self._finish_once(paper_id, report, run_token=run_token, sync=True)
            )
        except ReleasedAttemptRetryError:
            # Out of tries: keep the report and leave the student's copy for a retry.
            copy_failed = retry_on_abort(
                lambda: self._finish_once(paper_id, report, run_token=run_token, sync=False)
            )
        if copy_failed:
            log.error("released_attempt_sync_failed", paper_id=str(paper_id))

    def _finish_once(
        self,
        paper_id: uuid.UUID,
        report: AccuracyReport,
        *,
        run_token: datetime | None,
        sync: bool,
    ) -> bool:
        with self._sm.begin() as session:
            paper = lock_paper_chain(session, paper_id, include_deleted=True)
            if paper is None or paper.deleted_at is not None:
                raise TeacherPaperDeletedError("This paper was deleted while it was being marked.")
            if paper.run_started_at != run_token:
                raise TeacherRunSupersededError("A newer run owns this paper.")
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == paper_id)
                .values(
                    status=UploadStatus.complete,
                    report_json=_stored_report(report),
                    error=None,
                    progress_index=None,
                    progress_total=None,
                )
            )
            # An official result now exists: retire this paper's feature rows after the paper
            # lock and before the review rows (v17 §4.2, lock order §4.1). No switch is read.
            retire_feature_generations_in(session, teacher_paper_id=paper_id)
            # A regrade calls `finish` again on the same paper. Clear this
            # paper's still-open rows first so the queue reflects the run that
            # just finished, not the union of every run ever made. Rows a
            # teacher already resolved or dismissed are left alone: that
            # decision is a record, and re-marking must not silently undo it.
            session.execute(
                sa.delete(ReviewQueueItem).where(
                    ReviewQueueItem.teacher_paper_id == paper_id,
                    ReviewQueueItem.status == ReviewStatus.open,
                )
            )
            for item in _review_items_for(paper_id, report):
                session.add(item)
            # A finished run always replaces the student's attempt (and a first run of a paper
            # in a released batch creates it) in this same transaction.
            session.flush()
            session.refresh(paper)
            if not sync:
                if paper.batch_id is None:
                    # No released copy to withdraw: a paper outside a batch keeps the results
                    # link the teacher set, as the normal sync does.
                    copy_failed = False
                else:
                    withdraw_released_attempt_in(session, paper)
                    copy_failed = True
            else:
                copy_failed = sync_keeping_the_marking(
                    session, paper, self._attempts(), replace=True
                )
            # Publications come after the review and attempt rows (v17 §4.1).
            retire_partial_publications_in(session, teacher_paper_id=paper_id)
            return copy_failed

    def link_class_exam(self, paper_id: uuid.UUID, *, class_id: uuid.UUID, exam_key: str) -> None:
        """Point a class-set upload at its class-exam results. Only the owner's own class.

        Clears a student-paper link: a paper has one results target. The paper and the class
        are locked (``FOR SHARE`` on the class) for the check and the write, so a class that is
        reassigned or deleted meanwhile waits for the link, or is seen as gone here and refused
        as a :class:`ResultsLinkError`, never as a foreign-key error from the write.
        """
        with self._sm.begin() as session:
            row = self._lock_live_paper(session, paper_id)
            klass = session.scalars(
                select(SchoolClass).where(SchoolClass.id == class_id).with_for_update(read=True)
            ).one_or_none()
            if row is None or klass is None or klass.teacher_id != row.uploaded_by:
                raise ResultsLinkError(f"paper {paper_id} cannot link to class {class_id}")
            if row.batch_id is not None:
                raise ResultsLinkError(f"paper {paper_id} is in an upload batch")
            row.result_class_id = class_id
            row.result_exam_key = exam_key
            row.student_id = None
            row.result_attempt_id = None

    def link_student_paper(
        self, paper_id: uuid.UUID, *, student_id: uuid.UUID, attempt_id: uuid.UUID
    ) -> None:
        """Point a single-student upload at that student's marked attempt.

        The attempt must be the student's. Clears a class-exam link.
        """
        with self._sm.begin() as session:
            row = self._lock_live_paper(session, paper_id)
            if row is None:
                raise ResultsLinkError(f"paper {paper_id} does not exist")
            if row.batch_id is not None:
                raise ResultsLinkError(f"paper {paper_id} is in an upload batch")
            if not _enrolled_in_uploaders_classes(
                session, row.uploaded_by, {student_id}, lock=True
            ):
                raise ResultsLinkError(f"student {student_id} is not in the uploader's classes")
            attempt = session.get(Attempt, attempt_id)
            if attempt is None or attempt.user_id != student_id:
                raise ResultsLinkError(f"attempt {attempt_id} is not student {student_id}'s")
            row.student_id = student_id
            row.result_attempt_id = attempt_id
            row.result_class_id = None
            row.result_exam_key = None

    # -- cover linking (redesign L6) ------------------------------------------

    def cover_roster(self, teacher_id: uuid.UUID) -> list[RosterCandidate]:
        """Students enrolled in a class this teacher runs, once each.

        Never school-wide: a school admin who teaches no class gets an empty roster.
        """
        stmt = (
            select(User.id, User.display_name)
            .join(ClassEnrollment, ClassEnrollment.student_id == User.id)
            .join(SchoolClass, SchoolClass.id == ClassEnrollment.class_id)
            .where(SchoolClass.teacher_id == teacher_id)
            .distinct()
            .order_by(User.display_name, User.id)
        )
        with self._sm() as session:
            return [RosterCandidate(sid, name) for sid, name in session.execute(stmt)]

    def roster_with_classes(self, teacher_id: uuid.UUID) -> list[RosterStudent]:
        """The teacher's students once each, with the first class (by name) they are in.

        Sorted by name (the email when a student has none), then id. Never school-wide.
        """
        stmt = (
            select(User.id, User.display_name, User.email, SchoolClass.name)
            .join(ClassEnrollment, ClassEnrollment.student_id == User.id)
            .join(SchoolClass, SchoolClass.id == ClassEnrollment.class_id)
            .where(SchoolClass.teacher_id == teacher_id)
            .order_by(SchoolClass.name, SchoolClass.id)
        )
        first: dict[uuid.UUID, RosterStudent] = {}
        with self._sm() as session:
            for sid, name, email, class_name in session.execute(stmt):
                first.setdefault(sid, RosterStudent(sid, name or email, class_name))
        return sorted(first.values(), key=lambda s: (s.display_name.casefold(), s.student_id))

    def students_taught_by(
        self, teacher_id: uuid.UUID, student_ids: Collection[uuid.UUID]
    ) -> set[uuid.UUID]:
        """Which of ``student_ids`` are enrolled in this teacher's classes."""
        with self._sm() as session:
            return _enrolled_in_uploaders_classes(session, teacher_id, student_ids)

    def student_classes_taught_by(
        self, teacher_id: uuid.UUID, student_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[tuple[uuid.UUID, str]]]:
        """For each of ``student_ids``, the ``(class id, class name)`` pairs this teacher runs.

        Only this teacher's own classes, ordered by name then id. A student in none of them has
        no key.
        """
        if not student_ids:
            return {}
        stmt = (
            select(ClassEnrollment.student_id, SchoolClass.id, SchoolClass.name)
            .join(SchoolClass, SchoolClass.id == ClassEnrollment.class_id)
            .where(
                SchoolClass.teacher_id == teacher_id, ClassEnrollment.student_id.in_(student_ids)
            )
            .order_by(SchoolClass.name, SchoolClass.id)
        )
        found: dict[uuid.UUID, list[tuple[uuid.UUID, str]]] = {}
        with self._sm() as session:
            for student_id, class_id, name in session.execute(stmt):
                found.setdefault(student_id, []).append((class_id, name))
        return found

    def batch_outcomes(self, batch_id: uuid.UUID) -> list[tuple[uuid.UUID, MatchOutcome]]:
        """The stored match of each live, still-unconfirmed paper in a batch, oldest first."""
        stmt = (
            select(TeacherPaper)
            .where(
                TeacherPaper.batch_id == batch_id,
                TeacherPaper.deleted_at.is_(None),
                TeacherPaper.link_state.in_(_MATCH_STATES),
            )
            .order_by(TeacherPaper.created_at, TeacherPaper.id)
        )
        with self._sm() as session:
            return [(row.id, _stored_outcome(row)) for row in session.scalars(stmt)]

    def record_match(
        self, paper_id: uuid.UUID, outcome: MatchOutcome, *, retry_token: datetime | None = None
    ) -> str | None:
        """Store a background match; returns the stored state, or ``None`` if nothing was written.

        Nothing is written for a paper that is gone, has no batch, or is already read: one
        conditional ``UPDATE`` matches only a paper not yet read, whose read failed, or (for a
        ``weak`` match) one stored as ``auto`` that must be demoted. ``confirmed`` and
        ``declined`` always stand, and nothing is promoted back to ``auto``.
        The batch, then the paper, are locked in the same order as :meth:`set_student`.
        An auto match is re-checked against the uploader's classes in the same transaction,
        and stored as ``weak`` if another live paper in the batch already holds the student or
        claims them (:func:`~lemely.db.released_attempt.batch_has_student`, the one rule a
        restore applies too); the returned state tells the caller which. A holder that is itself
        only ``auto`` is demoted to ``weak`` in the same transaction (a ``confirmed`` one never
        is), so any number of papers that read as one student are never left with one of them
        linked: the first two end ``weak``, and each later one finds the claim they left.
        """
        return retry_on_abort(lambda: self._record_match_once(paper_id, outcome, retry_token))

    def _record_match_once(
        self, paper_id: uuid.UUID, outcome: MatchOutcome, retry_token: datetime | None = None
    ) -> str | None:
        with self._sm.begin() as session:
            row = self._lock_live_paper(session, paper_id)
            if row is None or row.batch_id is None:
                return None
            if retry_token is not None and row.cover_read_started_at != retry_token:
                return None
            if not _can_write_match(row.link_state, outcome.state):
                return None
            state, student_id = outcome.state, outcome.student_id
            contested: uuid.UUID | None = None  # the student another paper already holds
            if state == "auto" and student_id is not None:
                if not _enrolled_in_uploaders_classes(
                    session, row.uploaded_by, {student_id}, lock=True
                ):
                    raise StudentNotInClassesError(str(paper_id))
                if self._taken_in_batch(session, paper_id, row.batch_id, student_id):
                    state, contested, student_id = "weak", student_id, None
            else:
                student_id = None
            candidates = _candidates_json(outcome)
            if student_id is not None:
                try:
                    with session.begin_nested():
                        _write_match(session, paper_id, state, student_id, candidates)
                except IntegrityError as exc:
                    if not is_batch_student_clash(exc):
                        raise
                    state, contested, student_id = "weak", student_id, None
                    _write_match(session, paper_id, state, student_id, candidates)
            else:
                _write_match(session, paper_id, state, student_id, candidates)
            if contested is not None:
                demote_auto_holders(session, paper_id, row.batch_id, contested, self._attempts())
            # A demotion retires the student's attempt and a late auto match creates it, in
            # this same transaction.
            session.flush()
            session.refresh(row)
            sync_released_attempt_in(session, row, self._attempts())
            return state

    def mark_read_failed(self, paper_id: uuid.UUID, *, retry_token: datetime | None = None) -> None:
        """Note that the cover could not be read; only a paper not yet read.

        A retry passes its ``retry_token`` and writes only while it still owns the read. A read
        without one (the grading run's) holds no marker, so it does not end a retry that is still
        inside its window: that retry decides the outcome, and a read that was lost is ended by
        the next failure or by the window itself.
        """
        owns_the_read = (
            TeacherPaper.cover_read_started_at == retry_token
            if retry_token is not None
            else or_(
                TeacherPaper.cover_read_started_at.is_(None),
                TeacherPaper.cover_read_started_at < sa.func.clock_timestamp() - self._stale_after,
            )
        )
        with self._sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(
                    TeacherPaper.id == paper_id,
                    TeacherPaper.deleted_at.is_(None),
                    TeacherPaper.link_state.is_(None),
                    owns_the_read,
                )
                .values(link_state="read_failed", cover_read_started_at=None, **_KEEP_RUN_CLOCK)
            )

    def reset_cover_read(
        self, paper_id: uuid.UUID, *, actor_id: uuid.UUID, retry_token: datetime | None = None
    ) -> bool:
        """Re-open a failed cover read; ``True`` iff this call did (one conditional ``UPDATE``).

        Only the uploader's live batch paper whose read failed. The read is stamped
        (``cover_read_started_at``), so readers show ``reading`` for a paper that is already
        graded and a retry that outlives the stale window can be started again: a read whose
        worker was lost reads ``read_failed`` once the window has passed. A second caller finds
        the state already cleared and gets ``False``, so one failure is retried once.
        """
        now = sa.func.clock_timestamp()
        lost = and_(
            TeacherPaper.link_state.is_(None),
            TeacherPaper.cover_read_started_at < now - self._stale_after,
        )
        with self._sm.begin() as session:
            result = session.execute(
                sa.update(TeacherPaper)
                .where(
                    TeacherPaper.id == paper_id,
                    TeacherPaper.uploaded_by == actor_id,
                    TeacherPaper.batch_id.is_not(None),
                    TeacherPaper.deleted_at.is_(None),
                    or_(TeacherPaper.link_state == "read_failed", lost),
                )
                .values(
                    link_state=None, cover_read_started_at=retry_token or now, **_KEEP_RUN_CLOCK
                )
            )
            return _rowcount(result) == 1

    def set_student(
        self, paper_id: uuid.UUID, *, actor_id: uuid.UUID, student_id: uuid.UUID | None
    ) -> TeacherPaperRow:
        """The teacher's own choice: confirm a student, or ``None`` to decline linking.

        Only the uploader, and only a student in the uploader's own classes, on a paper that
        belongs to a batch. The actor is checked before anything is locked. The batch row,
        then the paper, are locked, so writers of one batch run one at a time. The unique
        index ``uq_teacher_papers_batch_student`` is the backstop for the one-paper-per-student
        rule: a clash it reports is raised as :class:`BatchStudentTakenError`.
        """
        return retry_on_abort(
            lambda: self._set_student_once(paper_id, actor_id=actor_id, student_id=student_id)
        )

    def _set_student_once(
        self, paper_id: uuid.UUID, *, actor_id: uuid.UUID, student_id: uuid.UUID | None
    ) -> TeacherPaperRow:
        with self._sm.begin() as session:
            row = self._lock_live_paper(session, paper_id, actor_id=actor_id)
            if row is None:
                raise TeacherPaperDeletedError(str(paper_id))
            if row.batch_id is None:
                raise ResultsLinkError(f"paper {paper_id} is not in an upload batch")
            row.cover_read_started_at = None  # the teacher's choice ends any pending read
            if student_id is None:
                row.student_id = None
                row.link_state = "declined"
            else:
                if not _enrolled_in_uploaders_classes(
                    session, row.uploaded_by, {student_id}, lock=True
                ):
                    raise StudentNotInClassesError(str(paper_id))
                if self._held_in_batch(session, paper_id, row.batch_id, student_id):
                    raise BatchStudentTakenError(str(paper_id))
                row.student_id = student_id
                row.link_state = "confirmed"
            row.updated_at = TeacherPaper.updated_at  # keep the run clock
            try:
                session.flush()
            except IntegrityError as exc:
                if is_batch_student_clash(exc):
                    raise BatchStudentTakenError(str(paper_id)) from None
                raise
            # The link and the attempt it implies commit, or roll back, together.
            sync_released_attempt_in(session, row, self._attempts())
            session.refresh(row)
            return self._snapshot(row)

    @staticmethod
    def _lock_live_paper(
        session: Session, paper_id: uuid.UUID, *, actor_id: uuid.UUID | None = None
    ) -> TeacherPaper | None:
        """Lock a live paper's batch row, then the paper row; ``None`` if it is gone.

        Every writer of a batch takes the locks in this order
        (:func:`~lemely.db.released_attempt.lock_paper_chain`). With ``actor_id`` set, a
        caller who is not the uploader is refused before anything is locked.
        """
        if actor_id is not None:
            uploader = session.scalar(
                select(TeacherPaper.uploaded_by).where(
                    TeacherPaper.id == paper_id, TeacherPaper.deleted_at.is_(None)
                )
            )
            if uploader is not None and uploader != actor_id:
                raise StudentNotInClassesError(str(paper_id))
        return lock_paper_chain(session, paper_id)

    @staticmethod
    def _held_in_batch(
        session: Session, paper_id: uuid.UUID, batch_id: uuid.UUID | None, student_id: uuid.UUID
    ) -> bool:
        """Does another live paper in the batch already hold ``student_id``?"""
        return batch_holds_student(session, paper_id, batch_id, student_id)

    @staticmethod
    def _taken_in_batch(
        session: Session, paper_id: uuid.UUID, batch_id: uuid.UUID | None, student_id: uuid.UUID
    ) -> bool:
        """Is ``student_id`` held or claimed by another live paper in the batch?

        Asked only of a background ``auto`` match; the teacher's own choice
        (:meth:`set_student`) uses :meth:`_held_in_batch` alone, so a weak claim never refuses it.
        """
        return batch_has_student(session, paper_id, batch_id, student_id)

    def sync_released_attempt(
        self, paper_id: uuid.UUID, attempts: AttemptRepository | None = None
    ) -> uuid.UUID | None:
        """Bring the paper's student-visible attempt in line with its state; return its id.

        In one transaction, with the batch then the paper locked (deleted or not), create the
        attempt when the batch is released and the paper is complete, linked and live, replace
        one that belongs to another student, and retire one that is no longer wanted. A paper
        that is processing or failed keeps the same student's live attempt, a regrade replaces
        it only through :meth:`finish`, and a deleted paper is left alone. ``None`` when no
        attempt is wanted, or the paper is gone. Idempotent. This is also the retry for a
        student copy that :meth:`finish` or a restore could not write.
        """
        writer = self._attempts() if attempts is None else attempts
        return retry_on_abort(lambda: self._sync_released_attempt_once(paper_id, writer))

    def _sync_released_attempt_once(
        self, paper_id: uuid.UUID, attempts: AttemptRepository
    ) -> uuid.UUID | None:
        with self._sm.begin() as session:
            paper = lock_paper_chain(session, paper_id, include_deleted=True)
            if paper is None:
                return None
            return sync_released_attempt_in(session, paper, attempts)

    def _attempts(self) -> AttemptRepository:
        """The attempt writer for in-transaction syncs; it uses the caller's session."""
        # Imported here: ``attempt_repo`` reaches this module through ``review_repo``.
        from lemely.db.attempt_repo import AttemptRepository

        return AttemptRepository(self._sm)

    def fail(self, paper_id: uuid.UUID, error: str, *, run_token: datetime | None) -> bool:
        """Terminal failure, with the reason the console shows; ``True`` iff it was written.

        Conditional on ``run_token`` (the ``run_started_at`` this run's claim
        stamped), in the ``UPDATE`` itself: a run a re-run has superseded never
        marks the newer run's paper failed. A deleted paper is left as delete
        ended it.
        """
        stmt = (
            sa.update(TeacherPaper)
            .where(
                TeacherPaper.id == paper_id,
                TeacherPaper.deleted_at.is_(None),
                TeacherPaper.run_started_at.is_not_distinct_from(run_token),
            )
            .values(status=UploadStatus.failed, error=error)
        )
        with self._sm.begin() as session:
            return _rowcount(session.execute(stmt)) == 1

    def refuse(self, paper_id: uuid.UUID, reason: str, *, run_token: datetime | None) -> bool:
        """End a run the catalogue refused; ``True`` iff it was written.

        A paper with a saved grade stays ``complete`` with that grade (and its review
        queue) untouched, showing ``reason`` beside it; one with none is ``failed``.
        Same superseded-run and deleted-paper conditions as :meth:`fail`.
        """
        stmt = (
            sa.update(TeacherPaper)
            .where(
                TeacherPaper.id == paper_id,
                TeacherPaper.deleted_at.is_(None),
                TeacherPaper.run_started_at.is_not_distinct_from(run_token),
            )
            .values(
                status=sa.cast(
                    sa.case(
                        (TeacherPaper.report_json.is_not(None), UploadStatus.complete.value),
                        else_=UploadStatus.failed.value,
                    ),
                    TeacherPaper.status.type,
                ),
                error=reason,
                progress_index=None,
                progress_total=None,
            )
        )
        with self._sm.begin() as session:
            return _rowcount(session.execute(stmt)) == 1

    # -- helpers --------------------------------------------------------------

    def _update(self, paper_id: uuid.UUID, **values: object) -> None:
        """Write run state onto a live paper; a deleted one is left as delete ended it.

        A run in flight when its paper is deleted keeps calling these. The
        ``deleted_at IS NULL`` condition is explicit because an UPDATE carries
        no loader criterion.
        """
        with self._sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == paper_id, TeacherPaper.deleted_at.is_(None))
                .values(**values)
            )

    def _snapshots_with_overrides(
        self, session: Session, rows: Sequence[TeacherPaper]
    ) -> list[TeacherPaperRow]:
        """Snapshots for authorized reads: teacher mark corrections applied over the AI report.

        ``report_json`` is never changed; the overlay exists only on the returned
        copies, so the worker's ``get`` and a regrade still see the AI marks. One
        query loads the overrides of every paper.
        """
        marks: dict[uuid.UUID, dict[str, int]] = {}
        if rows:
            for paper_id, question_id, awarded in session.execute(
                select(
                    ConsoleQuestionOverride.teacher_paper_id,
                    ConsoleQuestionOverride.question_id,
                    ConsoleQuestionOverride.awarded_marks,
                ).where(ConsoleQuestionOverride.teacher_paper_id.in_([r.id for r in rows]))
            ):
                marks.setdefault(paper_id, {})[question_id] = awarded
        return [self._overlay(self._snapshot(r), marks.get(r.id)) for r in rows]

    @staticmethod
    def _overlay(snap: TeacherPaperRow, marks: dict[str, int] | None) -> TeacherPaperRow:
        if snap.report is None or not marks:
            return snap
        correction = snap.report.correction
        questions = [
            q.model_copy(update={"awarded_marks": min(marks[q.question_id], q.maximum_marks)})
            if q.question_id in marks
            else q
            for q in correction.questions
        ]
        if questions == correction.questions:
            return snap
        # Re-validate so totals, optional-question selection and review flags follow the rubric.
        corrected = CorrectionResult.model_validate(
            {**correction.model_dump(), "questions": [q.model_dump() for q in questions]}
        )
        return replace(
            snap,
            report=snap.report.model_copy(
                update={"correction": corrected, "weaknesses": summarize_weaknesses(corrected)}
            ),
        )

    def _snapshot(self, row: TeacherPaper) -> TeacherPaperRow:
        progress = (
            (row.progress_index, row.progress_total)
            if row.progress_index is not None and row.progress_total is not None
            else None
        )
        stale = (
            row.status is UploadStatus.processing
            and row.updated_at < datetime.now(UTC) - self._stale_after
        )
        retry_lost = (
            row.link_state is None
            and row.cover_read_started_at is not None
            and row.cover_read_started_at < datetime.now(UTC) - self._stale_after
        )
        return TeacherPaperRow(
            id=row.id,
            uploaded_by=row.uploaded_by,
            student_id=row.student_id,
            storage_path=row.storage_path,
            scheme_storage_path=row.scheme_storage_path,
            original_filename=row.original_filename,
            content_type=row.content_type,
            status=row.status,
            stage=row.stage,
            progress=progress,
            metadata=ExamMetadata.model_validate(row.metadata_json) if row.metadata_json else None,
            mark_scheme=MarkScheme.model_validate(row.mark_scheme_json)
            if row.mark_scheme_json
            else None,
            report=AccuracyReport.model_validate(row.report_json) if row.report_json else None,
            error=row.error,
            run_started_at=row.run_started_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
            stale=stale,
            result_class_id=row.result_class_id,
            result_exam_key=row.result_exam_key,
            result_attempt_id=row.result_attempt_id,
            batch_id=row.batch_id,
            link_state=row.link_state,
            link_candidates=row.link_candidates,
            cover_read_started_at=row.cover_read_started_at,
            cover_retry_stale=retry_lost,
        )


__all__ = [
    "BatchStudentTakenError",
    "ResultsLinkError",
    "RosterStudent",
    "StudentNotInClassesError",
    "TeacherPaperDeletedError",
    "TeacherPaperRepository",
    "TeacherPaperRow",
    "UploadGroup",
    "claim_run_in",
    "retire_feature_generations_in",
    "retire_partial_publications_in",
    "teacher_paper_visible",
]
