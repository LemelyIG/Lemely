"""Practice run service: the run payload, flags, resume and summary (redesign L3).

Sits beside :mod:`lemely.db.practice_repo`, which builds and exports a set,
and :mod:`lemely.db.quiz_taking_repo`, which owns the submission and the saved
answers. This module adds what the redesigned run needs:

* :meth:`PracticeRunService.run`: the run payload. Questions, saved answers,
  flags and where to resume.
* :meth:`PracticeRunService.set_flag`: the student's flag on one question.
* :meth:`PracticeRunService.summary`: what the result screen adds.

The run is answered, submitted and marked once, at the end, by
:class:`~lemely.db.quiz_marking_repo.QuizMarkingService`. Nothing here calls a model.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from lemely.core.practice_run import covered_topics, focus_topic, mastery_ratio, resume_index
from lemely.db.models.attempts import Attempt, QuestionResult, WeaknessRecord
from lemely.db.models.engagement import XpEvent
from lemely.db.models.enums import (
    AttemptOrigin,
    QuizKind,
    QuizQuestionStatus,
    QuizSubmissionStatus,
    XpSource,
)
from lemely.db.models.practice_runs import PracticeQuestionState
from lemely.db.models.quizzes import (
    Quiz,
    QuizAnswer,
    QuizAssignment,
    QuizQuestion,
    QuizSubmission,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session, sessionmaker

_OPEN = (QuizSubmissionStatus.not_started, QuizSubmissionStatus.in_progress)


class PracticeRunError(Exception):
    """Base class for practice-run errors."""


class PracticeRunNotFoundError(PracticeRunError):
    """No such assignment, or it is not a practice set (404)."""


class PracticeRunOwnershipError(PracticeRunError):
    """The practice set belongs to another student (403)."""


class PracticeRunValidationError(PracticeRunError):
    """The request cannot be honoured. ``str(exc)`` is a stable code (422)."""


@dataclass(frozen=True, slots=True)
class PracticeRunQuestion:
    question_ref: str
    position: int
    topic: str | None
    question_type: str
    prompt: str
    total_marks: int
    mcq_options: list[str] | None
    answer_text: str | None
    working_text: str | None
    flagged: bool


@dataclass(frozen=True, slots=True)
class PracticeRunRow:
    assignment_id: uuid.UUID
    subject_code: str
    title: str
    focus_topic: str | None
    included_topics: tuple[str, ...]
    submission_status: str
    marks_to_win: int | None
    total_marks: int
    questions: tuple[PracticeRunQuestion, ...]
    resume_index: int


@dataclass(frozen=True, slots=True)
class PracticeMastery:
    topic: str
    before: float | None
    after: float


@dataclass(frozen=True, slots=True)
class PracticeNextTopic:
    topic: str
    marks_lost: int


@dataclass(frozen=True, slots=True)
class PracticeSummaryRow:
    assignment_id: uuid.UUID
    subject_code: str
    marked: bool
    awarded_marks: int | None
    maximum_marks: int | None
    marks_to_win: int | None
    marks_back: int | None
    xp_awarded: int
    focus_topic: str | None
    included_topics: tuple[str, ...]
    question_count: int
    mastery: PracticeMastery | None
    next_topic: PracticeNextTopic | None


class PracticeRunService:
    """The practice run's reads and writes on top of quiz taking and marking."""

    def __init__(self, sessionmaker: sessionmaker[Session]) -> None:
        self._sessionmaker = sessionmaker

    # -- Reads -------------------------------------------------------------

    def require_owned(self, student_id: uuid.UUID | str, assignment_id: uuid.UUID | str) -> None:
        """Validate ownership and kind before opening a quiz-taking submission."""
        with self._sessionmaker() as session:
            _load_owned(session, _as_uuid(student_id), _as_uuid(assignment_id))

    def run(self, student_id: uuid.UUID | str, assignment_id: uuid.UUID | str) -> PracticeRunRow:
        """The whole run payload. Never carries an answer key."""
        student_uuid = _as_uuid(student_id)
        assignment_uuid = _as_uuid(assignment_id)
        with self._sessionmaker() as session:
            _assignment, quiz = _load_owned(session, student_uuid, assignment_uuid)
            questions = _included_questions(session, quiz.id)
            submission = _find_submission(session, assignment_uuid, student_uuid)
            answers, flagged = (
                _answers_and_flags(session, quiz.id, submission.id) if submission else ({}, set())
            )
            topics = _target_topics(quiz, questions)
            marks_to_win = _marks_to_win(session, student_uuid, quiz.subject_code, topics)
            status = (
                submission.status.value if submission else QuizSubmissionStatus.not_started.value
            )
            rows = tuple(
                PracticeRunQuestion(
                    question_ref=qq.question_ref,
                    position=qq.position,
                    topic=qq.topic,
                    question_type=qq.question_type,
                    prompt=qq.prompt,
                    total_marks=qq.total_marks,
                    mcq_options=list(qq.mcq_options) if qq.mcq_options else None,
                    answer_text=answers[qq.id].answer_text if qq.id in answers else None,
                    working_text=answers[qq.id].working_text if qq.id in answers else None,
                    flagged=qq.id in flagged,
                )
                for qq in questions
            )
            return PracticeRunRow(
                assignment_id=assignment_uuid,
                subject_code=quiz.subject_code,
                title=quiz.title,
                focus_topic=focus_topic(
                    list(quiz.included_topics or []), [q.topic for q in questions]
                ),
                included_topics=topics,
                submission_status=status,
                marks_to_win=marks_to_win,
                total_marks=sum(q.total_marks for q in questions),
                questions=rows,
                resume_index=resume_index([_has_answer(answers.get(qq.id)) for qq in questions]),
            )

    def summary(
        self, student_id: uuid.UUID | str, assignment_id: uuid.UUID | str
    ) -> PracticeSummaryRow:
        """What the result screen shows beyond ``GET .../result``.

        Score fields are ``None`` until the submission is marked: never a
        fabricated zero, the same discipline as ``PracticeService.result``.
        Mastery counts every live attempt on the topic, practice attempts included.
        """
        student_uuid = _as_uuid(student_id)
        assignment_uuid = _as_uuid(assignment_id)
        with self._sessionmaker() as session:
            _assignment, quiz = _load_owned(session, student_uuid, assignment_uuid)
            questions = _included_questions(session, quiz.id)
            submission = _find_submission(session, assignment_uuid, student_uuid)
            topics = _target_topics(quiz, questions)
            focus = focus_topic(list(quiz.included_topics or []), [q.topic for q in questions])
            attempt: Attempt | None = None
            if (
                submission is not None
                and submission.status == QuizSubmissionStatus.marked
                and submission.attempt_id is not None
            ):
                attempt = session.get(Attempt, submission.attempt_id)
                if attempt is None:  # pragma: no cover - FK guarantees the row exists
                    raise PracticeRunError(f"Unknown attempt: {submission.attempt_id}")
            if attempt is None:
                # Nothing to report yet: skip the history queries, never fabricate zeros.
                return PracticeSummaryRow(
                    assignment_id=assignment_uuid,
                    subject_code=quiz.subject_code,
                    marked=False,
                    awarded_marks=None,
                    maximum_marks=None,
                    marks_to_win=None,
                    marks_back=None,
                    xp_awarded=0,
                    focus_topic=focus,
                    included_topics=topics,
                    question_count=len(questions),
                    mastery=None,
                    next_topic=None,
                )
            marks_to_win = _marks_to_win(session, student_uuid, quiz.subject_code, topics)
            return PracticeSummaryRow(
                assignment_id=assignment_uuid,
                subject_code=quiz.subject_code,
                marked=True,
                awarded_marks=attempt.awarded_marks,
                maximum_marks=attempt.maximum_marks,
                marks_to_win=marks_to_win,
                marks_back=(
                    min(attempt.awarded_marks, marks_to_win) if marks_to_win is not None else None
                ),
                xp_awarded=_xp_awarded(session, student_uuid, assignment_uuid),
                focus_topic=focus,
                included_topics=topics,
                question_count=len(questions),
                mastery=(
                    _mastery(session, student_uuid, quiz.subject_code, focus, attempt.id)
                    if focus
                    else None
                ),
                next_topic=_next_topic(session, student_uuid, quiz.subject_code, set(topics)),
            )

    # -- Writes ------------------------------------------------------------

    def set_flag(
        self,
        student_id: uuid.UUID | str,
        assignment_id: uuid.UUID | str,
        question_ref: str,
        flagged: bool,
    ) -> bool:
        """Store the student's flag on one question and return it.

        Raises:
            PracticeRunValidationError: ``unknown_question``; ``not_open``.
        """
        student_uuid = _as_uuid(student_id)
        assignment_uuid = _as_uuid(assignment_id)
        with self._sessionmaker() as session, session.begin():
            _assignment, quiz = _load_owned(session, student_uuid, assignment_uuid)
            qq = _included_question(session, quiz.id, question_ref)
            submission = _find_submission(session, assignment_uuid, student_uuid, for_update=True)
            if submission is None or submission.status not in _OPEN:
                raise PracticeRunValidationError("not_open")
            state = session.scalars(
                select(PracticeQuestionState)
                .where(
                    PracticeQuestionState.submission_id == submission.id,
                    PracticeQuestionState.quiz_question_id == qq.id,
                )
                .with_for_update()
            ).first()
            if state is None:
                state = PracticeQuestionState(submission_id=submission.id, quiz_question_id=qq.id)
                session.add(state)
            state.flagged = flagged
            try:
                session.flush()
            except IntegrityError as exc:
                raise PracticeRunValidationError("retry") from exc
            return flagged


# ---------------------------------------------------------------------------
# Module helpers (session-scoped, no commits).
# ---------------------------------------------------------------------------


def _load_owned(
    session: Session, student_uuid: uuid.UUID, assignment_uuid: uuid.UUID
) -> tuple[QuizAssignment, Quiz]:
    """The caller's practice assignment and its quiz.

    Same order as ``PracticeService.result``: 404 if missing, 403 if it is
    someone else's, 404 if it is the caller's but not a practice set.
    """
    assignment = session.get(QuizAssignment, assignment_uuid)
    if assignment is None:
        raise PracticeRunNotFoundError(f"Unknown assignment: {assignment_uuid}")
    if assignment.student_id != student_uuid:
        raise PracticeRunOwnershipError(
            f"Assignment {assignment_uuid} is not assigned to student {student_uuid}"
        )
    quiz = session.get(Quiz, assignment.quiz_id)
    if quiz is None:  # pragma: no cover - FK guarantees the row exists
        raise PracticeRunError(f"Unknown quiz: {assignment.quiz_id}")
    if quiz.kind != QuizKind.practice:
        raise PracticeRunNotFoundError(f"Assignment {assignment_uuid} is not a practice set")
    return assignment, quiz


def _included_questions(session: Session, quiz_id: uuid.UUID) -> list[QuizQuestion]:
    return list(
        session.scalars(
            select(QuizQuestion)
            .where(
                QuizQuestion.quiz_id == quiz_id,
                QuizQuestion.status == QuizQuestionStatus.included,
            )
            .order_by(QuizQuestion.position)
        ).all()
    )


def _included_question(session: Session, quiz_id: uuid.UUID, question_ref: str) -> QuizQuestion:
    qq = session.scalars(
        select(QuizQuestion).where(
            QuizQuestion.quiz_id == quiz_id,
            QuizQuestion.question_ref == question_ref,
            QuizQuestion.status == QuizQuestionStatus.included,
        )
    ).first()
    if qq is None:
        raise PracticeRunValidationError("unknown_question")
    return qq


def _find_submission(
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


def _answers_and_flags(
    session: Session, quiz_id: uuid.UUID, submission_id: uuid.UUID
) -> tuple[dict[uuid.UUID, QuizAnswer], set[uuid.UUID]]:
    """The saved answers and the flagged question ids, each keyed by quiz question id."""
    stmt = (
        select(QuizAnswer, PracticeQuestionState.flagged, QuizQuestion.id)
        .select_from(QuizQuestion)
        .outerjoin(
            QuizAnswer,
            sa.and_(
                QuizAnswer.quiz_question_id == QuizQuestion.id,
                QuizAnswer.submission_id == submission_id,
            ),
        )
        .outerjoin(
            PracticeQuestionState,
            sa.and_(
                PracticeQuestionState.quiz_question_id == QuizQuestion.id,
                PracticeQuestionState.submission_id == submission_id,
            ),
        )
        .where(QuizQuestion.quiz_id == quiz_id, QuizQuestion.status == QuizQuestionStatus.included)
    )
    answers: dict[uuid.UUID, QuizAnswer] = {}
    flagged: set[uuid.UUID] = set()
    for answer, is_flagged, question_id in session.execute(stmt):
        if answer is not None:
            answers[question_id] = answer
        if is_flagged:
            flagged.add(question_id)
    return answers, flagged


def _has_answer(answer: QuizAnswer | None) -> bool:
    """Whether the student saved anything (an answer or working) for the question."""
    return answer is not None and bool(
        (answer.answer_text or "").strip() or (answer.working_text or "").strip()
    )


def _target_topics(quiz: Quiz, questions: Sequence[QuizQuestion]) -> tuple[str, ...]:
    """The topics the set targets: the quiz's own list, else what its questions cover."""
    included = tuple(quiz.included_topics or [])
    return included or covered_topics([q.topic for q in questions])


def _marks_to_win(
    session: Session, student_uuid: uuid.UUID, subject_code: str, topics: Sequence[str]
) -> int | None:
    """What these topics cost on the student's latest paper where they cost anything.

    Only grade-bearing attempts (not quizzes, not deleted). ``None`` when no
    paper ever lost marks on these topics: the screen then counts against the
    set's own total instead.
    """
    if not topics:
        return None
    latest = session.execute(
        select(Attempt.id)
        .join(WeaknessRecord, WeaknessRecord.attempt_id == Attempt.id)
        .where(
            Attempt.user_id == student_uuid,
            Attempt.subject_code == subject_code,
            Attempt.origin != AttemptOrigin.quiz,
            Attempt.deleted_at.is_(None),
            WeaknessRecord.topic.in_(list(topics)),
            WeaknessRecord.lost_marks > 0,
        )
        .order_by(Attempt.recorded_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if latest is None:
        return None
    lost = session.scalars(
        select(WeaknessRecord.lost_marks).where(
            WeaknessRecord.attempt_id == latest,
            WeaknessRecord.topic.in_(list(topics)),
        )
    ).all()
    total = int(sum(lost))
    return total or None


def _mastery(
    session: Session,
    student_uuid: uuid.UUID,
    subject_code: str,
    topic: str,
    attempt_id: uuid.UUID,
) -> PracticeMastery | None:
    """Topic accuracy over every live attempt, before and after this practice attempt."""
    results = session.scalars(
        select(QuestionResult)
        .join(Attempt, Attempt.id == QuestionResult.attempt_id)
        .where(
            Attempt.user_id == student_uuid,
            Attempt.subject_code == subject_code,
            Attempt.deleted_at.is_(None),
            QuestionResult.topic == topic,
            QuestionResult.not_counted.is_(False),
        )
    ).all()
    after = mastery_ratio((r.effective_marks, r.maximum_marks) for r in results)
    if after is None:
        return None
    before = mastery_ratio(
        (r.effective_marks, r.maximum_marks) for r in results if r.attempt_id != attempt_id
    )
    return PracticeMastery(topic=topic, before=before, after=after)


def _next_topic(
    session: Session, student_uuid: uuid.UUID, subject_code: str, exclude: set[str]
) -> PracticeNextTopic | None:
    """The topic with the most net lost marks, outside this set's topics."""
    rows = session.execute(
        select(WeaknessRecord.topic, sa.func.sum(WeaknessRecord.lost_marks))
        .join(Attempt, Attempt.id == WeaknessRecord.attempt_id)
        .where(
            WeaknessRecord.user_id == student_uuid,
            Attempt.subject_code == subject_code,
            Attempt.deleted_at.is_(None),
        )
        .group_by(WeaknessRecord.topic)
    ).all()
    candidates = sorted(
        ((topic, int(lost)) for topic, lost in rows if topic not in exclude and int(lost or 0) > 0),
        key=lambda c: (-c[1], c[0]),
    )
    if not candidates:
        return None
    topic, lost = candidates[0]
    return PracticeNextTopic(topic=topic, marks_lost=lost)


def _xp_awarded(session: Session, student_uuid: uuid.UUID, assignment_uuid: uuid.UUID) -> int:
    """The ``quiz_completed`` XP this set earned. 0 when the daily cap held it back."""
    total = session.scalar(
        select(sa.func.coalesce(sa.func.sum(XpEvent.amount), 0)).where(
            XpEvent.user_id == student_uuid,
            XpEvent.source == XpSource.quiz_completed,
            # Older submit routes stored the raw UUID from the request path.
            sa.func.regexp_replace(sa.func.lower(XpEvent.dedupe_key), r"urn:|uuid:|[{}-]", "", "g")
            == assignment_uuid.hex,
        )
    )
    return int(total or 0)


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise PracticeRunNotFoundError(f"Identifier must be a UUID, got {value!r}") from exc


__all__ = [
    "PracticeMastery",
    "PracticeNextTopic",
    "PracticeRunError",
    "PracticeRunNotFoundError",
    "PracticeRunOwnershipError",
    "PracticeRunQuestion",
    "PracticeRunRow",
    "PracticeRunService",
    "PracticeRunValidationError",
    "PracticeSummaryRow",
]
