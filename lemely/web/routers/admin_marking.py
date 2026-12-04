"""Platform-admin "Retry marking": the console's button for a quiz whose marking failed.

``GET /api/admin/quiz-submissions/attention`` lists submitted quizzes whose marking failed or
was lost, plus those an admin retried in the last 45 minutes (shown running). ``POST
/api/admin/quiz-submissions/{id}/retry-marking`` starts one more paid marking run.

The POST never marks inside the request. It takes the restart claim and writes its audit row in
one transaction (:meth:`~lemely.db.quiz_marking_repo.QuizMarkingService.request_retry`: the
claim never takes over a live run), then queues the run through the marking enqueuer every
submit uses (Cloud Tasks with ``tasks.marking_via_tasks``, else the in-process thread). The task
carries the claim, and the worker hands it off in one compare-and-set, so a twice-delivered task
marks once. ``scripts/retry_quiz_marking.py`` stays as the fallback when the console is down.

Production allows it: retrying is the only way a student's failed quiz gets a mark, the caller
is a platform admin, and the console confirms the paid run before it posts.
"""

# FastAPI ``Depends``/``response_model`` need these imports at runtime.
from __future__ import annotations

import uuid
from typing import Annotated, Final

import structlog
from fastapi import APIRouter, Depends, HTTPException

from lemely.db.models.enums import Role
from lemely.db.quiz_marking_repo import QuizMarkingNotFoundError, QuizMarkingService
from lemely.web.deps import (
    AuthContext,
    get_marking_enqueuer,
    get_quiz_marking_service,
    require_role,
)
from lemely.web.routers.internal_tasks import QUIZ_MARKING_TASK_PATH
from lemely.web.schemas_admin import (
    MarkingAttentionItemDTO,
    MarkingAttentionListDTO,
    RetryMarkingQueuedDTO,
)
from lemely.web.tasks import TaskEnqueueError, TaskEnqueuer, TaskSpec

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_role(Role.platform_admin))])

#: The 409 sentences the console shows as they are.
_REFUSALS: Final = {
    "already_marked": "This quiz is already marked.",
    "still_running": "Marking is already running for this quiz.",
    "not_submitted": "This quiz has not been submitted yet.",
}
_NOT_QUEUED: Final = (
    "We couldn't confirm the retry started. Check this list again in a minute before trying again."
)


@router.get("/quiz-submissions/attention", response_model=MarkingAttentionListDTO)
def marking_attention(
    marking: Annotated[QuizMarkingService, Depends(get_quiz_marking_service)],
) -> MarkingAttentionListDTO:
    """Submitted quizzes whose marking needs a person, oldest submit first."""
    return MarkingAttentionListDTO(
        items=[
            MarkingAttentionItemDTO(
                submissionId=str(row.submission_id),
                studentName=row.student_name,
                quizTitle=row.quiz_title,
                submittedAt=row.submitted_at.isoformat() if row.submitted_at else None,
                lastAttemptAt=row.last_attempt_at.isoformat() if row.last_attempt_at else None,
                problem=row.problem,
                state=row.state,
            )
            for row in marking.submissions_needing_attention()
        ]
    )


@router.post(
    "/quiz-submissions/{submission_id}/retry-marking",
    status_code=202,
    response_model=RetryMarkingQueuedDTO,
)
def retry_marking(
    submission_id: uuid.UUID,
    auth: Annotated[AuthContext, Depends(require_role(Role.platform_admin))],
    marking: Annotated[QuizMarkingService, Depends(get_quiz_marking_service)],
    enqueuer: Annotated[TaskEnqueuer, Depends(get_marking_enqueuer)],
) -> RetryMarkingQueuedDTO:
    """Queue one more paid marking run: 202, a 409 in plain words, or 404."""
    admin_id = uuid.UUID(auth.user_id)
    try:
        request = marking.request_retry(submission_id, admin_id=admin_id)
    except QuizMarkingNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Quiz submission not found.") from exc
    if request.claim is None:
        raise HTTPException(status_code=409, detail=_REFUSALS[request.outcome])
    spec = TaskSpec(
        # One name per claim: a later retry is a new task, a redelivery of this one is not.
        name=f"quiz-retry-{submission_id}-{request.claim:%Y%m%dT%H%M%S%f}",
        path=QUIZ_MARKING_TASK_PATH,
        payload={"submissionId": str(submission_id), "claim": request.claim.isoformat()},
    )
    try:
        enqueuer.enqueue(spec)
    except TaskEnqueueError as exc:
        log.exception("quiz_marking_retry_not_queued", submission_id=str(submission_id))
        # The task may exist anyway (created, then the reply was lost). Releasing records an
        # error on the claim, which ends it: that task's delivery is never handed the claim.
        marking.release_retry(submission_id, request.claim, admin_id=admin_id)
        raise HTTPException(status_code=503, detail=_NOT_QUEUED) from exc
    log.info("quiz_marking_retry_queued", submission_id=str(submission_id), admin=auth.user_id)
    return RetryMarkingQueuedDTO(submissionId=str(submission_id), state="queued")
