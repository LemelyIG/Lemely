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
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol, cast

import sqlalchemy as sa
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from lemely.core.cover_match import MatchOutcome, RosterCandidate
from lemely.core.loose_schemas import MarkScheme
from lemely.core.schemas import AccuracyReport, ExamMetadata
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import (
    ReviewStatus,
    Role,
    UploadStatus,
)
from lemely.db.models.missing_pages import MarkingGeneration, ResultPublication
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.orgs import ClassEnrollment, SchoolClass
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.users import User
from lemely.db.released_attempt import (
    batch_holds_student,
    lock_paper_chain,
    sync_released_attempt_in,
)
from lemely.db.review_queue_rules import review_reasons_for
from lemely.db.uploader_scope import uploader_visible

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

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


class TeacherPaperDeletedError(Exception):
    """The paper was deleted (or purged) while a run on it was in flight.

    Raised by :meth:`TeacherPaperRepository.finish` rather than writing a report
    and review items onto a row the teacher can no longer see (design §13).
    """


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
        .values(
            status=UploadStatus.processing,
            run_started_at=sa.func.now(),
            stage="detect",
            progress_index=None,
            progress_total=None,
            error=None,
        )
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
            return None if row is None else self._snapshot(row)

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
            return [self._snapshot(r) for r in session.scalars(stmt)]

    def open_review_counts(self, paper_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Open review-queue items per paper, in one query.

        Counts open ``review_queue`` rows, not the flags in ``report_json``: resolving or
        dismissing an item never rewrites the report, so the report would keep claiming work
        that is already done. It counts what the teacher's queue lists, so a question flagged
        for two reasons (two rows) counts twice. A paper with none open is absent.

        There is no visibility filter: pass ids a visibility-scoped read such as
        :meth:`list_visible` returned.
        """
        if not paper_ids:
            return {}
        stmt = (
            select(
                ReviewQueueItem.teacher_paper_id,
                sa.func.count(ReviewQueueItem.id),
            )
            .where(
                ReviewQueueItem.teacher_paper_id.in_(paper_ids),
                ReviewQueueItem.status == ReviewStatus.open,
            )
            .group_by(ReviewQueueItem.teacher_paper_id)
        )
        with self._sm() as session:
            return {pid: n for pid, n in session.execute(stmt) if pid is not None}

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
    ) -> uuid.UUID:
        """Insert a ``pending`` row under the caller-generated ``paper_id``."""
        with self._sm.begin() as session:
            session.add(
                TeacherPaper(
                    id=paper_id,
                    uploaded_by=uploaded_by,
                    storage_path=storage_path,
                    scheme_storage_path=scheme_storage_path,
                    original_filename=original_filename,
                    content_type=content_type,
                    byte_size=byte_size,
                )
            )
        return paper_id

    def claim_run(self, paper_id: uuid.UUID) -> bool:
        """Atomically move the row to ``processing``; ``True`` iff this caller now owns the run.

        One conditional UPDATE, so two instances (or two threads) racing for
        the same paper cannot both win — the database decides, not a lock
        held in this process. A ``processing`` row is reclaimable only once
        its ``updated_at`` is older than the stale window (a dead run).
        """
        with self._sm.begin() as session:
            return claim_run_in(session, paper_id, stale_after=self._stale_after)

    def set_stage(self, paper_id: uuid.UUID, stage: str) -> None:
        """Move to ``stage`` and clear the counter (``updated_at`` moves — liveness)."""
        self._update(paper_id, stage=stage, progress_index=None, progress_total=None)

    def set_progress(self, paper_id: uuid.UUID, index: int, total: int) -> None:
        """Record the per-stage counter."""
        self._update(paper_id, progress_index=index, progress_total=total)

    def set_metadata(self, paper_id: uuid.UUID, metadata: ExamMetadata) -> None:
        """Cache the detected exam metadata."""
        self._update(paper_id, metadata_json=metadata.model_dump(mode="json"))

    def set_page_crops(self, paper_id: uuid.UUID, crops: list[dict[str, object]]) -> None:
        """Save the per-page crops a teacher's phone capture produced."""
        with self._sm.begin() as session:
            row = session.get(TeacherPaper, paper_id)
            if row is not None:
                row.page_crops = crops

    def set_mark_scheme(self, paper_id: uuid.UUID, scheme: MarkScheme) -> None:
        """Cache the resolved scheme so a regrade need not re-parse."""
        self._update(paper_id, mark_scheme_json=scheme.model_dump(mode="json"))

    def finish(self, paper_id: uuid.UUID, report: AccuracyReport) -> None:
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

        Raises:
            TeacherPaperDeletedError: the paper was deleted or purged while
                this run was in flight; nothing was written.
        """
        with self._sm.begin() as session:
            paper = lock_paper_chain(session, paper_id, include_deleted=True)
            if paper is None or paper.deleted_at is not None:
                raise TeacherPaperDeletedError("This paper was deleted while it was being marked.")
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
            # A regrade replaces the student's attempt (and a first run of a paper in a
            # released batch creates it) in this same transaction.
            session.flush()
            session.refresh(paper)
            sync_released_attempt_in(session, paper, self._attempts())
            # Publications come after the review and attempt rows (v17 §4.1).
            retire_partial_publications_in(session, teacher_paper_id=paper_id)

    def link_class_exam(self, paper_id: uuid.UUID, *, class_id: uuid.UUID, exam_key: str) -> None:
        """Point a class-set upload at its class-exam results. Only the owner's own class.

        Clears a student-paper link: a paper has one results target.
        """
        with self._sm.begin() as session:
            row = session.get(TeacherPaper, paper_id)
            klass = session.get(SchoolClass, class_id)
            if row is None or klass is None or klass.teacher_id != row.uploaded_by:
                raise ResultsLinkError(f"paper {paper_id} cannot link to class {class_id}")
        self._update(
            paper_id,
            result_class_id=class_id,
            result_exam_key=exam_key,
            student_id=None,
            result_attempt_id=None,
        )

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

    def students_taught_by(
        self, teacher_id: uuid.UUID, student_ids: Collection[uuid.UUID]
    ) -> set[uuid.UUID]:
        """Which of ``student_ids`` are enrolled in this teacher's classes."""
        with self._sm() as session:
            return _enrolled_in_uploaders_classes(session, teacher_id, student_ids)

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
        result: list[tuple[uuid.UUID, MatchOutcome]] = []
        with self._sm() as session:
            for row in session.scalars(stmt):
                candidates = tuple(
                    (uuid.UUID(str(c["studentId"])), float(c["score"]))  # type: ignore[index]
                    for c in (row.link_candidates or [])
                )
                best = max((score for _, score in candidates), default=0.0)
                result.append(
                    (
                        row.id,
                        MatchOutcome(
                            row.link_state,  # type: ignore[arg-type]
                            row.student_id,
                            candidates,
                            best,
                            0.0,
                        ),
                    )
                )
        return result

    def record_match(self, paper_id: uuid.UUID, outcome: MatchOutcome) -> str | None:
        """Store a background match; returns the stored state, or ``None`` if nothing was written.

        Nothing is written for a paper that is gone, has no batch, or is already read: one
        conditional ``UPDATE`` matches only a paper not yet read, whose read failed, or (for a
        ``weak`` match) one stored as ``auto`` that must be demoted. ``confirmed`` and
        ``declined`` always stand, and nothing is promoted back to ``auto``.
        The batch, then the paper, are locked in the same order as :meth:`set_student`.
        An auto match is re-checked against the uploader's classes in the same transaction,
        and stored as ``weak`` if another live paper in the batch already holds the student;
        the returned state tells the caller which.
        """
        with self._sm.begin() as session:
            row = self._lock_live_paper(session, paper_id)
            if row is None or row.batch_id is None:
                return None
            if not _can_write_match(row.link_state, outcome.state):
                return None
            state, student_id = outcome.state, outcome.student_id
            if state == "auto" and student_id is not None:
                if not _enrolled_in_uploaders_classes(
                    session, row.uploaded_by, {student_id}, lock=True
                ):
                    raise StudentNotInClassesError(str(paper_id))
                if self._held_in_batch(session, paper_id, row.batch_id, student_id):
                    state, student_id = "weak", None
            else:
                student_id = None
            candidates = [
                {"studentId": str(sid), "score": score} for sid, score in outcome.candidates
            ]
            if student_id is not None:
                try:
                    with session.begin_nested():
                        self._write_match(session, paper_id, state, student_id, candidates)
                except IntegrityError as exc:
                    if not is_batch_student_clash(exc):
                        raise
                    state, student_id = "weak", None
                    self._write_match(session, paper_id, state, student_id, candidates)
            else:
                self._write_match(session, paper_id, state, student_id, candidates)
            return state

    @staticmethod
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
            .values(link_state=state, student_id=student_id, link_candidates=candidates)
        )

    def mark_read_failed(self, paper_id: uuid.UUID) -> None:
        """Note that the cover could not be read; only a paper not yet read."""
        with self._sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(
                    TeacherPaper.id == paper_id,
                    TeacherPaper.deleted_at.is_(None),
                    TeacherPaper.link_state.is_(None),
                )
                .values(link_state="read_failed")
            )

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
        with self._sm.begin() as session:
            row = self._lock_live_paper(session, paper_id, actor_id=actor_id)
            if row is None:
                raise TeacherPaperDeletedError(str(paper_id))
            if row.batch_id is None:
                raise ResultsLinkError(f"paper {paper_id} is not in an upload batch")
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

    def sync_released_attempt(
        self, paper_id: uuid.UUID, attempts: AttemptRepository
    ) -> uuid.UUID | None:
        """Bring the paper's student-visible attempt in line with its state; return its id.

        In one transaction, with the batch then the paper locked (deleted or not), create the
        attempt when the batch is released and the paper is complete, linked and live, replace
        one that no longer matches (another student, or a regrade), and retire one that is no
        longer wanted. ``None`` when no attempt is wanted, or the paper is gone. Idempotent.
        """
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

    def fail(self, paper_id: uuid.UUID, error: str) -> None:
        """Terminal failure, with the reason the console shows."""
        self._update(paper_id, status=UploadStatus.failed, error=error)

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
        )


__all__ = [
    "BatchStudentTakenError",
    "ResultsLinkError",
    "StudentNotInClassesError",
    "TeacherPaperDeletedError",
    "TeacherPaperRepository",
    "TeacherPaperRow",
    "claim_run_in",
    "retire_feature_generations_in",
    "retire_partial_publications_in",
    "teacher_paper_visible",
]
