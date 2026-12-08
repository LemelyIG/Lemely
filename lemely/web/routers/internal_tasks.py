"""Cloud Tasks handlers, split by the service that serves them.

``worker_router`` (``tasks.serve_worker_routes``) is mounted only on the lemely-worker service:
``ping`` and ``quiz-marking``. That service is ``--no-allow-unauthenticated``, so Cloud Run IAM
checks the task's OIDC token first and the ``X-Cron-Secret`` header is the second check.

``backend_router`` (``tasks.serve_task_routes``) is mounted on the public API service:
``ping``, ``flashcards/generate`` and ``sweep``. That service is ``--allow-unauthenticated``, so
Cloud Run IAM checks nothing there and the app does: the ``X-Cron-Secret`` header and then a
verified OIDC token for ``tasks.backend_url`` from ``tasks.invoker_service_account``. The secret
rides in every task's headers, so anyone who can list project tasks can read it; it is never
enough alone. Marking (the one expensive, memory-heavy route) is never served on it.

Every handler claims its job in the database before any paid call, and answers 200 whatever
the job's outcome (the outcome is recorded on the job's own row). A non-2xx answer makes Cloud
Tasks retry, which is safe for a delivery that never reached the claim and a no-op after it.
That is why a retry's hand-off the database failed answers 503 (see ``quiz_marking``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Annotated, Final

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, params
from sqlalchemy.exc import SQLAlchemyError

from lemely.core.metered_actions import MeteredAction
from lemely.db.flashcard_repo import (
    FlashcardService,  # noqa: TC001 - FastAPI resolves it at runtime
)
from lemely.db.models.enums import Role
from lemely.db.quiz_marking_repo import QuizMarkingError, QuizMarkingService
from lemely.db.usage_context_repo import quiz_marking_target
from lemely.io.gemini import run_budget
from lemely.runtime.config import Settings  # noqa: TC001 - FastAPI resolves it at runtime
from lemely.runtime.events import current_run_id
from lemely.web.cron_auth import require_cron_secret, require_scheduler_oidc
from lemely.web.deps import (
    get_flashcard_service,
    get_quiz_marking_service,
    get_settings,
    get_sweeper,
    get_task_enqueuer,
)
from lemely.web.tasks import (
    TaskEnqueueError,
    TaskEnqueuer,
    TaskSpec,
    register_inline_handler,
)
from lemely.web.usage import (
    USAGE_UNAVAILABLE_MESSAGE,
    MeteredJob,
    UsageBlocked,
    UsageGrantContext,
    UsageMeter,
    UsageRequest,
    UsageUnavailable,
    flashcard_generation_meter,
    get_usage_meter,
)

if TYPE_CHECKING:
    from lemely.web.tasks import Payload

log = structlog.get_logger(__name__)

QUIZ_MARKING_TASK_PATH: Final = "/api/internal/tasks/quiz-marking"
FLASHCARD_GENERATION_TASK_PATH: Final = "/api/internal/tasks/flashcards/generate"
SWEEP_TASK_PATH: Final = "/api/internal/tasks/sweep"
_SWEEP_INTERVAL: Final = timedelta(minutes=15)
#: Failed re-enqueues in a row after which the queue API counts as down until the next tick.
_REQUEUE_FAILURE_LIMIT: Final = 3
_MARKING_BLOCKED_MESSAGE = (
    "The student's usage ran out before marking could start, so the quiz was not marked "
    "and nothing was charged."
)


def require_task_secret(
    settings: Annotated[Settings, Depends(get_settings)],
    x_cron_secret: Annotated[str | None, Header()] = None,
) -> None:
    """Refuse unless the task carried the configured secret (unset secret: 404)."""
    require_cron_secret(settings.tasks.secret, x_cron_secret)


def _make_router(*guards: params.Depends) -> APIRouter:
    """A task router; FastAPI runs the guards in the order given, the first refusal wins."""
    return APIRouter(prefix="/api/internal/tasks", include_in_schema=False, dependencies=[*guards])


worker_router = _make_router(Depends(require_task_secret))
# The public backend: the task secret, then a verified OIDC token. The secret travels in every
# task's headers, so on its own it proves nothing about the caller. The token must be a signed
# Google ID token for this backend's URL from the configured invoker service account (Cloud Tasks
# and Cloud Scheduler both send one). Unset ``backend_url`` or ``invoker_service_account`` hides
# the routes (fail closed, 404). The secret goes first so a stranger costs no key fetch.
backend_router = _make_router(Depends(require_task_secret), Depends(require_scheduler_oidc))


@worker_router.post("/ping")
@backend_router.post("/ping")
def ping() -> dict[str, str]:
    """Health route for deploy smoke checks (each service answers for itself)."""
    return {"outcome": "ok"}


class RetryHandOffError(Exception):
    """The database failed a retry's hand-off before any paid call: redelivering is safe.

    The hand-off is one compare-and-set on the queued claim. If it did not commit, a redelivery
    can still win it; if it committed and only the reply was lost, the claim changed and the
    redelivery is skipped. Either way at most one run marks.
    """


def run_quiz_marking(
    submission_id: str,
    marking_service: QuizMarkingService,
    *,
    recoverable: bool = True,
    meter: UsageMeter | None = None,
    hold_id: uuid.UUID | None = None,
    usage_exempt: bool = False,
    handoff: datetime | None = None,
) -> str:
    """Claim a quiz submission, then mark it under that claim.

    ``handoff`` is the claim an admin's retry queued the task with
    (``admin_marking.retry_marking``): the run takes that claim over
    (:meth:`~lemely.db.quiz_marking_repo.QuizMarkingService.hand_off_claim`) instead of acquiring
    one, so exactly one delivery marks. A retry is never recoverable: nothing re-queues it, so
    its stop is always recorded on the row.

    ``"ran"``; ``"skipped"`` when a live claim is held elsewhere; ``"superseded"`` when this
    run's claim lapsed and a newer delivery took the job mid-run (this run stopped before its
    next paid call and wrote nothing; the newer run owns the result).

    A run that raises wrote nothing. With ``recoverable`` its claim is left to lapse, and the
    sweep re-queues it; without (inline marking, which no sweep covers) the stop is recorded on
    the row. A database error during the retry hand-off raises :class:`RetryHandOffError`.

    Billing (option B, "hold survives"): the submission's one usage hold is found again from
    ``hold_id`` or, without one, from the submission (:func:`marking_hold_id`), so a retry, a
    redelivery, a takeover and a sweep re-queue all run under it. It is settled with the marks
    and released with a recorded failure, in those claim-fenced transactions; a run that lost
    its claim or raised leaves it for the run that owns the job next.
    """
    # DS10: scope this run's bus events to the submission, so marking's per-question progress
    # events reach no other student's open stream or teacher's live tracker.
    token = current_run_id.set(f"quiz:{submission_id}")
    try:
        if handoff is None:
            claim = marking_service.acquire_marking_claim(submission_id)
        else:
            try:
                claim = marking_service.hand_off_claim(submission_id, handoff)
            except SQLAlchemyError as exc:
                raise RetryHandOffError(f"Hand-off of {submission_id} not recorded") from exc
        if claim is None:
            log.info("quiz_marking_skipped_already_claimed", submission_id=submission_id)
            return "skipped"
        job: MeteredJob | None = None
        try:
            if meter is None or (not meter.enforcing and hold_id is None):
                result = marking_service.mark_submission(submission_id, claim=claim)
            else:
                target = meter.read(lambda session: quiz_marking_target(session, submission_id))
                if target is None:
                    raise QuizMarkingError("submitted quiz missing from usage lookup")
                request = UsageRequest(
                    actor_user_id=target.student_id,
                    actor_role=Role.student,
                    action=MeteredAction.MARK_QUIZ,
                    subject_code=target.subject_code,
                    input_count=target.input_count,
                )
                job = (
                    MeteredJob(
                        None, UsageGrantContext.exempt_for(request), uuid.UUID(submission_id)
                    )
                    if usage_exempt and hold_id is None
                    else meter.marking_job(request, submission_id, hold_id)
                )
                with job.run(fenced=True):
                    result = marking_service.mark_submission(submission_id, claim=claim, hold=job)
        except (UsageBlocked, UsageUnavailable) as exc:
            if isinstance(exc, UsageBlocked):
                log.warning(
                    "quiz_marking_blocked_before_start",
                    submission_id=submission_id,
                    reason=exc.reason.value,
                )
                error = _MARKING_BLOCKED_MESSAGE
            else:
                log.warning("quiz_marking_unavailable_before_start", submission_id=submission_id)
                error = USAGE_UNAVAILABLE_MESSAGE
            recorded = marking_service.record_marking_failure(
                submission_id, error, claim=claim, **_hold(job)
            )
            return "failed" if recorded else "superseded"
        except Exception:
            if not recoverable or handoff is not None:
                try:
                    marking_service.record_interrupted(submission_id, claim, **_hold(job))
                except Exception:
                    log.exception("quiz_marking_stop_not_recorded", submission_id=submission_id)
            raise
        return "superseded" if result.claim_lost else "ran"
    finally:
        current_run_id.reset(token)


def _hold(job: MeteredJob | None) -> dict[str, MeteredJob]:
    """The ``hold`` keyword for a failure record: only when the run had a usage job."""
    return {} if job is None else {"hold": job}


def _run_quiz_marking_outcome(
    submission_id: str,
    marking_service: QuizMarkingService,
    *,
    recoverable: bool = True,
    meter: UsageMeter | None = None,
    hold_id: uuid.UUID | None = None,
    usage_exempt: bool = False,
    handoff: datetime | None = None,
) -> str:
    """:func:`run_quiz_marking`, with a failure turned into ``"failed"`` (the answer stays 200).

    ``mark_submission`` records its own marking failures on the row; these clauses are the net
    for state races (``QuizMarkingError``) and genuine bugs. :class:`RetryHandOffError` passes
    through: nothing was spent, so the caller asks for the delivery again.
    """
    try:
        return run_quiz_marking(
            submission_id,
            marking_service,
            recoverable=recoverable,
            meter=meter,
            hold_id=hold_id,
            usage_exempt=usage_exempt,
            handoff=handoff,
        )
    except RetryHandOffError:
        raise
    except QuizMarkingError as exc:
        log.warning("quiz_marking_trigger_rejected", submission_id=submission_id, error=str(exc))
    except Exception:
        log.exception("quiz_marking_trigger_unexpected_error", submission_id=submission_id)
    return "failed"


@worker_router.post("/quiz-marking")
def quiz_marking(
    body: dict[str, str],
    marking_service: Annotated[QuizMarkingService, Depends(get_quiz_marking_service)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    """Mark one submitted quiz; 200 whatever the outcome (a non-2xx would only re-deliver).

    The one exception is a retry's hand-off the database failed (:class:`RetryHandOffError`):
    no paid call has run and the queued claim is still held, so a 503 asks Cloud Tasks to
    deliver again rather than drop the retry a person confirmed.

    The run's clock is the task's dispatch deadline, which the worker's ``--timeout`` matches: a
    task may last that long, so a rate limit's long ``Retry-After`` is waited out together by
    every call of the run, up to what is left of it. Nothing else has so much (a request on the
    public service ends at 300 s), and a run is never started with a longer one.
    """
    try:
        submission_id = str(uuid.UUID(body["submissionId"]))
        hold_id = uuid.UUID(body["usageJobId"]) if "usageJobId" in body else None
        handoff = _retry_claim(body)
    except (KeyError, ValueError) as exc:
        log.warning("quiz_marking_bad_payload")
        raise HTTPException(
            status_code=422,
            detail=(
                "submissionId and any usageJobId must be UUIDs, "
                "and claim must be a timezone-aware timestamp"
            ),
        ) from exc
    try:
        with run_budget(float(settings.tasks.dispatch_deadline_seconds)):
            outcome = _run_quiz_marking_outcome(
                submission_id,
                marking_service,
                meter=meter,
                hold_id=hold_id,
                usage_exempt=body.get("usageExempt") == "true",
                handoff=handoff,
            )
    except RetryHandOffError as exc:
        log.warning("quiz_marking_handoff_not_recorded", submission_id=submission_id)
        raise HTTPException(status_code=503, detail="Hand-off not recorded; redeliver") from exc
    return {"outcome": outcome}


def _retry_claim(payload: Payload) -> datetime | None:
    """The claim an admin's retry queued the task with, or ``None`` for an ordinary job."""
    raw = payload.get("claim")
    if raw is None:
        return None
    claim = datetime.fromisoformat(str(raw))
    if claim.tzinfo is None:
        raise ValueError("claim must carry a timezone")
    return claim


def _run_inline(payload: Payload) -> None:
    # Nothing redelivers an inline task: a failed hand-off leaves the queued claim to lapse,
    # and the console then lists the quiz for a person to retry.
    try:
        _run_quiz_marking_outcome(
            str(payload["submissionId"]),
            get_quiz_marking_service(),
            recoverable=False,
            meter=get_usage_meter(get_settings()),
            hold_id=uuid.UUID(str(payload["usageJobId"])) if "usageJobId" in payload else None,
            usage_exempt=payload.get("usageExempt") == "true",
            handoff=_retry_claim(payload),
        )
    except RetryHandOffError:
        log.exception("quiz_marking_handoff_not_recorded", submission_id=payload["submissionId"])


register_inline_handler(QUIZ_MARKING_TASK_PATH, _run_inline)


def _run_flashcard_generation_outcome(
    deck_id: str, attempt_id: uuid.UUID, service: FlashcardService, meter: UsageMeter
) -> str:
    """Run one deck's generation: ``"ran"``, ``"skipped"`` (nothing to claim) or ``"failed"``.

    ``run_generation`` records its own model failures on the deck row. Its row-lock claim (only
    while ``generation_deadline_at IS NULL``) waits out a student's read of the deck and fences a
    second delivery, which finds nothing.
    """
    try:
        billing = partial(flashcard_generation_meter, meter) if meter.enforcing else None
        if service.run_generation(deck_id, expected_attempt_id=attempt_id, metering=billing):
            return "ran"
        log.info("flashcard_generation_skipped_not_claimable", deck_id=deck_id)
        return "skipped"
    except Exception:
        log.exception("flashcard_generation_trigger_unexpected_error", deck_id=deck_id)
        return "failed"


@backend_router.post("/flashcards/generate")
def flashcards_generate(
    body: dict[str, str],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
) -> dict[str, str]:
    """Write one deck's cards; 200 whatever the outcome (a non-2xx would only re-deliver)."""
    try:
        deck_id = str(uuid.UUID(body["deckId"]))
        attempt_id = uuid.UUID(body["attemptId"])
    except (KeyError, ValueError) as exc:
        log.warning("flashcard_generation_bad_payload")
        raise HTTPException(status_code=422, detail="deckId and attemptId must be uuids") from exc
    return {"outcome": _run_flashcard_generation_outcome(deck_id, attempt_id, service, meter)}


def _run_flashcards_inline(payload: Payload) -> None:
    _run_flashcard_generation_outcome(
        str(payload["deckId"]),
        uuid.UUID(str(payload["attemptId"])),
        get_flashcard_service(),
        get_usage_meter(get_settings()),
    )


register_inline_handler(FLASHCARD_GENERATION_TASK_PATH, _run_flashcards_inline)


def next_quarter_hour(now: datetime) -> datetime:
    """The first quarter-hour boundary (UTC) strictly after ``now`` (which must be aware)."""
    if now.tzinfo is None:
        raise ValueError("next_quarter_hour needs a timezone-aware datetime")
    utc = now.astimezone(UTC)
    floor = utc.replace(minute=utc.minute // 15 * 15, second=0, microsecond=0)
    return floor + _SWEEP_INTERVAL


def _book_sweep_tick(enqueuer: TaskEnqueuer, tick: datetime) -> str:
    """Book one sweep tick by name: ``created``, ``exists`` (refused by name) or ``failed``."""
    name = f"sweep-{tick:%Y%m%dT%H%M}"
    try:
        created = enqueuer.enqueue(
            TaskSpec(
                name=name, path=SWEEP_TASK_PATH, payload={}, target="backend", schedule_time=tick
            )
        )
    except TaskEnqueueError:
        log.exception("sweep_reschedule_failed", task=name)
        return "failed"
    return "created" if created else "exists"


def _requeue_stuck_marking(enqueuer: TaskEnqueuer, tick: datetime) -> None:
    """End abandoned quiz-marking jobs, then re-enqueue those whose job was lost.

    Every failure is logged, never raised. A job past the recovery window gets a
    ``marking_error`` instead of another paid run (``quiz_marking_repo.RECOVERY_WINDOW``).
    The original task name (``quiz-mark-<id>``) stays unavailable in Cloud Tasks for a while, so
    the retry is named per sweep tick. A duplicate is harmless: the worker's claim lets one
    delivery mark and makes the others skip.
    """
    try:
        marking = get_quiz_marking_service()
        if expired := marking.expire_abandoned():
            log.warning("quiz_marking_abandoned", count=expired)
        stuck = marking.stuck_submission_ids()
    except Exception:
        log.exception("quiz_marking_requeue_scan_failed")
        return
    queued = failures = 0
    for submission_id in stuck:
        spec = TaskSpec(
            name=f"quiz-mark-{submission_id}-r{tick:%Y%m%dT%H%M}",
            path=QUIZ_MARKING_TASK_PATH,
            payload={"submissionId": submission_id},
        )
        try:
            enqueuer.enqueue(spec)
        except TaskEnqueueError:
            log.exception("quiz_marking_requeue_failed", submission_id=submission_id)
            failures += 1
            if failures == _REQUEUE_FAILURE_LIMIT:
                break
        else:
            queued += 1
            failures = 0
    if queued:
        log.warning("quiz_marking_requeued", count=queued)


@backend_router.post("/sweep")
def sweep(
    enqueuer: Annotated[TaskEnqueuer, Depends(get_task_enqueuer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    """Run one sweeper pass, and book the next two quarter hours.

    The pass is :meth:`Sweeper.sweep_exclusive`, the same entry point as the per-minute Scheduler
    trigger (``POST /api/internal/jobs/sweep``) and the in-process loop, so two of them never run
    side by side; a pass that finds the lock held answers ``skipped``.

    Two ticks are booked on every run, before the pass, so one dropped delivery, one failed
    booking, or a clock just before the boundary (which makes the first name the tick's own)
    cannot end the chain: it dies only after two failures in a row. Names
    (``sweep-<UTC quarter hour>``) make a duplicate delivery or a second seed harmless: Cloud
    Tasks refuses the name, and every job is idempotent. The sweeper is resolved only after
    booking, so a sweeper or database failure cannot pre-empt it. Always 200, as for the other
    routes; ``booked`` is ``failed`` only when neither tick was booked.

    With ``marking_via_tasks`` it then re-enqueues quiz marking whose task was lost, after the
    pass (a slow queue API must not delay notifications) and even if the pass failed.
    """
    tick = next_quarter_hour(datetime.now(UTC))
    results = [_book_sweep_tick(enqueuer, tick), _book_sweep_tick(enqueuer, tick + _SWEEP_INTERVAL)]
    booked = "created" if "created" in results else "exists" if "exists" in results else "failed"
    name = f"sweep-{tick:%Y%m%dT%H%M}"
    outcome = "ran"
    try:
        if get_sweeper().sweep_exclusive() is None:
            # The Scheduler trigger or a loop on another replica holds the pass lock and is doing
            # this work; one pass at a time is the rule (``Sweeper.sweep_exclusive``).
            outcome = "skipped"
    except Exception:
        log.exception("sweep_pass_failed")
        outcome = "failed"
    if settings.tasks.marking_via_tasks:
        _requeue_stuck_marking(enqueuer, tick)
    return {"outcome": outcome, "next": name, "booked": booked}
