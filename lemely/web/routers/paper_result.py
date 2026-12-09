"""The S1 result read, the answer crop and mark challenges (lane L7).

``/api/attempts/{attempt_id}/...``, for a student (their own attempts) and a parent
(a linked child's attempts). Visibility is decided once, in
:class:`~lemely.db.paper_result_repo.PaperResultService`; this module only maps
errors to statuses and views to DTOs. An image route that resolves its own
ownership is where IDOR gets written, so the crop asks the service too.

Every visibility failure is the same 404 body (no oracle for other students'
attempt ids). The challenge route is student-only.
"""

from __future__ import annotations

from typing import Annotated, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Response

from lemely.core.history import GRADE_ORDER
from lemely.core.rounding import marks_for_percent, round_half_up
from lemely.core.schemas import ExamMetadata
from lemely.db.models.enums import SESSION_MONTH_LABELS, BoundarySource, Role, SessionMonth
from lemely.db.paper_result_repo import (
    ChallengeInvalidError,
    ChallengeRefusedError,
    PaperResultError,
    PaperResultNotFoundError,
    PaperResultService,
    PaperResultView,
    RefusalCode,
    ResultQuestion,
    challenge_block,
    challenge_rule,
)
from lemely.io.det.profiles import get_profile
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.io.storage import StorageBackend  # noqa: TC001 - FastAPI resolves it at runtime
from lemely.runtime.config import Settings  # noqa: TC001 - FastAPI resolves it at runtime
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_paper_result_service,
    get_settings,
    get_storage_backend,
    require_role,
)
from lemely.web.scan_crop import (
    NO_STORE_HEADERS,
    PAGE_IMAGE_TARGET,
    PAGE_PDF_TARGET,
    render_scan_crop,
)
from lemely.web.schemas_paper_result import (
    ChallengeRequestDTO,
    PaperResultDTO,
    ResultChallengeDTO,
    ResultQuestionDTO,
    ResultReviewerDTO,
)

router = APIRouter(prefix="/api/attempts")

NOT_FOUND_DETAIL = "No such paper"
CHILD_NOT_FOUND_CODE = "child_not_found"
CHILD_NOT_FOUND_MESSAGE = "Child not found."
CROP_ABSENT_DETAIL = "No scan crop for this answer"

#: The copy a student reads for each refusal. Kept beside the codes so the two cannot drift.
REFUSAL_COPY: dict[RefusalCode, str] = {
    "already_sent": "You already challenged this mark.",
    "no_loss": "This answer got full marks.",
    "pending_teacher": "Your teacher is already checking this one.",
    "limit": "You have used all 3 challenges on this paper.",
    "no_reviewer": "Join a class so a teacher can check your challenges.",
}

_SHORT_MONTH: dict[SessionMonth, str] = {
    SessionMonth.may_june: "May/Jun",
    SessionMonth.oct_nov: "Oct/Nov",
    SessionMonth.feb_mar: "Feb/Mar",
    SessionMonth.specimen: "Specimen",
    SessionMonth.january: "Jan",
}


def _raise_for(exc: PaperResultError, role: str) -> NoReturn:
    if isinstance(exc, PaperResultNotFoundError):
        if role == "parent":
            # The parent contract (L11): one 404 for any child or paper not theirs, so the
            # answer never says whether the id exists.
            raise HTTPException(
                status_code=404,
                detail={"code": CHILD_NOT_FOUND_CODE, "message": CHILD_NOT_FOUND_MESSAGE},
                headers=NO_STORE_HEADERS,
            ) from exc
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL) from exc
    if isinstance(exc, ChallengeRefusedError):
        raise HTTPException(
            status_code=409, detail={"code": exc.code, "message": REFUSAL_COPY[exc.code]}
        ) from exc
    raise HTTPException(status_code=422, detail=str(exc)) from exc


def _session_label(view: PaperResultView) -> str | None:
    if view.session_month is None:
        return None
    month = _SHORT_MONTH[view.session_month]
    return f"{month} {view.session_year}" if view.session_year else month


def _next_grade(view: PaperResultView) -> tuple[str | None, int | None]:
    """The grade above this one and the marks still needed, from the boundary table.

    The same arithmetic as ``routers/parent.py::_grade_boundary_distance``
    (:func:`~lemely.core.rounding.marks_for_percent` of the threshold, clamped at zero), so a
    parent reads one number on both screens. ``(None, None)`` when the grade is the top one,
    unknown, or the metadata is incomplete.
    """
    if view.grade not in GRADE_ORDER or GRADE_ORDER.index(view.grade) == 0 or view.maximum <= 0:
        return None, None
    if (
        view.subject_code is None
        or view.paper_number is None
        or view.paper_variant is None
        or view.session_month is None
    ):
        return None, None
    try:
        metadata = ExamMetadata(
            subject_code=view.subject_code,
            paper_number=view.paper_number,
            paper_variant=view.paper_variant,
            session_month=SESSION_MONTH_LABELS[view.session_month],
            session_year=view.session_year,
        )
    except ValueError:
        return None, None
    next_grade = GRADE_ORDER[GRADE_ORDER.index(view.grade) - 1]
    boundaries, _ = GradeBoundaryStore().resolve(metadata)
    threshold = boundaries.get(next_grade)
    if threshold is None:
        return None, None
    needed = max(marks_for_percent(threshold, view.maximum) - view.awarded, 0)
    return next_grade, needed


def _question_dto(question: ResultQuestion, view: PaperResultView) -> ResultQuestionDTO:
    rule = challenge_rule(question.confidence)
    block = challenge_block(question, view) if view.viewer == "student" else None
    return ResultQuestionDTO(
        questionResultId=str(question.question_result_id),
        questionId=question.question_id,
        notCounted=question.not_counted,
        topic=question.topic,
        awardedMarks=question.awarded,
        maxMarks=question.maximum,
        lostMarks=question.lost,
        confidence=question.confidence,
        feedback=question.feedback,
        schemeText=question.scheme_text,
        hasCrop=question.has_crop,
        markerScored=question.marker_scored,
        pendingTeacher=question.pending_teacher,
        selfReviewable=question.self_reviewable,
        challenge=None
        if question.challenge is None
        else ResultChallengeDTO(state=question.challenge.state, sentAt=question.challenge.sent_at),
        canChallenge=view.viewer == "student" and block is None,
        challengeBlock=block,
        confirmChallenge=rule.confirm,
        minReasonChars=rule.min_chars,
        needsSchemeTick=rule.needs_tick,
    )


def _dto(view: PaperResultView) -> PaperResultDTO:
    next_grade, marks_to_next = _next_grade(view)
    return PaperResultDTO(
        attemptId=str(view.attempt_id),
        viewer=view.viewer,
        subjectCode=view.subject_code,
        subjectName=(get_profile(view.subject_code).name or None) if view.subject_code else None,
        paperNumber=view.paper_number,
        paperVariant=view.paper_variant,
        sessionLabel=_session_label(view),
        awardedMarks=view.awarded,
        maxMarks=view.maximum,
        percentage=_percent(view.percentage),
        grade=view.grade or None,
        # The estimate flag, for analytics: no screen words it. No source means no grade.
        boundaryEstimated=view.boundary_source not in (None, BoundarySource.exact),
        nextGrade=next_grade,
        marksToNextGrade=marks_to_next,
        deltaVsLast=None if view.previous_awarded is None else view.awarded - view.previous_awarded,
        isFirstPaper=view.is_first_paper,
        recordedAt=view.recorded_at,
        questions=[_question_dto(q, view) for q in view.questions],
        challengeLimit=view.challenge_limit,
        challengesUsed=view.challenges_used,
        reviewer=None
        if view.reviewer is None
        else ResultReviewerDTO(
            teacherName=view.reviewer.teacher_name, className=view.reviewer.class_name
        ),
    )


def _percent(value: float) -> int:
    """Whole percent of the stored 2 dp attempt percentage, half up (as every student screen)."""
    return round_half_up(value)


@router.get("/{attempt_id}/result", response_model=PaperResultDTO)
def get_paper_result(
    attempt_id: str,
    response: Response,
    auth: Annotated[AuthContext, Depends(require_role(Role.student, Role.parent))],
    service: Annotated[PaperResultService, Depends(get_paper_result_service)],
) -> PaperResultDTO:
    """The S1 result of one attempt, for its student or a linked parent.

    A parent reads a child's result, so no cache keeps it (every status, the 404 included).
    """
    try:
        view = service.get_result(auth.user_id, auth.role, attempt_id)
    except PaperResultError as exc:
        _raise_for(exc, auth.role)
    if auth.role == Role.parent.value:
        response.headers.update(NO_STORE_HEADERS)
    return _dto(view)


@router.get(
    "/{attempt_id}/questions/{question_result_id}/crop",
    responses={200: {"content": {"image/png": {}}, "description": "The boxed answer region"}},
)
def get_answer_crop(
    attempt_id: str,
    question_result_id: str,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[PaperResultService, Depends(get_paper_result_service)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
) -> Response:
    """The region of the scan this answer was read from. A ``def`` route: storage blocks.

    Authenticated only, not role-gated: any other role (a teacher, an admin) is a 404 from
    :class:`PaperResultService` with the same body as an attempt that is not theirs, so
    an image route never answers "forbidden" for a role and "not found" for an id.
    """
    try:
        object_path, box = service.get_crop_source(
            auth.user_id, auth.role, attempt_id, question_result_id
        )
    except PaperResultError as exc:
        _raise_for(exc, auth.role)
    png = render_scan_crop(
        storage,
        settings.storage.bucket,
        object_path,
        box,
        event_prefix="answer_crop",
        absent_detail=CROP_ABSENT_DETAIL,
        attempt_id=attempt_id,
        question_result_id=question_result_id,
    )
    return Response(content=png, media_type="image/png", headers=NO_STORE_HEADERS)


@router.get(
    "/{attempt_id}/questions/{question_result_id}/page",
    responses={
        200: {"content": {"image/png": {}}, "description": "The whole page, answer outlined"}
    },
)
def get_answer_page(
    attempt_id: str,
    question_result_id: str,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[PaperResultService, Depends(get_paper_result_service)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
) -> Response:
    """The whole page this answer is on, its region outlined (the review route's "Whole page").

    Same visibility rule, stored box, absences, refusals and ``no-store`` as
    :func:`get_answer_crop`; the page is the stored box's own, never a client-supplied index.
    """
    try:
        object_path, box = service.get_crop_source(
            auth.user_id, auth.role, attempt_id, question_result_id
        )
    except PaperResultError as exc:
        _raise_for(exc, auth.role)
    png = render_scan_crop(
        storage,
        settings.storage.bucket,
        object_path,
        box,
        event_prefix="answer_page",
        absent_detail=CROP_ABSENT_DETAIL,
        pdf_target=PAGE_PDF_TARGET,
        image_target=PAGE_IMAGE_TARGET,
        attempt_id=attempt_id,
        question_result_id=question_result_id,
    )
    return Response(content=png, media_type="image/png", headers=NO_STORE_HEADERS)


@router.post(
    "/{attempt_id}/questions/{question_result_id}/challenge",
    response_model=PaperResultDTO,
    status_code=201,
)
def send_challenge(
    attempt_id: str,
    question_result_id: str,
    payload: ChallengeRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[PaperResultService, Depends(get_paper_result_service)],
) -> PaperResultDTO:
    """Challenge one mark. 409 with a code when it cannot be challenged; 422 on the reason."""
    try:
        view = service.send_challenge(
            auth.user_id,
            attempt_id,
            question_result_id,
            reason=payload.reason,
            compared_with_scheme=payload.comparedWithScheme,
        )
    except (ChallengeRefusedError, ChallengeInvalidError, PaperResultError) as exc:
        _raise_for(exc, auth.role)
    return _dto(view)


__all__ = ["router"]
