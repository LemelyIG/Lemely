"""Student quiz-taking service: assignment discovery, take, answer, submit.

P3.5 chunk E, ``docs/quiz-model.md`` §1.6/§1.7/§1.8, UI-spec §S-26. A separate
service from :class:`~lemely.db.quiz_repo.QuizService` on purpose: quiz
*building* is scoped by ``teacher_id`` ownership; quiz *taking* is scoped by
class **enrolment** — a different tenancy axis entirely, with its own
:class:`ClassEnrollment` seam (:meth:`~lemely.db.class_repo.ClassService.enrolled_class_ids`)
and its own writes (``quiz_submissions``/``quiz_answers``). Mixing the two
into one service would mean every method carries a "which axis am I scoped
on" flag; two services with two narrow contracts is the one-rule-one-place
discipline this codebase has already paid for three times (D3.3/D3.4/D3.5).

**Open / overdue semantics — there is no ``opens_at`` column.**

* ``closed``: the quiz's own status is ``closed``/``archived``, **or**
  ``closes_at`` has passed. A closed assignment cannot be started, saved to,
  or submitted — every mutating method below checks this first.
* ``overdue``: ``due_at`` has passed and the assignment is not closed.
  Overdue is a *flag*, not a block (UI-spec §1.4: "flags are signals, not
  verdicts") — a late-but-not-yet-closed submission is still accepted and
  simply carries the flag.
* S-26's "not yet open" state has no backing column: an assignment does not
  exist until the teacher creates it, so there is nothing to be "not yet
  open" *of*. Do not invent a column for this; the UI state is reachable
  purely from "no assignment found" (404).

**Lazy submission creation (§1.7).** ``quiz_submissions`` rows are never
pre-seeded at assignment time; :meth:`QuizTakingService.get_take` creates one
on first *open* — and only when the quiz is not closed — setting
``status=in_progress``/``started_at``. A second open of the same assignment
must not create a second row or reset ``started_at``; the unique index
``uq_quiz_submissions`` is the backstop, the check-then-create in
:meth:`get_take`/:meth:`save_answer` is the primary path.

**Clock injection.** Both ``now`` comparisons (open/overdue) and the
timestamps this service writes go through an injected zero-arg ``now``
callable (mirrors :class:`~lemely.auth.otp.OtpStore`'s ``clock`` parameter),
so open/overdue/lazy-creation behaviour is testable without sleeping or
mutating the wall clock.

**Never serialises marking material.** ``model_answer``, ``mark_scheme_points``,
and ``mcq_answer`` are never read into any row this service returns — see
:class:`QuizTakeQuestionRow`'s field list, which is a strict subset of
:class:`~lemely.db.quiz_repo.QuizQuestionRow`'s. This is the one way this
chunk can leak answers to a student; keep the field list a subset by
construction, not by remembering to omit three fields at the DTO layer.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from lemely.db.models.enums import QuizKind, QuizQuestionStatus, QuizStatus, QuizSubmissionStatus
from lemely.db.models.orgs import SchoolClass
from lemely.db.models.practice_runs import (
    PracticeCheckStatus,
    PracticeQuestionState,
)
from lemely.db.models.quizzes import Quiz, QuizAnswer, QuizAssignment, QuizQuestion, QuizSubmission
from lemely.db.models.users import User

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.difficulty import Band
    from lemely.db.class_repo import ClassService


class QuizTakingError(Exception):
    """Base class for student quiz-taking failures."""


class QuizTakingNotFoundError(QuizTakingError):
    """No assignment exists for the supplied id, anywhere (→ 404)."""


class QuizTakingOwnershipError(QuizTakingError):
    """The assignment exists but the caller is not enrolled in its class (→ 403)."""


class QuizTakingValidationError(QuizTakingError):
    """The requested action is not valid for this assignment/submission (→ 422)."""


def _utcnow() -> datetime:
    """Default clock: aware UTC now. Production wiring only — tests inject their own."""
    return datetime.now(UTC)


_STUDENT_ASSIGNED_KINDS = (QuizKind.practice, QuizKind.study_plan)
"""The positive allowlist :meth:`QuizTakingService._student_assigned_rows` narrows on.

Deliberately excludes ``QuizKind.placement`` — a placement test is governed
by its own S-03/S-04/S-05 flow, not the assigned-work list
(``test_a_placement_quiz_is_not_an_assigned_quiz`` pins this). Never written
as ``!= QuizKind.teacher``: that form fails open the day a fifth kind is
added (D4.6 §3)."""


@dataclass(frozen=True, slots=True)
class AssignedQuizRow:
    """One row of ``GET /api/student/quizzes`` — an assignment the student can see."""

    assignment_id: uuid.UUID
    quiz_title: str
    subject_code: str
    class_name: str | None
    """``None`` for a class-less assignment (a placement/practice quiz targeted
    directly at the student, D4.6 §3). S-04 renders the absence — it must not be
    flattened to an empty string, which reads as a class whose name is blank."""
    teacher_name: str | None
    """``None`` for a student-owned quiz, which has no teacher. See ``class_name``."""
    assigned_at: datetime
    due_at: datetime | None
    closes_at: datetime | None
    question_count: int
    """``included`` questions only."""
    time_limit_minutes: int | None
    submission_status: QuizSubmissionStatus
    is_open: bool
    is_overdue: bool


@dataclass(frozen=True, slots=True)
class QuizTakeQuestionRow:
    """One question in the take payload (S-26).

    A strict subset of :class:`~lemely.db.quiz_repo.QuizQuestionRow` — no
    ``model_answer``, ``mark_scheme_points``, or ``mcq_answer`` field exists
    here at all, so there is nothing to accidentally serialise (see module
    docstring).
    """

    id: uuid.UUID
    question_ref: str
    position: int
    topic: str | None
    difficulty: Band
    question_type: str
    prompt: str
    total_marks: int
    mcq_options: list[str] | None
    answer_text: str | None
    working_text: str | None
    answered_at: datetime | None


@dataclass(frozen=True, slots=True)
class QuizTakeHeader:
    """The take payload's header block (S-26: teacher, class, due date, ...)."""

    quiz_title: str
    subject_code: str
    class_name: str | None
    """``None`` for a class-less assignment — see :class:`AssignedQuizRow`."""
    teacher_name: str | None
    """``None`` for a student-owned quiz — see :class:`AssignedQuizRow`."""
    due_at: datetime | None
    closes_at: datetime | None
    time_limit_minutes: int | None
    submission_status: QuizSubmissionStatus
    is_open: bool
    is_overdue: bool
    unanswered_count: int


@dataclass(frozen=True, slots=True)
class QuizTakeDetail:
    """Full response for ``GET /api/student/quizzes/{assignment_id}``."""

    header: QuizTakeHeader
    questions: list[QuizTakeQuestionRow]


@dataclass(frozen=True, slots=True)
class QuizAnswerRow:
    """Response for a single answer auto-save."""

    question_ref: str
    answer_text: str | None
    working_text: str | None
    answered_at: datetime | None


@dataclass(frozen=True, slots=True)
class SubmitResultRow:
    """Response for ``POST /api/student/quizzes/{assignment_id}/submit``.

    ``attempt_id`` stays NULL on the underlying row and the status stops at
    ``submitted`` — chunk F's ``QuizMarkingService`` is what advances it to
    ``marked``. Nothing here stubs, fakes, or pre-empts that.

    ``submission_id`` (P3.5 chunk F1) is not part of the wire response — the
    router does not serialise it — it exists so the web layer can hand this
    submission straight to ``QuizMarkingService.mark_submission`` without a
    second query to re-derive which row :meth:`QuizTakingService.submit` just
    located, keeping this repository the single place that resolves
    "(student, assignment) -> submission".
    """

    submission_id: uuid.UUID
    submission_status: QuizSubmissionStatus
    answered_count: int
    unanswered_count: int
    subject_code: str
    """The submitted quiz's subject (P5.2 chunk B) — not part of the wire
    response (the router does not serialise it, mirroring ``submission_id``
    above); it exists so the web layer can award ``quiz_completed`` XP with
    the right subject attribution (D5.1 §7/D5.2) without a second query."""


class QuizTakingService:
    """Student-side quiz discovery/take/save/submit. Scoped by enrolment, not ownership.

    Constructed with a ``sessionmaker``, the same :class:`~lemely.db.class_repo.ClassService`
    singleton every other portal service composes (for
    :meth:`~lemely.db.class_repo.ClassService.enrolled_class_ids` — the single
    seam every method here uses to answer "is this student in this
    assignment's class"), and an injectable clock.
    """

    def __init__(
        self,
        sessionmaker: sessionmaker[Session],
        class_service: ClassService,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        """Wire the service to its collaborators and clock."""
        self._sessionmaker = sessionmaker
        self._class_service = class_service
        self._now = now

    # -- Discovery ----------------------------------------------------------

    def list_assigned(self, student_id: uuid.UUID | str) -> list[AssignedQuizRow]:
        """Assignments the student can see: class quizzes, plus their own practice/study-plan sets.

        Two independently owner-scoped queries, never one query narrowed by
        ``kind`` alone (D4.6 §3 — the site that section explicitly deferred
        to P4.5). :meth:`_class_assigned_rows` is unchanged from P3.5/P4.4:
        ``QuizAssignment.class_id IN (:enrolled)``, which already excludes a
        NULL-``class_id`` placement/practice/study-plan row by SQL
        three-valued logic (``NULL IN (...)`` is NULL, never true).
        :meth:`_student_assigned_rows` is the new branch, scoped by
        ``QuizAssignment.student_id == caller`` and narrowed by a
        **positive** ``kind IN (...)`` allowlist
        (:data:`_STUDENT_ASSIGNED_KINDS`) — never ``kind != 'teacher'``,
        which would surface a placement quiz here too and fail open the day
        a fifth kind is added. ``placement`` is deliberately absent from
        that allowlist: a placement test is governed by its own
        S-03/S-04/S-05 flow, not this assigned-work list
        (``test_a_placement_quiz_is_not_an_assigned_quiz`` pins this).

        Only quizzes whose status is ``assigned`` or ``closed`` are included
        — a ``draft``/``archived`` quiz was never (or is no longer) a live
        assignment. Newest assigned first, across both branches.
        """
        student_uuid = _as_uuid(student_id)
        now = self._now()
        with self._sessionmaker() as session:
            rows = self._class_assigned_rows(session, student_uuid, now)
            rows.extend(self._student_assigned_rows(session, student_uuid, now))
            rows.sort(key=lambda row: row.assigned_at, reverse=True)
            return rows

    def _class_assigned_rows(
        self, session: Session, student_uuid: uuid.UUID, now: datetime
    ) -> list[AssignedQuizRow]:
        """Assignments for classes the student is enrolled in."""
        class_ids = self._class_service.enrolled_class_ids(student_uuid)
        if not class_ids:
            return []
        stmt = (
            select(QuizAssignment, Quiz, SchoolClass, User)
            .join(Quiz, Quiz.id == QuizAssignment.quiz_id)
            .join(SchoolClass, SchoolClass.id == QuizAssignment.class_id)
            .join(User, User.id == Quiz.teacher_id)
            .where(
                QuizAssignment.class_id.in_(class_ids),
                Quiz.status.in_((QuizStatus.assigned, QuizStatus.closed)),
            )
            .order_by(QuizAssignment.assigned_at.desc())
        )
        return [
            self._to_assigned_row(
                session,
                assignment,
                quiz,
                student_uuid,
                now,
                class_name=school_class.name,
                teacher_name=_display_name(teacher),
            )
            for assignment, quiz, school_class, teacher in session.execute(stmt).all()
        ]

    def _student_assigned_rows(
        self, session: Session, student_uuid: uuid.UUID, now: datetime
    ) -> list[AssignedQuizRow]:
        """The caller's own practice/study-plan sets (P4.5).

        Never placement — see :meth:`list_assigned`'s docstring.
        """
        stmt = (
            select(QuizAssignment, Quiz)
            .join(Quiz, Quiz.id == QuizAssignment.quiz_id)
            .where(
                QuizAssignment.student_id == student_uuid,
                Quiz.kind.in_(_STUDENT_ASSIGNED_KINDS),
                Quiz.status.in_((QuizStatus.assigned, QuizStatus.closed)),
            )
            .order_by(QuizAssignment.assigned_at.desc())
        )
        return [
            self._to_assigned_row(
                session, assignment, quiz, student_uuid, now, class_name=None, teacher_name=None
            )
            for assignment, quiz in session.execute(stmt).all()
        ]

    def _to_assigned_row(
        self,
        session: Session,
        assignment: QuizAssignment,
        quiz: Quiz,
        student_uuid: uuid.UUID,
        now: datetime,
        *,
        class_name: str | None,
        teacher_name: str | None,
    ) -> AssignedQuizRow:
        question_count = self._included_question_count(session, quiz.id)
        submission = self._find_submission(session, assignment.id, student_uuid)
        closed = quiz_is_closed(quiz.status, assignment.closes_at, now)
        return AssignedQuizRow(
            assignment_id=assignment.id,
            quiz_title=quiz.title,
            subject_code=quiz.subject_code,
            class_name=class_name,
            teacher_name=teacher_name,
            assigned_at=assignment.assigned_at,
            due_at=assignment.due_at,
            closes_at=assignment.closes_at,
            question_count=question_count,
            time_limit_minutes=quiz.time_limit_minutes,
            submission_status=(
                submission.status if submission else QuizSubmissionStatus.not_started
            ),
            is_open=not closed,
            is_overdue=_is_overdue(assignment.due_at, closed, now),
        )

    # -- Take (S-26) ----------------------------------------------------------

    def get_take(
        self, student_id: uuid.UUID | str, assignment_id: uuid.UUID | str
    ) -> QuizTakeDetail:
        """The take payload: header + every ``included`` question, in order.

        Lazily creates the ``quiz_submissions`` row on first open
        (``status=in_progress``, ``started_at=now``) — only when the quiz is
        not closed. A second open of the same assignment reuses the existing
        row untouched (no reset of ``started_at``). A closed quiz is returned
        read-only: no row is created or advanced.

        Raises:
            QuizTakingNotFoundError: No assignment exists with
                ``assignment_id``, anywhere (404).
            QuizTakingOwnershipError: The assignment belongs to another
                student, or to a class the caller is not enrolled in (403).
        """
        student_uuid = _as_uuid(student_id)
        assignment_uuid = _as_uuid(assignment_id)
        now = self._now()
        with self._sessionmaker() as session, session.begin():
            assignment = self._load_permitted(session, student_uuid, assignment_uuid)
            quiz = self._require_quiz(session, assignment.quiz_id)
            # Both are absent on a student-owned assignment (D4.6 §3): placement
            # has no class and no teacher. Resolve each only when its id is set,
            # and carry the absence through as None rather than as a blank name.
            school_class = None
            if assignment.class_id is not None:
                school_class = session.get(SchoolClass, assignment.class_id)
                if school_class is None:  # pragma: no cover - FK guarantees the row exists
                    raise QuizTakingError(f"Unknown class: {assignment.class_id}")
            teacher = session.get(User, quiz.teacher_id) if quiz.teacher_id is not None else None

            closed = quiz_is_closed(quiz.status, assignment.closes_at, now)
            submission = self._find_submission(
                session, assignment_uuid, student_uuid, for_update=True
            )
            if submission is None and not closed:
                submission = self._create_submission(session, assignment_uuid, student_uuid, now)

            questions = session.scalars(
                select(QuizQuestion)
                .where(
                    QuizQuestion.quiz_id == quiz.id,
                    QuizQuestion.status == QuizQuestionStatus.included,
                )
                .order_by(QuizQuestion.position)
            ).all()
            answers_by_question: dict[uuid.UUID, QuizAnswer] = {}
            if submission is not None:
                answers_by_question = {
                    a.quiz_question_id: a
                    for a in session.scalars(
                        select(QuizAnswer).where(QuizAnswer.submission_id == submission.id)
                    ).all()
                }

            question_rows: list[QuizTakeQuestionRow] = []
            unanswered = 0
            for q in questions:
                answer = answers_by_question.get(q.id)
                answer_text = answer.answer_text if answer is not None else None
                if not answer_text:
                    unanswered += 1
                question_rows.append(
                    QuizTakeQuestionRow(
                        id=q.id,
                        question_ref=q.question_ref,
                        position=q.position,
                        topic=q.topic,
                        difficulty=q.difficulty.value,
                        question_type=q.question_type,
                        prompt=q.prompt,
                        total_marks=q.total_marks,
                        mcq_options=list(q.mcq_options) if q.mcq_options is not None else None,
                        answer_text=answer_text,
                        working_text=answer.working_text if answer is not None else None,
                        answered_at=answer.answered_at if answer is not None else None,
                    )
                )

            submission_status = (
                submission.status if submission is not None else QuizSubmissionStatus.not_started
            )
            header = QuizTakeHeader(
                quiz_title=quiz.title,
                subject_code=quiz.subject_code,
                class_name=school_class.name if school_class is not None else None,
                teacher_name=_display_name(teacher) if teacher is not None else None,
                due_at=assignment.due_at,
                closes_at=assignment.closes_at,
                time_limit_minutes=quiz.time_limit_minutes,
                submission_status=submission_status,
                is_open=not closed,
                is_overdue=_is_overdue(assignment.due_at, closed, now),
                unanswered_count=unanswered,
            )
            return QuizTakeDetail(header=header, questions=question_rows)

    # -- Answer autosave --------------------------------------------------------

    def save_answer(
        self,
        student_id: uuid.UUID | str,
        assignment_id: uuid.UUID | str,
        question_ref: str,
        *,
        answer_text: str | None = None,
        working_text: str | None = None,
    ) -> QuizAnswerRow:
        """Upsert one answer, keyed by the stable ``question_ref``.

        ``answer_text``/``working_text`` left as ``None`` (omitted from the
        request) leave the stored value untouched — the same "omission vs
        explicit clear" convention :meth:`~lemely.db.quiz_repo.QuizService.patch_draft`
        uses; pass ``""`` to explicitly clear a field. Creates the submission
        row if the student saves without a prior :meth:`get_take` call.

        Raises:
            QuizTakingNotFoundError: No assignment exists with
                ``assignment_id`` (404).
            QuizTakingOwnershipError: The student is not enrolled in the
                assignment's class (403).
            QuizTakingValidationError: The quiz is closed (422); the
                submission is already ``submitted``/``marked`` (422); or
                ``question_ref`` is not an ``included`` question of this
                quiz (422).
        """
        student_uuid = _as_uuid(student_id)
        assignment_uuid = _as_uuid(assignment_id)
        now = self._now()
        with self._sessionmaker() as session, session.begin():
            assignment = self._load_permitted(session, student_uuid, assignment_uuid)
            quiz = self._require_quiz(session, assignment.quiz_id)
            if quiz_is_closed(quiz.status, assignment.closes_at, now):
                raise QuizTakingValidationError(
                    f"Assignment {assignment_uuid} is closed; answers can no longer be saved"
                )
            qq = session.scalars(
                select(QuizQuestion).where(
                    QuizQuestion.quiz_id == quiz.id,
                    QuizQuestion.question_ref == question_ref,
                    QuizQuestion.status == QuizQuestionStatus.included,
                )
            ).first()
            if qq is None:
                raise QuizTakingValidationError(
                    f"No included question {question_ref!r} on this quiz"
                )
            submission = self._find_submission(
                session, assignment_uuid, student_uuid, for_update=True
            )
            if submission is None:
                submission = self._create_submission(session, assignment_uuid, student_uuid, now)
            elif submission.status in (QuizSubmissionStatus.submitted, QuizSubmissionStatus.marked):
                raise QuizTakingValidationError(
                    f"Submission is {submission.status.value}; answers can no longer be saved"
                )
            elif quiz.kind == QuizKind.practice:
                check = session.scalars(
                    select(PracticeQuestionState)
                    .where(
                        PracticeQuestionState.submission_id == submission.id,
                        PracticeQuestionState.quiz_question_id == qq.id,
                    )
                    .with_for_update()
                ).first()
                if check is not None:
                    if check.is_stale(now) or check.holds_unscored_result():
                        check.retire_check()
                    elif check.check_status in (
                        PracticeCheckStatus.checked,
                        PracticeCheckStatus.checking,
                    ):
                        raise QuizTakingValidationError(
                            f"Question {question_ref!r} has been checked; its answer is locked"
                        )

            answer = upsert_quiz_answer(
                session,
                submission.id,
                qq.id,
                now,
                answer_text=answer_text,
                working_text=working_text,
            )
            try:
                session.flush()
            except IntegrityError as exc:
                # Backstop only (uq_quiz_answers): the select-then-insert
                # above is the primary path.
                raise QuizTakingValidationError(
                    f"Answer for {question_ref!r} already exists; retry the save"
                ) from exc
            return QuizAnswerRow(
                question_ref=question_ref,
                answer_text=answer.answer_text,
                working_text=answer.working_text,
                answered_at=answer.answered_at,
            )

    # -- Submit -----------------------------------------------------------------

    def submit(
        self,
        student_id: uuid.UUID | str,
        assignment_id: uuid.UUID | str,
        *,
        before_commit: Callable[[Session, uuid.UUID], None] | None = None,
    ) -> SubmitResultRow:
        """Submit: ``status=submitted``, ``submitted_at`` set. No marking here.

        ``attempt_id`` stays NULL and the status stops at ``submitted`` —
        chunk F's ``QuizMarkingService`` is what advances it to ``marked``.
        A late-but-not-yet-closed submission is accepted (overdue is a flag,
        not a block, per module docstring); a closed assignment or a second
        submit is rejected.

        ``before_commit(session, submission_id)`` runs in the submit's transaction after the
        status change (the marking hold is placed there): the submit and its hold commit
        together, and an exception from it rolls the submit back and propagates.

        Raises:
            QuizTakingNotFoundError: No assignment exists with
                ``assignment_id`` (404).
            QuizTakingOwnershipError: The student is not enrolled in the
                assignment's class (403).
            QuizTakingValidationError: No submission exists yet to submit,
                it is already ``submitted``/``marked``, or the quiz is
                closed (422).
        """
        student_uuid = _as_uuid(student_id)
        assignment_uuid = _as_uuid(assignment_id)
        now = self._now()
        with self._sessionmaker() as session, session.begin():
            assignment = self._load_permitted(session, student_uuid, assignment_uuid)
            quiz = self._require_quiz(session, assignment.quiz_id)
            submission = self._find_submission(
                session, assignment_uuid, student_uuid, for_update=True
            )
            if submission is None:
                raise QuizTakingValidationError(
                    f"No submission exists for assignment {assignment_uuid}; open the quiz first"
                )
            if submission.status in (QuizSubmissionStatus.submitted, QuizSubmissionStatus.marked):
                raise QuizTakingValidationError(f"Submission is already {submission.status.value}")
            if quiz_is_closed(quiz.status, assignment.closes_at, now):
                raise QuizTakingValidationError(
                    f"Assignment {assignment_uuid} is closed; it can no longer be submitted"
                )
            if quiz.kind == QuizKind.practice:
                checks = session.scalars(
                    select(PracticeQuestionState)
                    .where(
                        PracticeQuestionState.submission_id == submission.id,
                        PracticeQuestionState.check_status == PracticeCheckStatus.checking,
                    )
                    .with_for_update()
                )
                for check in checks:
                    if not check.is_stale(now):
                        raise QuizTakingValidationError(
                            "An answer is still being checked. Wait for it to finish and try again."
                        )
                    check.retire_check()
            submission.status = QuizSubmissionStatus.submitted
            submission.submitted_at = now
            session.flush()
            if before_commit is not None:
                before_commit(session, submission.id)

            total = self._included_question_count(session, quiz.id)
            answered = (
                session.scalar(
                    select(func.count())
                    .select_from(QuizAnswer)
                    .join(QuizQuestion, QuizQuestion.id == QuizAnswer.quiz_question_id)
                    .where(
                        QuizAnswer.submission_id == submission.id,
                        QuizQuestion.status == QuizQuestionStatus.included,
                        QuizAnswer.answer_text.is_not(None),
                        QuizAnswer.answer_text != "",
                    )
                )
                or 0
            )
            return SubmitResultRow(
                submission_id=submission.id,
                submission_status=submission.status,
                answered_count=int(answered),
                unanswered_count=total - int(answered),
                subject_code=quiz.subject_code,
            )

    # -- Internals ----------------------------------------------------------

    def _load_permitted(
        self, session: Session, student_uuid: uuid.UUID, assignment_uuid: uuid.UUID
    ) -> QuizAssignment:
        """Load an assignment the student may take, by whichever target column is set.

        ``quiz_assignments`` carries an XOR CHECK (D4.6 §1) so exactly one of
        ``student_id``/``class_id`` is populated: a direct-to-student
        assignment (placement, and later practice/study-plan) or a
        class assignment. The branch is selected by which one it is, never by
        ``kind`` — ``kind`` is a label, ownership is the filter (D4.6 §3).

        Fail-closed by construction: there are exactly two ``return``
        statements, one guarded by an equality on ``student_id`` and one by
        membership in the enrolled class set, and no trailing fallthrough.

        The 403-vs-404 split every owner-scoped route uses is preserved: an
        assignment id that maps to nothing anywhere is a 404; one that exists
        but belongs to someone else is a 403 — never data, mirroring
        :class:`~lemely.db.class_repo.ClassService`'s accepted
        existence-oracle trade-off.
        """
        assignment = session.get(QuizAssignment, assignment_uuid)
        if assignment is None:
            raise QuizTakingNotFoundError(f"Unknown assignment: {assignment_uuid}")
        if assignment.student_id is not None:
            if assignment.student_id != student_uuid:
                raise QuizTakingOwnershipError(
                    f"Assignment {assignment_uuid} is not assigned to student {student_uuid}"
                )
            return assignment
        enrolled_ids = self._class_service.enrolled_class_ids(student_uuid)
        if assignment.class_id in enrolled_ids:
            return assignment
        raise QuizTakingOwnershipError(
            f"Student {student_uuid} is not enrolled in class {assignment.class_id}"
        )

    def _require_quiz(self, session: Session, quiz_id: uuid.UUID) -> Quiz:
        """Load a quiz by id, defensively.

        A ``QuizAssignment.quiz_id`` FK guarantees the row exists, but the
        checked accessor keeps this module ``assert``-free (production code,
        not a test) rather than trusting that invariant silently.
        """
        quiz = session.get(Quiz, quiz_id)
        if quiz is None:  # pragma: no cover - FK guarantees the row exists
            raise QuizTakingError(f"Unknown quiz: {quiz_id}")
        return quiz

    def _find_submission(
        self,
        session: Session,
        assignment_uuid: uuid.UUID,
        student_uuid: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> QuizSubmission | None:
        stmt = select(QuizSubmission).where(
            QuizSubmission.assignment_id == assignment_uuid,
            QuizSubmission.student_id == student_uuid,
        )
        if for_update:
            stmt = stmt.with_for_update()
        return session.scalars(stmt).first()

    def _create_submission(
        self,
        session: Session,
        assignment_uuid: uuid.UUID,
        student_uuid: uuid.UUID,
        now: datetime,
    ) -> QuizSubmission:
        """Insert the lazily-created submission row (§1.7).

        The caller already ran :meth:`_find_submission` with
        ``for_update=True`` inside the same transaction immediately before
        this is called, so under normal (single-writer-per-row) operation
        this insert cannot race — ``uq_quiz_submissions`` remains the schema
        backstop, but recovering from its violation here would require
        rolling back and re-entering the caller's transaction, which is not
        worth the complexity for a case this design already serializes
        against.
        """
        submission = QuizSubmission(
            assignment_id=assignment_uuid,
            student_id=student_uuid,
            status=QuizSubmissionStatus.in_progress,
            started_at=now,
        )
        session.add(submission)
        session.flush()
        return submission

    def _included_question_count(self, session: Session, quiz_id: uuid.UUID) -> int:
        return (
            session.scalar(
                select(func.count())
                .select_from(QuizQuestion)
                .where(
                    QuizQuestion.quiz_id == quiz_id,
                    QuizQuestion.status == QuizQuestionStatus.included,
                )
            )
            or 0
        )


def upsert_quiz_answer(
    session: Session,
    submission_id: uuid.UUID,
    question_id: uuid.UUID,
    now: datetime,
    *,
    answer_text: str | None,
    working_text: str | None,
) -> QuizAnswer:
    """Save an answer with the submission already locked; None leaves a field unchanged."""
    answer = session.scalars(
        select(QuizAnswer)
        .where(
            QuizAnswer.submission_id == submission_id,
            QuizAnswer.quiz_question_id == question_id,
        )
        .with_for_update()
    ).first()
    if answer is None:
        answer = QuizAnswer(submission_id=submission_id, quiz_question_id=question_id)
        session.add(answer)
    if answer_text is not None:
        answer.answer_text = answer_text
    if working_text is not None:
        answer.working_text = working_text
    answer.answered_at = now
    return answer


def quiz_is_closed(quiz_status: QuizStatus, closes_at: datetime | None, now: datetime) -> bool:
    """§'s open/overdue semantics: closed = quiz.status terminal OR ``closes_at`` passed."""
    if quiz_status in (QuizStatus.closed, QuizStatus.archived):
        return True
    return closes_at is not None and closes_at < now


def _is_overdue(due_at: datetime | None, closed: bool, now: datetime) -> bool:
    """A flag, not a block: ``due_at`` passed and the assignment is not closed."""
    if closed or due_at is None:
        return False
    return due_at < now


def _display_name(user: User | None) -> str:
    if user is None:  # pragma: no cover - defensive, FK guarantees a row
        return ""
    return user.display_name or user.email


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    """Coerce a str/UUID to :class:`uuid.UUID`, raising ``ValueError`` if invalid."""
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Identifier must be a UUID, got {value!r}") from exc


__all__ = [
    "AssignedQuizRow",
    "QuizAnswerRow",
    "QuizTakeDetail",
    "QuizTakeHeader",
    "QuizTakeQuestionRow",
    "QuizTakingError",
    "QuizTakingNotFoundError",
    "QuizTakingOwnershipError",
    "QuizTakingService",
    "QuizTakingValidationError",
    "SubmitResultRow",
]
