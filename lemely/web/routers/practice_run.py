"""Practice-run endpoints (redesign L3): run payload, flags, summary.

Same ``/api/student/practice`` prefix as ``lemely.web.routers.practice``, in
its own file so L4's additions to that router never conflict with this one.
Every path has a literal second segment (``run``, ``questions``, ``summary``),
so none collides with ``/{subject_code}/preview`` or ``/{assignment_id}/result``.

Autosave and submit stay on ``/api/student/quizzes/{id}/...``. The set is
marked once, at submit, under the ``mark_quiz`` hold; nothing here calls a model.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, NoReturn

from fastapi import APIRouter, Depends, HTTPException

from lemely.db.models.enums import Role, XpSource
from lemely.db.practice_run_repo import (
    PracticeRunError,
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
from lemely.web.deps import (
    AuthContext,
    get_practice_run_service,
    get_quiz_taking_service,
    get_user_zone_reader,
    get_xp_service,
    require_role,
)
from lemely.web.schemas_practice_run import (
    PracticeFlagDTO,
    PracticeFlagRequestDTO,
    PracticeMasteryDTO,
    PracticeNextTopicDTO,
    PracticeRunDTO,
    PracticeRunQuestionDTO,
    PracticeSummaryDTO,
    PracticeTodayDTO,
)

router = APIRouter(
    prefix="/api/student/practice", dependencies=[Depends(require_role(Role.student))]
)


def _raise_for(exc: PracticeRunError | QuizTakingError) -> NoReturn:
    if isinstance(exc, (PracticeRunNotFoundError, QuizTakingNotFoundError)):
        raise HTTPException(status_code=404, detail="not_found") from exc
    if isinstance(exc, (PracticeRunOwnershipError, QuizTakingOwnershipError)):
        raise HTTPException(status_code=403, detail="not_yours") from exc
    raise HTTPException(status_code=422, detail=str(exc)) from exc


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
            )
            for q in row.questions
        ],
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
        service.require_owned(auth.user_id, assignment_id)
        taking.get_take(auth.user_id, assignment_id)
        row = service.run(auth.user_id, assignment_id)
    except (PracticeRunError, QuizTakingError) as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _run_to_dto(row)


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


__all__ = ["router"]
