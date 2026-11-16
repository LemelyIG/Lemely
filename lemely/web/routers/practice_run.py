"""Practice-run endpoints (redesign L3): run payload, per-question check, flags, summary.

Same ``/api/student/practice`` prefix as ``lemely.web.routers.practice``, in
its own file so L4's additions to that router never conflict with this one.
Every path has a literal second segment (``run``, ``questions``, ``summary``),
so none collides with ``/{subject_code}/preview`` or ``/{assignment_id}/result``.

Autosave and submit stay on ``/api/student/quizzes/{id}/...``. A typed check
runs on a daemon thread like quiz marking does
(``lemely.web.routers.quiz._trigger_marking_in_background``), so a model round
trip never sits inside the request. An MCQ check is deterministic and runs inline.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, NoReturn

import structlog
from fastapi import APIRouter, Depends, HTTPException, Response

from lemely.db.models.enums import Role, XpSource
from lemely.db.practice_run_repo import (
    PracticeCheckRow,
    PracticeRunError,
    PracticeRunLimitError,
    PracticeRunNotFoundError,
    PracticeRunOwnershipError,
    PracticeRunRow,
    PracticeRunService,
    PracticeSummaryRow,
)
from lemely.db.quiz_taking_repo import (
    QuizTakingError,
    QuizTakingNotFoundError,
    QuizTakingOwnershipError,
    QuizTakingService,
)
from lemely.db.xp_repo import UserZoneReader, XpService, civil_date_in_zone, week_bounds
from lemely.runtime.events import current_run_id
from lemely.web.deps import (
    AuthContext,
    get_practice_run_service,
    get_quiz_taking_service,
    get_user_zone_reader,
    get_xp_service,
    require_role,
)
from lemely.web.schemas_practice_run import (
    PracticeCheckDTO,
    PracticeCheckPointDTO,
    PracticeCheckRequestDTO,
    PracticeFlagDTO,
    PracticeFlagRequestDTO,
    PracticeMasteryDTO,
    PracticeNextTopicDTO,
    PracticeRunDTO,
    PracticeRunQuestionDTO,
    PracticeSummaryDTO,
    PracticeTodayDTO,
)

log = structlog.get_logger(__name__)

router = APIRouter(
    prefix="/api/student/practice", dependencies=[Depends(require_role(Role.student))]
)

CheckLauncher = Callable[[PracticeRunService, uuid.UUID], None]


def _launch_in_thread(service: PracticeRunService, state_id: uuid.UUID) -> None:
    def run() -> None:
        # Scope bus events to this check so they reach no other stream (DS10).
        token = current_run_id.set(f"practice_check:{state_id}")
        try:
            service.perform_check(state_id)
        except Exception:
            log.exception("practice_check_unexpected_error", state_id=str(state_id))
        finally:
            current_run_id.reset(token)

    threading.Thread(target=run, daemon=True).start()


def get_check_launcher() -> CheckLauncher:
    """How a typed check is started. Tests override this with a synchronous launcher."""
    return _launch_in_thread


def _raise_for(exc: PracticeRunError | QuizTakingError) -> NoReturn:
    if isinstance(exc, (PracticeRunNotFoundError, QuizTakingNotFoundError)):
        raise HTTPException(status_code=404, detail="not_found") from exc
    if isinstance(exc, (PracticeRunOwnershipError, QuizTakingOwnershipError)):
        raise HTTPException(status_code=403, detail="not_yours") from exc
    if isinstance(exc, PracticeRunLimitError):
        raise HTTPException(status_code=429, detail="check_limit_reached") from exc
    raise HTTPException(status_code=422, detail=str(exc)) from exc


def _check_to_dto(row: PracticeCheckRow) -> PracticeCheckDTO:
    return PracticeCheckDTO(
        questionRef=row.question_ref,
        status=row.status,  # pyright: ignore[reportArgumentType]
        awardedMarks=row.awarded_marks,
        maximumMarks=row.maximum_marks,
        points=[
            PracticeCheckPointDTO(text=p.text, verdict=p.verdict, note=p.note)  # pyright: ignore[reportArgumentType]
            for p in row.points
        ],
        correctOption=row.correct_option,
        feedback=row.feedback,
        needsTeacherReview=row.needs_teacher_review,
        error="check_failed" if row.failed else None,
        combo=row.combo,
        bestCombo=row.best_combo,
        wonMarks=row.won_marks,
    )


def _run_to_dto(row: PracticeRunRow) -> PracticeRunDTO:
    return PracticeRunDTO(
        assignmentId=str(row.assignment_id),
        subjectCode=row.subject_code,
        title=row.title,
        focusTopic=row.focus_topic,
        includedTopics=list(row.included_topics),
        submissionStatus=row.submission_status,
        marksToWin=row.marks_to_win,
        totalMarks=row.total_marks,
        questions=[
            PracticeRunQuestionDTO(
                questionRef=q.question_ref,
                position=q.position,
                topic=q.topic,
                questionType=q.question_type,
                prompt=q.prompt,
                totalMarks=q.total_marks,
                mcqOptions=q.mcq_options,
                answerText=q.answer_text,
                workingText=q.working_text,
                flagged=q.flagged,
                check=_check_to_dto(q.check) if q.check else None,
            )
            for q in row.questions
        ],
        combo=row.combo,
        bestCombo=row.best_combo,
        wonMarks=row.won_marks,
        resumeIndex=row.resume_index,
    )


def _today(xp: XpService, zones: UserZoneReader, user_id: str) -> PracticeTodayDTO:
    """Today's three small things, from XP events in the student's own zone.

    Practice and flashcards count for today. A paper counts for the week
    (Home's "a paper this week"). A capped award writes no row, but an
    earlier same-day row still lights the part, so this stays honest.
    """
    today = civil_date_in_zone(datetime.now(UTC), zone=zones.zone_for(user_id))
    day = xp.xp_breakdown(user_id, start=today, end=today)
    week_start, week_end = week_bounds(today)
    week = xp.xp_breakdown(user_id, start=week_start, end=week_end)
    return PracticeTodayDTO(
        practice=day.by_source[XpSource.quiz_completed] > 0,
        flashcards=day.by_source[XpSource.flashcard_reviewed] > 0,
        paper=week.by_source[XpSource.paper_corrected] > 0,
    )


def _summary_to_dto(row: PracticeSummaryRow, today: PracticeTodayDTO) -> PracticeSummaryDTO:
    return PracticeSummaryDTO(
        assignmentId=str(row.assignment_id),
        subjectCode=row.subject_code,
        marked=row.marked,
        awardedMarks=row.awarded_marks,
        maximumMarks=row.maximum_marks,
        marksToWin=row.marks_to_win,
        marksBack=row.marks_back,
        bestCombo=row.best_combo,
        xpAwarded=row.xp_awarded,
        focusTopic=row.focus_topic,
        includedTopics=list(row.included_topics),
        questionCount=row.question_count,
        mastery=(
            PracticeMasteryDTO(
                topic=row.mastery.topic, before=row.mastery.before, after=row.mastery.after
            )
            if row.mastery
            else None
        ),
        nextTopic=(
            PracticeNextTopicDTO(topic=row.next_topic.topic, marksLost=row.next_topic.marks_lost)
            if row.next_topic
            else None
        ),
        today=today,
    )


Auth = Annotated[AuthContext, Depends(require_role(Role.student))]
RunService = Annotated[PracticeRunService, Depends(get_practice_run_service)]
Taking = Annotated[QuizTakingService, Depends(get_quiz_taking_service)]


@router.get("/{assignment_id}/run", response_model=PracticeRunDTO)
def practice_run(
    assignment_id: str, auth: Auth, service: RunService, taking: Taking
) -> PracticeRunDTO:
    """The run payload. Opening it lazily creates the submission, like the quiz take route."""
    try:
        service.run(auth.user_id, assignment_id)  # ownership and kind first, never data
        taking.get_take(auth.user_id, assignment_id)
        row = service.run(auth.user_id, assignment_id)
    except (PracticeRunError, QuizTakingError) as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _run_to_dto(row)


@router.post(
    "/{assignment_id}/questions/{question_ref}/check",
    response_model=PracticeCheckDTO,
    responses={202: {"model": PracticeCheckDTO}},
)
def check_question(
    assignment_id: str,
    question_ref: str,
    body: PracticeCheckRequestDTO,
    response: Response,
    auth: Auth,
    service: RunService,
    taking: Taking,
    launcher: Annotated[CheckLauncher, Depends(get_check_launcher)],
) -> PracticeCheckDTO:
    """Save the answer, lock it, and check it. 200 when the result is known, 202 while checking.

    A question already checking or checked returns its stored state, and the
    body is ignored: a checked answer cannot change.
    """
    try:
        existing = service.get_check(auth.user_id, assignment_id, question_ref)
        if existing is None or existing.status == "failed":
            taking.save_answer(
                auth.user_id,
                assignment_id,
                question_ref,
                answer_text=body.answerText,
                working_text=body.workingText,
            )
            job = service.begin_check(auth.user_id, assignment_id, question_ref)
            if job.start:
                if job.is_mcq:
                    service.perform_check(job.state_id)
                else:
                    launcher(service, job.state_id)
        row = service.get_check(auth.user_id, assignment_id, question_ref)
    except (PracticeRunError, QuizTakingError) as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if row is None:  # pragma: no cover - begin_check always leaves a row
        raise HTTPException(status_code=500, detail="check_missing")
    response.status_code = 202 if row.status == "checking" else 200
    return _check_to_dto(row)


@router.get("/{assignment_id}/questions/{question_ref}/check", response_model=PracticeCheckDTO)
def get_question_check(
    assignment_id: str, question_ref: str, auth: Auth, service: RunService
) -> PracticeCheckDTO:
    """Poll target for a running check. 404 ``not_checked`` when never checked."""
    try:
        row = service.get_check(auth.user_id, assignment_id, question_ref)
    except PracticeRunError as exc:
        _raise_for(exc)
    if row is None:
        raise HTTPException(status_code=404, detail="not_checked")
    return _check_to_dto(row)


@router.put("/{assignment_id}/questions/{question_ref}/flag", response_model=PracticeFlagDTO)
def flag_question(
    assignment_id: str,
    question_ref: str,
    body: PracticeFlagRequestDTO,
    auth: Auth,
    service: RunService,
) -> PracticeFlagDTO:
    """Store the student's flag. A flagged question goes to teacher review at submit."""
    try:
        flagged = service.set_flag(auth.user_id, assignment_id, question_ref, body.flagged)
    except PracticeRunError as exc:
        _raise_for(exc)
    return PracticeFlagDTO(questionRef=question_ref, flagged=flagged)


@router.get("/{assignment_id}/summary", response_model=PracticeSummaryDTO)
def practice_summary(
    assignment_id: str,
    auth: Auth,
    service: RunService,
    xp: Annotated[XpService, Depends(get_xp_service)],
    zones: Annotated[UserZoneReader, Depends(get_user_zone_reader)],
) -> PracticeSummaryDTO:
    """What the result screen adds to ``GET .../result``. Score fields are null until marked."""
    try:
        row = service.summary(auth.user_id, assignment_id)
    except PracticeRunError as exc:
        _raise_for(exc)
    return _summary_to_dto(row, _today(xp, zones, auth.user_id))


__all__ = ["get_check_launcher", "router"]
