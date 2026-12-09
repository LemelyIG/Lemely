"""Persisted adaptive study-plan endpoints (``/api/student/study-plan/*``, P4.7 chunk C).

A new router file, mirroring ``lemely.web.routers.placement`` and
``lemely.web.routers.flashcards``: thin, its own DTOs, no growth of
``student.py``. This is the **only** study-plan surface: the legacy
``GET``/``POST /api/student/plan`` routes in ``lemely.web.routers.student``
were stateless and unpersisted, and P4.10 chunk D deleted them once the
frontend had moved here (D4.22).

**Student-only and owner-scoped on every read and write**, via the
router-level ``require_role(Role.student)`` dependency — a study plan is
private study material with no teacher-visibility story in this phase,
mirroring ``flashcards.py``'s identical choice.

**Another student's session id is a 404 here, not a 403** — the service
docstring (``lemely.db.study_plan_repo``) already commits to this, per
D4.11's precedent: a study plan is private study material for exactly one
student, so a 403 would be an existence oracle over it for anyone willing to
enumerate ids. Both :class:`~lemely.db.study_plan_repo.StudyPlanNotFoundError`
and :class:`~lemely.db.study_plan_repo.StudyPlanOwnershipError` are still
raised, still typed, and still tested; only the HTTP rendering is
flattened, exactly as ``flashcards.py``'s ``_raise_for`` already does for its
own deck/card ids.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, NoReturn

from fastapi import APIRouter, Depends, HTTPException

from lemely.core.metered_actions import MeteredAction
from lemely.db.catalogue_repo import InactiveSubjectError
from lemely.db.models.enums import Role, XpSource
from lemely.db.models.study_plan import StudyPlanActivityType
from lemely.db.student_profile_repo import StudentProfileService
from lemely.db.study_plan_repo import (
    StudyPlanError,
    StudyPlanIdError,
    StudyPlanMoveError,
    StudyPlanNotFoundError,
    StudyPlanOwnershipError,
    StudyPlanService,
)
from lemely.db.xp_repo import XpService
from lemely.web.deps import (
    AuthContext,
    get_student_profile_service,
    get_study_plan_service,
    get_xp_service,
    require_role,
)
from lemely.web.schemas_study_plan import (
    CreateStudyPlanRequestDTO,
    CurrentStudyPlanDTO,
    MoveSessionRequestDTO,
    SessionReasonDTO,
    StudyPlanOverviewDTO,
    StudyPlanSessionDTO,
    StudyPlanWeekDTO,
    SubjectWeekDTO,
    WeakTopicDTO,
)
from lemely.web.usage import UsageMeter, get_usage_meter, request_from_auth
from lemely.web.xp_awards import award_xp_safely

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping

    from lemely.db.study_plan_repo import PlanView, SessionReason, SessionView, WeekOverview

#: Move refusals that describe the session's state (409) rather than a bad target (422).
_MOVE_CONFLICTS = frozenset({"completed", "superseded"})

router = APIRouter(
    prefix="/api/student/study-plan", dependencies=[Depends(require_role(Role.student))]
)


def _raise_for(exc: StudyPlanError) -> NoReturn:
    """Map a :class:`StudyPlanError` subclass to the matching :class:`HTTPException`.

    Both :class:`StudyPlanNotFoundError` and :class:`StudyPlanOwnershipError`
    become 404 with a byte-identical body — see this module's docstring for
    why the ownership case is not rendered as 403.
    """
    if isinstance(exc, StudyPlanNotFoundError | StudyPlanOwnershipError):
        raise HTTPException(status_code=404, detail="No such study-plan session") from exc
    raise HTTPException(status_code=422, detail=str(exc)) from exc  # pragma: no cover


def _session_to_dto(
    session: SessionView, reason: SessionReason | None = None
) -> StudyPlanSessionDTO:
    return StudyPlanSessionDTO(
        id=str(session.id),
        date=session.date,
        topic=session.topic,
        activityType=session.activity_type.value,
        durationMinutes=session.duration_minutes,
        focus=session.focus,
        completedAt=session.completed_at,
        anyDay=session.activity_type is StudyPlanActivityType.past_paper,
        reason=(
            SessionReasonDTO.model_validate({"kind": reason.kind, "count": reason.count})
            if reason
            else None
        ),
    )


def _plan_to_dto(
    plan: PlanView, reasons: Mapping[uuid.UUID, SessionReason] | None = None
) -> StudyPlanWeekDTO:
    found = reasons or {}
    return StudyPlanWeekDTO(
        id=str(plan.id),
        subjectCode=plan.subject_code,
        weekStart=plan.week_start,
        weeklyHours=plan.weekly_hours,
        available=plan.available,
        reason=plan.reason,
        generatedAt=plan.generated_at,
        sessions=[_session_to_dto(s, found.get(s.id)) for s in plan.sessions],
    )


def _overview_to_dto(overview: WeekOverview) -> StudyPlanOverviewDTO:
    return StudyPlanOverviewDTO(
        today=overview.today,
        weekStart=overview.week_start,
        weekEnd=overview.week_end,
        subjects=[
            SubjectWeekDTO(
                subjectCode=s.subject_code,
                generated=s.plan is not None,
                plan=_plan_to_dto(s.plan, s.reasons) if s.plan is not None else None,
                paperCount=s.paper_count,
                weakTopics=[
                    WeakTopicDTO(topic=w.topic, accuracyPct=w.accuracy_pct) for w in s.weak_topics
                ],
            )
            for s in overview.subjects
        ],
    )


@router.get("", response_model=StudyPlanOverviewDTO)
def get_study_plan_week(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudyPlanService, Depends(get_study_plan_service)],
    profile_service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> StudyPlanOverviewDTO:
    """This ISO week across every subject the caller is enrolled in (L9).

    Takes no parameters: identity and the subject list both come from the
    token's user. The service's injected clock decides "today" and the week,
    never this router (see commit 7ba50165 for what a second clock costs).
    """
    codes = profile_service.list_enrolled_subject_codes(auth.user_id)
    return _overview_to_dto(service.get_week(auth.user_id, codes))


@router.get("/{subject_code}", response_model=CurrentStudyPlanDTO)
def get_current_study_plan(
    subject_code: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudyPlanService, Depends(get_study_plan_service)],
) -> CurrentStudyPlanDTO:
    """This week's plan for the caller, or the honest "not generated yet" state.

    See :class:`~lemely.web.schemas_study_plan.CurrentStudyPlanDTO` for the
    three distinguishable wire states this route must never collapse. Never
    a 404 — "no plan yet" is a real, successful response, not an error.
    """
    plan = service.get_current(auth.user_id, subject_code)
    if plan is None:
        return CurrentStudyPlanDTO(generated=False, plan=None)
    return CurrentStudyPlanDTO(generated=True, plan=_plan_to_dto(plan))


@router.post("", response_model=StudyPlanWeekDTO, status_code=201)
def create_study_plan(
    body: CreateStudyPlanRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudyPlanService, Depends(get_study_plan_service)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
) -> StudyPlanWeekDTO:
    """S-24's "Rebuild this week's plan" control.

    The caller is always ``auth.user_id`` — never a caller-supplied id, the
    IDOR rule this codebase enforces everywhere. ``StudyPlanService.generate``
    already supersedes rather than mutates any existing plan for the same
    (student, subject, ISO week), so a second call here regenerates cleanly
    with no extra logic needed at this layer.

    Metered as ``study_plan`` on the plan's subject. The scheduler is deterministic, so the
    seeded estimate is 0-0 and the job settles 0 units; what the meter decides is the
    payer. The first plan per subject per ISO week goes to a seat whose scope includes
    ``study_plan`` (spec R17); a regeneration in the same week, or a seat without the
    action, draws on the student's own chain. ``authorize`` runs before the plan exists,
    which is what makes the week check read "no plan yet" for the first generation.
    """
    usage = meter.authorize(
        request_from_auth(auth, MeteredAction.STUDY_PLAN, subject_code=body.subjectCode)
    )
    try:
        with meter.job(usage):
            plan = service.generate(auth.user_id, body.subjectCode, next_week=body.week == "next")
    except InactiveSubjectError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _plan_to_dto(plan)


@router.post("/sessions/{session_id}/complete", response_model=StudyPlanSessionDTO)
def complete_study_plan_session(
    session_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudyPlanService, Depends(get_study_plan_service)],
    xp_service: Annotated[XpService, Depends(get_xp_service)],
) -> StudyPlanSessionDTO:
    """Mark one of the caller's own sessions complete.

    Idempotent — see the service docstring. A malformed (non-UUID)
    ``session_id`` raises ``ValueError`` from the service's ``_as_uuid`` and
    is mapped to 422, not a 500; an unknown or another student's session id
    is a 404 with the identical body (see this module's docstring).

    P5.2 chunk B, D5.1: ``study_session_completed`` XP is deduped on the
    session id, so re-completing an already-completed session (a legitimate,
    idempotent no-op per the service docstring) never double-awards.
    """
    try:
        session = service.complete_session(auth.user_id, session_id)
    except StudyPlanError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    award_xp_safely(
        xp_service,
        user_id=auth.user_id,
        source=XpSource.study_session_completed,
        dedupe_key=str(session.id),
        subject_code=session.subject_code,
        seam="study_session_completed",
    )
    return _session_to_dto(session)


@router.post("/sessions/{session_id}/move", response_model=StudyPlanSessionDTO)
def move_study_plan_session(
    session_id: str,
    body: MoveSessionRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudyPlanService, Depends(get_study_plan_service)],
) -> StudyPlanSessionDTO:
    """Move one of the caller's own open sessions to another day of its week.

    404 (byte-identical) for an unknown or another student's id, 422 for a
    malformed id or a ``past_day``/``outside_week`` target, 409 for a
    ``completed`` or ``superseded`` session. Refusals carry
    ``{"code", "message"}`` so the screen can say which.

    Only the bad-id error (``StudyPlanIdError``) is the caller's fault; any other
    ``ValueError`` is a bug and surfaces as a 500, not a 422 echoing its message.
    """
    try:
        session = service.move_session(auth.user_id, session_id, body.date)
    except StudyPlanMoveError as exc:
        status = 409 if exc.code in _MOVE_CONFLICTS else 422
        raise HTTPException(
            status_code=status, detail={"code": exc.code, "message": str(exc)}
        ) from exc
    except StudyPlanError as exc:
        _raise_for(exc)
    except StudyPlanIdError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _session_to_dto(session)


__all__ = ["router"]
