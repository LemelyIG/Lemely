"""Flashcard endpoints (``/api/student/flashcards/*``, P4.6 chunk C).

A new router file, mirroring ``lemely.web.routers.practice`` exactly: thin,
its own DTOs, and no growth of ``student.py``.

**Student-only and owner-scoped on every read and write.** The router-level
``require_role(Role.student)`` dependency keeps teachers and parents out
entirely — a flashcard deck is a private study artefact with no teacher-
visibility story in this phase, so there is no read-only teacher variant to
add later by accident.

**Another student's deck id is a 404 here, not a 403.** This is a deliberate
divergence from ``practice.py``, which returns 403 for someone else's
practice assignment, and the service keeps the two cases distinct
(:class:`~lemely.db.flashcard_repo.FlashcardNotFoundError` vs
:class:`~lemely.db.flashcard_repo.FlashcardOwnershipError`) so tests can tell
them apart. The reason for collapsing them at the boundary: a practice
assignment is a quiz-shaped object a teacher may also legitimately hold a
reference to, whereas a deck exists only for its one owner. A 403 there would
answer "does this id exist?" for anyone willing to enumerate — an existence
oracle over another student's private study material, bought for nothing. The
403 case is not silently lost: it is still raised, still typed, and still
tested; only its HTTP rendering is flattened.
"""

from __future__ import annotations

import asyncio
import uuid
from functools import partial
from typing import TYPE_CHECKING, Annotated, NoReturn

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response

from lemely.core.metered_actions import MeteredAction
from lemely.db.catalogue_repo import INACTIVE_SUBJECT_MESSAGE, CatalogueService
from lemely.db.flashcard_repo import (
    FlashcardError,
    FlashcardGenerationUnavailableError,
    FlashcardNotFoundError,
    FlashcardOwnershipError,
    FlashcardQueueFullError,
    FlashcardService,
    FlashcardUnavailableError,
    FlashcardValidationError,
)
from lemely.db.models.enums import Role, XpSource
from lemely.db.models.flashcards import DeckGenerationStatus, DeckOrigin, ReviewGrade
from lemely.db.xp_repo import XpService
from lemely.runtime.config import Settings
from lemely.web.cron_auth import require_cron_secret, require_scheduler_oidc
from lemely.web.deps import (
    AuthContext,
    get_catalogue_service,
    get_flashcard_service,
    get_settings,
    get_task_enqueuer,
    get_xp_service,
    require_role,
)
from lemely.web.routers.internal_tasks import FLASHCARD_GENERATION_TASK_PATH
from lemely.web.schemas_flashcards import (
    AddCardRequestDTO,
    CardDTO,
    CreateDeckRequestDTO,
    DeckDetailDTO,
    DeckSummaryDTO,
    DueSessionDTO,
    EditCardRequestDTO,
    GenerateDeckRequestDTO,
    GenerateDeckResponseDTO,
    GenerationStatusDTO,
    NextIntervalsDTO,
    RenameDeckRequestDTO,
    ReviewCardRequestDTO,
    ReviewResultDTO,
    WeakTopicDTO,
)
from lemely.web.tasks import InlineEnqueuer, TaskEnqueueError, TaskEnqueuer, TaskSpec
from lemely.web.usage import (
    UsageMeter,
    flashcard_generation_meter,
    get_usage_meter,
    request_from_auth,
)
from lemely.web.xp_awards import award_xp_safely

if TYPE_CHECKING:
    from lemely.db.flashcard_repo import (
        CardView,
        DeckDetail,
        DeckSummary,
        DueSession,
        GenerationState,
        ReviewOutcome,
    )

router = APIRouter(
    prefix="/api/student/flashcards", dependencies=[Depends(require_role(Role.student))]
)
worker_router = APIRouter()
log = structlog.get_logger(__name__)


def _require_flashcard_secret(
    settings: Annotated[Settings, Depends(get_settings)],
    x_cron_secret: Annotated[str | None, Header()] = None,
) -> None:
    """Refuse unless the legacy scheduler call carried the flashcard worker secret."""
    require_cron_secret(settings.flashcard_worker_secret, x_cron_secret)


@worker_router.post(
    "/api/internal/flashcards/generate",
    include_in_schema=False,
    # Before a rejected call constructs the service: the secret, then a verified OIDC token.
    dependencies=[Depends(_require_flashcard_secret), Depends(require_scheduler_oidc)],
)
async def process_generation_queue(
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
) -> dict[str, int]:
    """Run a bounded batch in a scheduler request, with CPU available until it finishes.

    The Cloud Scheduler job behind this route is the generation driver while ``TASKS_BACKEND``
    is not ``cloud``, and stays a harmless safety net after: a deck's row-lock claim fences a
    deck a Cloud Task already took. Retire it once every environment runs ``cloud``.
    """
    run = (
        partial(service.run_generation, metering=partial(flashcard_generation_meter, meter))
        if meter.enforcing
        else service.run_generation
    )
    claimed = await asyncio.gather(*(asyncio.to_thread(run) for _ in range(4)))
    return {"claimed": sum(claimed)}


def _enqueue_generation(
    enqueuer: TaskEnqueuer, deck_id: uuid.UUID, attempt_id: uuid.UUID | None
) -> None:
    """Hand one deck attempt to the task backend; call only after its row is committed.

    A failure is logged and never fails the request: the deck stays queued, the scheduler route
    still picks it up, and the stale rule (``generation_started_at + GENERATION_STALE_AFTER``)
    reports it as failed, retry enabled.
    """
    if isinstance(enqueuer, InlineEnqueuer):
        # backend=inline is today's behaviour: the queued deck is picked up by the scheduler
        # route above. A daemon thread here would run on throttled CPU and may be scaled in.
        return
    if attempt_id is None:
        log.error("flashcard_generation_enqueue_failed", deck_id=str(deck_id), reason="no_attempt")
        return
    spec = TaskSpec(
        name=f"flashcards-{deck_id}-{attempt_id}",
        path=FLASHCARD_GENERATION_TASK_PATH,
        payload={"deckId": str(deck_id), "attemptId": str(attempt_id)},
        target="backend",
    )
    try:
        enqueuer.enqueue(spec)
    except TaskEnqueueError:
        log.exception("flashcard_generation_enqueue_failed", deck_id=str(deck_id))


def _raise_for(exc: FlashcardError) -> NoReturn:
    """Map a :class:`FlashcardError` subclass to the matching :class:`HTTPException`.

    Both :class:`FlashcardNotFoundError` and :class:`FlashcardOwnershipError`
    become 404 — see this module's docstring for why the ownership case is
    not rendered as 403.
    """
    if isinstance(exc, FlashcardNotFoundError | FlashcardOwnershipError):
        raise HTTPException(status_code=404, detail="No such deck or card") from exc
    if isinstance(exc, FlashcardUnavailableError):
        raise HTTPException(status_code=409, detail={"reason": str(exc.reason)}) from exc
    if isinstance(exc, FlashcardQueueFullError):
        raise HTTPException(status_code=429, detail={"reason": "too_many_open_decks"}) from exc
    if isinstance(exc, FlashcardGenerationUnavailableError):
        raise HTTPException(
            status_code=503, detail="Flashcard generation is not configured"
        ) from exc
    raise HTTPException(status_code=422, detail=str(exc)) from exc


def _parse_origin(origin: str) -> DeckOrigin:
    try:
        return DeckOrigin(origin)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Unknown deck origin: {origin!r}") from exc


def _parse_grade(grade: str) -> ReviewGrade:
    try:
        return ReviewGrade(grade)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Unknown review grade: {grade!r}") from exc


def _card_to_dto(card: CardView) -> CardDTO:
    return CardDTO(
        id=str(card.id),
        front=card.front,
        back=card.back,
        position=card.position,
        source=card.source.value,
        sourceQuestionId=card.source_question_id,
        repetitions=card.repetitions,
        easeFactor=card.ease_factor,
        intervalDays=card.interval_days,
        lapses=card.lapses,
        dueAt=card.due_at.isoformat(),
        lastReviewedAt=card.last_reviewed_at.isoformat() if card.last_reviewed_at else None,
        nextIntervalDays=NextIntervalsDTO(**card.next_interval_days),
    )


def _summary_to_dto(deck: DeckSummary) -> DeckSummaryDTO:
    return DeckSummaryDTO(
        id=str(deck.id),
        subjectCode=deck.subject_code,
        topic=deck.topic,
        title=deck.title,
        description=deck.description,
        origin=deck.origin.value,
        cardCount=deck.card_count,
        dueCount=deck.due_count,
        createdAt=deck.created_at.isoformat(),
        newCount=deck.mastery.new,
        learningCount=deck.mastery.learning,
        knownCount=deck.mastery.known,
        marksLost=deck.marks_lost,
        generationStatus=deck.generation_status.value,
        requestedCount=deck.requested_count,
    )


def _detail_to_dto(deck: DeckDetail) -> DeckDetailDTO:
    return DeckDetailDTO(
        id=str(deck.id),
        subjectCode=deck.subject_code,
        topic=deck.topic,
        title=deck.title,
        description=deck.description,
        origin=deck.origin.value,
        dueCount=deck.due_count,
        newCount=deck.mastery.new,
        learningCount=deck.mastery.learning,
        knownCount=deck.mastery.known,
        marksLost=deck.marks_lost,
        generationStatus=deck.generation_status.value,
        requestedCount=deck.requested_count,
        cards=[_card_to_dto(c) for c in deck.cards],
    )


def _generation_to_dto(state: GenerationState) -> GenerationStatusDTO:
    return GenerationStatusDTO(
        deckId=str(state.deck_id),
        status=state.status.value,
        requestedCount=state.requested_count,
        generatedCount=state.generated_count,
        error=state.error,
    )


def _session_to_dto(session: DueSession) -> DueSessionDTO:
    return DueSessionDTO(
        cards=[_card_to_dto(c) for c in session.cards],
        totalDue=session.total_due,
        nextDueAt=session.next_due_at.isoformat() if session.next_due_at else None,
        upcoming=[d.isoformat() for d in session.upcoming],
        againDelayMinutes=session.again_delay_minutes,
    )


def _review_to_dto(outcome: ReviewOutcome, xp_awarded: int) -> ReviewResultDTO:
    return ReviewResultDTO(
        card=_card_to_dto(outcome.card),
        reviewId=str(outcome.review_id),
        grade=outcome.grade.value,
        intervalBeforeDays=outcome.interval_before_days,
        intervalAfterDays=outcome.interval_after_days,
        xpAwarded=xp_awarded,
    )


# -- Decks -------------------------------------------------------------------


@router.get("/decks", response_model=list[DeckSummaryDTO])
def list_decks(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
    subject_code: str | None = None,
) -> list[DeckSummaryDTO]:
    """S-22: the caller's own decks, most recently created first.

    Never anyone else's — the query is owner-scoped in the service, not
    filtered here.
    """
    return [_summary_to_dto(d) for d in service.list_decks(auth.user_id, subject_code=subject_code)]


@router.post("/decks", response_model=DeckSummaryDTO, status_code=201)
def create_deck(
    body: CreateDeckRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
) -> DeckSummaryDTO:
    """Create an empty deck — manual, topic-targeted, or weakness-targeted.

    409 with ``{"reason": "no_weaknesses"}`` when ``origin="weakness"`` and
    the caller has no recorded weaknesses yet: an honest refusal, not a
    silently untargeted empty deck (the same reason vocabulary P4.5 uses).
    """
    try:
        deck = service.create_deck(
            auth.user_id,
            subject_code=body.subjectCode,
            title=body.title,
            description=body.description,
            origin=_parse_origin(body.origin),
            topic=body.topic,
        )
    except FlashcardError as exc:
        _raise_for(exc)
    return _summary_to_dto(deck)


@router.get("/weak-topics", response_model=list[WeakTopicDTO])
def weak_topics(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
    subject_code: str | None = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 6,
) -> list[WeakTopicDTO]:
    """The caller's recorded weak topics, most marks lost first (new-deck sheet chips)."""
    return [
        WeakTopicDTO(
            subjectCode=t.subject_code,
            topic=t.topic,
            marksLost=t.marks_lost,
            accuracyPct=t.accuracy_pct,
        )
        for t in service.weak_topics(auth.user_id, subject_code=subject_code, limit=limit)
    ]


@router.post("/decks/generate", response_model=GenerateDeckResponseDTO, status_code=201)
def generate_deck(
    body: GenerateDeckRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
    enqueuer: Annotated[TaskEnqueuer, Depends(get_task_enqueuer)],
) -> GenerateDeckResponseDTO:
    """Create a writing deck and return after committing it to the generation queue."""
    origin = _parse_origin(body.origin)
    # A caller-supplied topic is never seat-paid. Only server-picked weakness work is.
    job = meter.reserve(
        meter.authorize(
            request_from_auth(
                auth,
                MeteredAction.GENERATE_FLASHCARDS,
                subject_code=body.subjectCode if origin == DeckOrigin.weakness else None,
                input_count=body.count,
            )
        )
    )
    try:
        deck = service.start_generation(
            auth.user_id,
            subject_code=body.subjectCode,
            origin=origin,
            count=body.count,
            topic=body.topic,
            title=body.title,
            attempt_id=job.hold_id,
        )
    except FlashcardError as exc:
        job.release()
        _raise_for(exc)
    except BaseException:
        job.release()
        raise
    _enqueue_generation(enqueuer, deck.id, deck.generation_attempt_id)
    return GenerateDeckResponseDTO(
        deck=_summary_to_dto(deck), requestedCount=body.count, generatedCount=0
    )


@router.get("/decks/{deck_id}", response_model=DeckDetailDTO)
def get_deck(
    deck_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
) -> DeckDetailDTO:
    """One deck and all of its cards. Another student's deck id is a 404."""
    try:
        deck = service.get_deck(auth.user_id, deck_id)
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _detail_to_dto(deck)


@router.patch("/decks/{deck_id}", response_model=DeckSummaryDTO)
def rename_deck(
    deck_id: str,
    body: RenameDeckRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
) -> DeckSummaryDTO:
    """Rename one of the caller's decks. Blank or over 80 characters is 422."""
    try:
        deck = service.rename_deck(auth.user_id, deck_id, title=body.title)
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _summary_to_dto(deck)


@router.get("/decks/{deck_id}/generation", response_model=GenerationStatusDTO)
def generation_status(
    deck_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
) -> GenerationStatusDTO:
    """Where the deck's card writing stands (``writing`` / ``ready`` / ``failed``)."""
    try:
        state = service.generation_status(auth.user_id, deck_id)
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _generation_to_dto(state)


@router.post(
    "/decks/{deck_id}/generation/retry", response_model=GenerationStatusDTO, status_code=200
)
def retry_generation(
    deck_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
    enqueuer: Annotated[TaskEnqueuer, Depends(get_task_enqueuer)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> GenerationStatusDTO:
    """Queue another attempt for a failed deck."""
    job = None
    try:
        if meter.enforcing:
            deck = service.deck_summary(auth.user_id, deck_id)
            if deck.generation_status == DeckGenerationStatus.failed:
                # A retired subject is refused before the hold; the service re-checks it.
                if not catalogue.is_active(deck.subject_code):
                    raise FlashcardValidationError(INACTIVE_SUBJECT_MESSAGE)
                job = meter.reserve(
                    meter.authorize(
                        request_from_auth(
                            auth,
                            MeteredAction.GENERATE_FLASHCARDS,
                            subject_code=deck.subject_code
                            if deck.origin == DeckOrigin.weakness
                            else None,
                            input_count=deck.requested_count or 0,
                        )
                    )
                )
        if job is None:
            state = service.retry_generation(auth.user_id, deck_id)
        else:
            state = service.retry_generation(auth.user_id, deck_id, attempt_id=job.hold_id)
    except FlashcardError as exc:
        if job is not None:
            job.release()
        _raise_for(exc)
    except ValueError as exc:
        if job is not None:
            job.release()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BaseException:
        if job is not None:
            job.release()
        raise
    _enqueue_generation(enqueuer, state.deck_id, state.generation_attempt_id)
    return _generation_to_dto(state)


@router.delete("/decks/{deck_id}/generation")
def discard_failed_generation(
    deck_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
) -> dict[str, bool]:
    """Discard a failed attempt only if the student has not saved any cards."""
    try:
        return {"discarded": service.discard_failed_generation(auth.user_id, deck_id)}
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/decks/{deck_id}", status_code=204)
def delete_deck(
    deck_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
) -> Response:
    """Delete one of the caller's own decks, and every card in it."""
    try:
        service.delete_deck(auth.user_id, deck_id)
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return Response(status_code=204)


# -- Cards -------------------------------------------------------------------


@router.post("/decks/{deck_id}/cards", response_model=CardDTO, status_code=201)
def add_card(
    deck_id: str,
    body: AddCardRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
) -> CardDTO:
    """Add a card the student wrote themselves — always ``source="manual"``."""
    try:
        card = service.add_card(auth.user_id, deck_id, front=body.front, back=body.back)
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _card_to_dto(card)


@router.patch("/cards/{card_id}", response_model=CardDTO)
def edit_card(
    card_id: str,
    body: EditCardRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
) -> CardDTO:
    """Edit a card's wording.

    Rewording an AI card is legitimate; relabelling it as the student's own
    is not, and there is no field on the request body that could ask for it.
    """
    try:
        card = service.edit_card(auth.user_id, card_id, front=body.front, back=body.back)
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _card_to_dto(card)


@router.delete("/cards/{card_id}", status_code=204)
def delete_card(
    card_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
) -> Response:
    """Delete one of the caller's own cards."""
    try:
        service.delete_card(auth.user_id, card_id)
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return Response(status_code=204)


# -- Review ------------------------------------------------------------------


@router.get("/due", response_model=DueSessionDTO)
def due_session(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
    subject_code: str | None = None,
    deck_id: str | None = None,
    limit: Annotated[int | None, Query(ge=1)] = None,
) -> DueSessionDTO:
    """S-22/S-23: due cards, the backlog size, the next due time and the 8-day forecast.

    ``deck_id`` narrows to one of the caller's decks (another student's deck is a 404).

    An empty ``cards`` list is a real, successful state — S-22's "nothing due
    today" — and it carries ``nextDueAt`` so the screen can say *when* rather
    than rendering a bare void.

    ``limit`` is constrained ``ge=1`` at the boundary: it reaches SQL as a
    bare ``LIMIT``, and Postgres rejects a negative one with an error, so an
    unguarded ``?limit=-1`` is a 500 for what is plainly a malformed request.
    """
    try:
        session = service.due_session(
            auth.user_id, subject_code=subject_code, deck_id=deck_id, limit=limit
        )
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _session_to_dto(session)


@router.post("/cards/{card_id}/review", response_model=ReviewResultDTO)
def review_card(
    card_id: str,
    body: ReviewCardRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[FlashcardService, Depends(get_flashcard_service)],
    xp_service: Annotated[XpService, Depends(get_xp_service)],
) -> ReviewResultDTO:
    """Grade one card and reschedule it through the SM-2 scheduler.

    The response returns the interval before and after so the effect of the
    grade is visible rather than something the student has to take on trust.

    P5.2 chunk B, D5.1: ``flashcard_reviewed`` XP is deduped on the new
    review-audit-row id, not the card id — every graded review is a distinct
    act (unlike the other three seams, a card can be reviewed again and again
    on purpose), so the per-source daily cap (D5.1 §3), not dedupe, is what
    stops this from being farmed.

    A body ``clientReviewId`` makes the call idempotent: a repeat with the same key replays the
    stored review (same row id, so the XP dedupe key above holds too) and neither reschedules the
    card nor awards twice. The replay's ``xpAwarded`` is 0, as the award is already recorded.
    """
    try:
        outcome = service.record_review(
            auth.user_id,
            card_id,
            _parse_grade(body.grade),
            client_review_id=body.clientReviewId,
        )
    except FlashcardError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    award = award_xp_safely(
        xp_service,
        user_id=auth.user_id,
        source=XpSource.flashcard_reviewed,
        dedupe_key=str(outcome.review_id),
        subject_code=outcome.subject_code,
        seam="flashcard_reviewed",
    )
    xp_awarded = award.amount if award is not None and award.awarded else 0
    return _review_to_dto(outcome, xp_awarded)


__all__ = ["router"]
