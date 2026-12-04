"""Practice run service: the per-question check, flags, resume and summary (redesign L3).

Sits beside :mod:`lemely.db.practice_repo`, which builds and exports a set,
and :mod:`lemely.db.quiz_taking_repo`, which owns the submission and the saved
answers. This module adds what the redesigned run needs:

* :meth:`PracticeRunService.run`: the run payload. Questions, saved answers,
  flags, each question's check, the combo, marks won back and where to resume.
* :meth:`PracticeRunService.begin_check` and :meth:`perform_check`: mark one
  answer through the existing :func:`~lemely.io.correction_ai.correct_paper`,
  on a one-question scheme built exactly as the final submit builds it. The
  stored ``CorrectedQuestion`` is reused by
  :meth:`~lemely.db.quiz_marking_repo.QuizMarkingService.mark_submission`, so
  no answer is marked twice.
* :meth:`set_flag`, :meth:`get_check` and :meth:`summary` (Task 6).

As in :mod:`lemely.db.quiz_marking_repo`, the model call never runs inside an
open DB session. Every check runs inside the injected cost scope, and its
cost is stored on the row and logged as ``practice_check_cost``.
"""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from lemely.core.practice_run import (
    CheckPoint,
    check_points,
    combo_stats,
    covered_topics,
    focus_topic,
    mastery_ratio,
    resume_index,
)
from lemely.core.schemas import ExtractedAnswer, ExtractedAnswers, marker_scored
from lemely.db.models.attempts import Attempt, QuestionResult, WeaknessRecord
from lemely.db.models.engagement import XpEvent
from lemely.db.models.enums import (
    AttemptOrigin,
    QuizKind,
    QuizQuestionStatus,
    QuizSubmissionStatus,
    XpSource,
)
from lemely.db.models.practice_runs import (
    CHECK_STALE_AFTER,
    PracticeCheckStatus,
    PracticeQuestionState,
)
from lemely.db.models.quizzes import (
    Quiz,
    QuizAnswer,
    QuizAssignment,
    QuizQuestion,
    QuizSubmission,
)
from lemely.db.quiz_marking_repo import build_quiz_mark_scheme, quiz_question_to_scheme_question
from lemely.db.quiz_taking_repo import quiz_is_closed, upsert_quiz_answer
from lemely.io.correction_ai import correct_paper
from lemely.runtime.config import MarkingOptions

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from contextlib import AbstractContextManager

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.gemini import GeminiClient

log = structlog.get_logger(__name__)

_LOCKED = (PracticeCheckStatus.checking, PracticeCheckStatus.checked)
CHECK_ATTEMPT_LIMIT = 3
_OPEN = (QuizSubmissionStatus.not_started, QuizSubmissionStatus.in_progress)


def _utcnow() -> datetime:
    return datetime.now(UTC)


@contextlib.contextmanager
def _no_cost_scope(_key: str) -> Iterator[dict[str, float]]:
    yield {}


class PracticeRunError(Exception):
    """Base class for practice-run errors."""


class PracticeRunNotFoundError(PracticeRunError):
    """No such assignment, or it is not a practice set (404)."""


class PracticeRunOwnershipError(PracticeRunError):
    """The practice set belongs to another student (403)."""


class PracticeRunValidationError(PracticeRunError):
    """The request cannot be honoured. ``str(exc)`` is a stable code (422)."""


class PracticeRunLimitError(PracticeRunError):
    """The question has used all its model checks; ``str(exc)`` is ``check_limit_reached`` (429)."""


@dataclass(frozen=True, slots=True)
class PracticeCheckRow:
    question_ref: str
    status: str
    awarded_marks: int | None
    maximum_marks: int
    points: tuple[CheckPoint, ...]
    correct_option: str | None
    feedback: str | None
    needs_teacher_review: bool
    failed: bool
    combo: int
    best_combo: int
    won_marks: int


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
    check: PracticeCheckRow | None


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
    combo: int
    best_combo: int
    won_marks: int
    resume_index: int


@dataclass(frozen=True, slots=True)
class CheckJob:
    state_id: uuid.UUID
    start: bool
    is_mcq: bool
    started_at: datetime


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
    best_combo: int
    xp_awarded: int
    focus_topic: str | None
    included_topics: tuple[str, ...]
    question_count: int
    mastery: PracticeMastery | None
    next_topic: PracticeNextTopic | None


@dataclass(frozen=True, slots=True)
class _RunStats:
    combo: int
    best_combo: int
    won_marks: int


class PracticeRunService:
    """The practice run's reads and writes on top of quiz taking and marking."""

    def __init__(
        self,
        sessionmaker: sessionmaker[Session],
        gemini_client: GeminiClient | None,
        *,
        marking_options: MarkingOptions | None = None,
        cost_scope: Callable[[str], AbstractContextManager[dict[str, float]]] | None = None,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._gemini_client = gemini_client
        self._marking_options = marking_options or MarkingOptions()
        self._cost_scope = cost_scope or _no_cost_scope
        self._now = now

    # -- Reads -------------------------------------------------------------

    def require_owned(self, student_id: uuid.UUID | str, assignment_id: uuid.UUID | str) -> None:
        """Validate ownership and kind before opening a quiz-taking submission."""
        with self._sessionmaker() as session:
            _load_owned(session, _as_uuid(student_id), _as_uuid(assignment_id))

    def run(self, student_id: uuid.UUID | str, assignment_id: uuid.UUID | str) -> PracticeRunRow:
        """The whole run payload. Never carries an answer key for an unchecked question."""
        student_uuid = _as_uuid(student_id)
        assignment_uuid = _as_uuid(assignment_id)
        now = self._now()
        with self._sessionmaker() as session:
            _assignment, quiz = _load_owned(session, student_uuid, assignment_uuid)
            questions = _included_questions(session, quiz.id)
            submission = _find_submission(session, assignment_uuid, student_uuid)
            answers, states = (
                _answer_state_snapshot(session, quiz.id, submission.id) if submission else ({}, {})
            )
            topics = _target_topics(quiz, questions)
            marks_to_win = _marks_to_win(session, student_uuid, quiz.subject_code, topics)
            status = (
                submission.status.value if submission else QuizSubmissionStatus.not_started.value
            )
            stats = _run_stats(questions, states, now)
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
                    flagged=bool(states[qq.id].flagged) if qq.id in states else False,
                    check=_check_row(qq, states.get(qq.id), stats, now),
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
                combo=stats.combo,
                best_combo=stats.best_combo,
                won_marks=stats.won_marks,
                resume_index=resume_index(
                    [r.check is not None and r.check.status == "checked" for r in rows]
                ),
            )

    def get_check(
        self,
        student_id: uuid.UUID | str,
        assignment_id: uuid.UUID | str,
        question_ref: str,
    ) -> PracticeCheckRow | None:
        """One question's check, or ``None`` if it was never checked."""
        student_uuid = _as_uuid(student_id)
        assignment_uuid = _as_uuid(assignment_id)
        now = self._now()
        with self._sessionmaker() as session:
            _assignment, quiz = _load_owned(session, student_uuid, assignment_uuid)
            questions = _included_questions(session, quiz.id)
            qq = next((q for q in questions if q.question_ref == question_ref), None)
            if qq is None:
                raise PracticeRunValidationError("unknown_question")
            submission = _find_submission(session, assignment_uuid, student_uuid)
            if submission is None:
                return None
            states = _states_by_question(session, submission.id)
            return _check_row(qq, states.get(qq.id), _run_stats(questions, states, now), now)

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
        now = self._now()
        with self._sessionmaker() as session:
            _assignment, quiz = _load_owned(session, student_uuid, assignment_uuid)
            questions = _included_questions(session, quiz.id)
            submission = _find_submission(session, assignment_uuid, student_uuid)
            states = _states_by_question(session, submission.id) if submission else {}
            topics = _target_topics(quiz, questions)
            focus = focus_topic(list(quiz.included_topics or []), [q.topic for q in questions])
            stats = _run_stats(questions, states, now)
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
                    best_combo=stats.best_combo,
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
                best_combo=stats.best_combo,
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

    def begin_check(
        self,
        student_id: uuid.UUID | str,
        assignment_id: uuid.UUID | str,
        question_ref: str,
        *,
        submitted_answer: tuple[str | None, str | None] | None = None,
    ) -> CheckJob:
        """Lock the answer and mark the check as running.

        If supplied, save (answer text, working text) in the same transaction.
        None in either field leaves its stored value unchanged.
        A question already checking (within its lease) or checked returns
        start=False without saving the submitted answer. Failed or stale
        checks can be restarted, up to the model-backed attempt limit.
        """
        student_uuid = _as_uuid(student_id)
        assignment_uuid = _as_uuid(assignment_id)
        with self._sessionmaker() as session, session.begin():
            assignment, quiz = _load_owned(session, student_uuid, assignment_uuid)
            qq = _included_question(session, quiz.id, question_ref)
            submission = _find_submission(session, assignment_uuid, student_uuid, for_update=True)
            created = False
            if submission is None and submitted_answer is not None:
                # A first Check may arrive before GET /run or the first autosave.
                created = (
                    session.scalar(
                        insert(QuizSubmission)
                        .values(
                            assignment_id=assignment_uuid,
                            student_id=student_uuid,
                            status=QuizSubmissionStatus.in_progress,
                        )
                        .on_conflict_do_nothing(index_elements=["assignment_id", "student_id"])
                        .returning(QuizSubmission.id)
                    )
                    is not None
                )
                submission = _find_submission(
                    session, assignment_uuid, student_uuid, for_update=True
                )
            if submission is None:
                raise PracticeRunValidationError("not_open")
            state = session.scalars(
                select(PracticeQuestionState)
                .where(
                    PracticeQuestionState.submission_id == submission.id,
                    PracticeQuestionState.quiz_question_id == qq.id,
                )
                .with_for_update()
            ).first()
            now = self._now()
            if created:
                submission.started_at = now
            is_mcq = qq.question_type == "mcq"
            if (
                state is not None
                and state.check_status in _LOCKED
                and not state.is_stale(now)
                and not state.holds_unscored_result()
            ):
                return CheckJob(state_id=state.id, start=False, is_mcq=is_mcq, started_at=now)
            if submission.status not in _OPEN:
                raise PracticeRunValidationError("not_open")
            answer: QuizAnswer | None
            if submitted_answer is not None:
                if quiz_is_closed(quiz.status, assignment.closes_at, now):
                    raise PracticeRunValidationError(
                        f"Assignment {assignment_uuid} is closed; answers can no longer be saved"
                    )
                answer = upsert_quiz_answer(
                    session,
                    submission.id,
                    qq.id,
                    now,
                    answer_text=submitted_answer[0],
                    working_text=submitted_answer[1],
                )
            else:
                answer = session.scalars(
                    select(QuizAnswer).where(
                        QuizAnswer.submission_id == submission.id,
                        QuizAnswer.quiz_question_id == qq.id,
                    )
                ).first()
            answer_text = answer.answer_text if answer else None
            working_text = answer.working_text if answer else None
            if not (answer_text or "").strip() and not (working_text or "").strip():
                raise PracticeRunValidationError("empty_answer")
            if not is_mcq and state is not None and state.check_attempts >= CHECK_ATTEMPT_LIMIT:
                raise PracticeRunLimitError("check_limit_reached")
            if state is None:
                state = PracticeQuestionState(
                    submission_id=submission.id, quiz_question_id=qq.id, check_attempts=0
                )
                session.add(state)
            if not is_mcq:
                state.check_attempts += 1
            state.check_status = PracticeCheckStatus.checking
            state.checked_answer_text = answer_text
            state.checked_working_text = working_text
            state.check_started_at = now
            state.checked_at = None
            state.awarded_marks = None
            state.corrected = None
            state.check_error = None
            try:
                session.flush()
            except IntegrityError as exc:
                raise PracticeRunValidationError("retry") from exc
            return CheckJob(state_id=state.id, start=True, is_mcq=is_mcq, started_at=now)

    def perform_check(self, job: CheckJob) -> None:
        """Mark one locked answer and store the outcome. Never raises for a marker failure.

        Short read session, then the model call outside any session, then a
        short write. A row that is no longer ``checking`` when the result
        lands cannot publish its result, but still records the cost.
        """
        if not job.start:
            return
        state_id, started_at = job.state_id, job.started_at
        with self._sessionmaker() as session:
            state = session.get(PracticeQuestionState, state_id)
            if state is None or not _owns_check(state, started_at) or state.is_stale(self._now()):
                return
            qq = session.get(QuizQuestion, state.quiz_question_id)
            submission = session.get(QuizSubmission, state.submission_id)
            if qq is None or submission is None:  # pragma: no cover - FKs guarantee both
                return
            assignment = session.get(QuizAssignment, submission.assignment_id)
            quiz = session.get(Quiz, assignment.quiz_id) if assignment else None
            if assignment is None or quiz is None:  # pragma: no cover - FKs guarantee both
                return
            scheme_question = quiz_question_to_scheme_question(qq)
            subject_code = quiz.subject_code
            question_ref = qq.question_ref
            extracted = ExtractedAnswers(
                paper_id=str(assignment.id),
                source_scan="quiz",
                answers=[
                    ExtractedAnswer(
                        question_id=qq.question_ref,
                        answer=state.checked_answer_text or "",
                        confidence=1.0,
                        working_out=state.checked_working_text,
                    )
                ],
            )
            cost_key = f"practice_check:{submission.id}:{qq.question_ref}"

        costs: dict[str, float] = {}
        corrected = None
        error = None
        try:
            with self._cost_scope(cost_key) as costs:
                correction = correct_paper(
                    mark_scheme=build_quiz_mark_scheme(subject_code, [scheme_question]),
                    extracted_answers=extracted,
                    gemini_client=self._gemini_client,
                    options=self._marking_options,
                    expects_pages=False,
                )
            corrected = correction.questions[0]
            if not marker_scored(corrected.marker_source):
                # correct_paper absorbs a per-question marker failure into a 0-mark
                # row when nothing scored and returns normally. That is a failed check,
                # not a result the final submit may reuse.
                error = corrected.review_reason or "the marker returned no result"
                corrected = None
                log.warning("practice_check_unscored", state_id=str(state_id), error=error)
        except Exception as exc:
            error = str(exc)
            log.warning("practice_check_failed", state_id=str(state_id), error=error)

        cost = float(sum(costs.values()))
        log.info(
            "practice_check_cost",
            state_id=str(state_id),
            question_ref=question_ref,
            cost_usd=round(cost, 6),
            failed=error is not None,
        )
        with self._sessionmaker() as session, session.begin():
            row = session.get(PracticeQuestionState, state_id, with_for_update=True)
            if row is None:
                return
            row.cost_usd += cost
            now = self._now()
            if not _owns_check(row, started_at) or row.is_stale(now):
                return
            if corrected is None:
                row.check_status = PracticeCheckStatus.failed
                row.check_error = error
                return
            row.check_status = PracticeCheckStatus.checked
            row.awarded_marks = corrected.awarded_marks
            row.corrected = corrected.model_dump(mode="json")
            row.checked_at = now
            row.check_error = None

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


def _answer_state_snapshot(
    session: Session, quiz_id: uuid.UUID, submission_id: uuid.UUID
) -> tuple[dict[uuid.UUID, QuizAnswer], dict[uuid.UUID, PracticeQuestionState]]:
    stmt = (
        select(QuizAnswer, PracticeQuestionState)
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
    answers = {}
    states = {}
    for answer, state in session.execute(stmt):
        if answer is not None:
            answers[answer.quiz_question_id] = answer
        if state is not None:
            states[state.quiz_question_id] = state
    return answers, states


def _states_by_question(
    session: Session, submission_id: uuid.UUID
) -> dict[uuid.UUID, PracticeQuestionState]:
    return {
        s.quiz_question_id: s
        for s in session.scalars(
            select(PracticeQuestionState).where(
                PracticeQuestionState.submission_id == submission_id
            )
        ).all()
    }


def _target_topics(quiz: Quiz, questions: Sequence[QuizQuestion]) -> tuple[str, ...]:
    """The topics the set targets: the quiz's own list, else what its questions cover."""
    included = tuple(quiz.included_topics or [])
    return included or covered_topics([q.topic for q in questions])


def _owns_check(row: PracticeQuestionState, started_at: datetime | None) -> bool:
    """True while *row* is still the ``checking`` attempt that began at *started_at*."""
    return row.check_status == PracticeCheckStatus.checking and row.check_started_at == started_at


def _effective_status(state: PracticeQuestionState, now: datetime) -> PracticeCheckStatus | None:
    if state.is_stale(now) or state.holds_unscored_result():
        return PracticeCheckStatus.failed
    return state.check_status


def _run_stats(
    questions: Sequence[QuizQuestion],
    states: dict[uuid.UUID, PracticeQuestionState],
    now: datetime,
) -> _RunStats:
    by_id = {q.id: q for q in questions}
    checked = sorted(
        (
            s
            for s in states.values()
            if s.quiz_question_id in by_id
            and _effective_status(s, now) == PracticeCheckStatus.checked
            and s.awarded_marks is not None
        ),
        key=lambda s: (s.checked_at or now, by_id[s.quiz_question_id].position),
    )
    outcomes = [(s.awarded_marks or 0, by_id[s.quiz_question_id].total_marks) for s in checked]
    combo, best = combo_stats(outcomes)
    return _RunStats(combo=combo, best_combo=best, won_marks=sum(a for a, _ in outcomes))


def _check_row(
    qq: QuizQuestion,
    state: PracticeQuestionState | None,
    stats: _RunStats,
    now: datetime,
) -> PracticeCheckRow | None:
    if state is None:
        return None
    status = _effective_status(state, now)
    if status is None:
        return None
    checked = status == PracticeCheckStatus.checked
    corrected = state.corrected if checked else None
    return PracticeCheckRow(
        question_ref=qq.question_ref,
        status=status.value,
        awarded_marks=state.awarded_marks if checked else None,
        maximum_marks=qq.total_marks,
        points=check_points(list(qq.mark_scheme_points or []), corrected),
        correct_option=(
            str(corrected.get("expected_answer"))
            if corrected and qq.question_type == "mcq" and corrected.get("expected_answer")
            else None
        ),
        feedback=(
            str(corrected.get("feedback")) if corrected and corrected.get("feedback") else None
        ),
        needs_teacher_review=bool(corrected.get("needs_teacher_review")) if corrected else False,
        failed=status == PracticeCheckStatus.failed,
        combo=stats.combo,
        best_combo=stats.best_combo,
        won_marks=stats.won_marks,
    )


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
    "CHECK_ATTEMPT_LIMIT",
    "CHECK_STALE_AFTER",
    "CheckJob",
    "PracticeCheckRow",
    "PracticeMastery",
    "PracticeNextTopic",
    "PracticeRunError",
    "PracticeRunLimitError",
    "PracticeRunNotFoundError",
    "PracticeRunOwnershipError",
    "PracticeRunQuestion",
    "PracticeRunRow",
    "PracticeRunService",
    "PracticeRunValidationError",
    "PracticeSummaryRow",
]
