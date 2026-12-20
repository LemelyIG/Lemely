"""Review queue endpoints (``/api/teacher/review/*``, T-07/T-08, P3.4).

Every route is gated to the teacher/school_admin/platform_admin staff triple
(mirroring ``teacher.py``/``classes.py``); row-level ownership is then
enforced inside :class:`~lemely.db.review_repo.ReviewService`, which scopes
every read/mutation to the caller's own visible students (the same
roster-union rule as ``teacher._visible_students``, D3.1). ``platform_admin``
sees no classes, so it sees no review items either — no super-role bypass.

A new router file rather than extending ``teacher.py`` (already ~1400 LOC):
the review queue is its own coherent surface with its own service, DTOs, and
error mapping, and nothing here needs anything ``teacher.py`` privately
defines.
"""

from __future__ import annotations

import base64
import binascii
import math
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, NoReturn

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from lemely.core.team_permissions import TeamPermission
from lemely.db.models.enums import Role
from lemely.db.review_repo import (
    CROP_ABSENT_DETAIL,
    ReviewAlreadyClosedError,
    ReviewError,
    ReviewItemDetail,
    ReviewItemPoint,
    ReviewNotFoundError,
    ReviewOwnershipError,
    ReviewQueueRow,
    ReviewService,
    ReviewSort,
    ReviewValidationError,
    SortKey,
    review_sort_key,
)
from lemely.io.rasterise import looks_like_pdf
from lemely.io.scan_limits import ScanRejectedError
from lemely.io.scan_render import RenderRefused, require_page_in_range
from lemely.io.storage import StorageBackend, StorageObjectNotFoundError

# A runtime import, not a TYPE_CHECKING one: FastAPI resolves
# `Annotated[Settings, Depends(get_settings)]` when the route is registered, and
# a `Settings` that only exists to the type checker makes it a required query
# parameter instead of a dependency — a 422 on every request. Suppressed here
# rather than file-wide (the blanket `TC001`/`TC002`/`TC003` ignore the sibling
# routers carry in `pyproject.toml`) so a future type-only import in this file
# still gets flagged.
from lemely.runtime import sandbox
from lemely.runtime.config import Settings  # noqa: TC001
from lemely.web.deps import (
    AuthContext,
    TeamActor,
    get_review_service,
    get_settings,
    get_storage_backend,
    require_role,
    require_team_permission,
)
from lemely.web.schemas_review import (
    BulkApproveRequestDTO,
    BulkApproveResponseDTO,
    BulkApproveSkipDTO,
    DismissReviewRequestDTO,
    ResolveReviewRequestDTO,
    ReviewBreakdownDTO,
    ReviewItemDetailDTO,
    ReviewItemPointDTO,
    ReviewQueueItemDTO,
    ReviewQueueListDTO,
)
from lemely.web.upload_utils import SANDBOX_FAILED_DETAIL, sandbox_failure_to_http

if TYPE_CHECKING:
    from lemely.core.schemas import SourceBox

log = structlog.get_logger(__name__)

# Mirrors teacher.py's/classes.py's staff triple.
_STAFF_ROLES = (Role.teacher, Role.school_admin, Role.platform_admin)

router = APIRouter(
    prefix="/api/teacher/review", dependencies=[Depends(require_role(*_STAFF_ROLES))]
)

# Paymob billing Phase 03 (spec §2.3): an assistant may use these for their lead teacher.
# Each passes the router's STAFF triple, so the wired role guard is unchanged.
_TEAM_VIEW = require_team_permission(TeamPermission.VIEW_RESULTS, *_STAFF_ROLES)
_TEAM_MARK = require_team_permission(TeamPermission.MARK, *_STAFF_ROLES)


# ---------------------------------------------------------------------------
# Error mapping.
# ---------------------------------------------------------------------------


def _raise_for(exc: ReviewError) -> NoReturn:
    """Map a :class:`ReviewError` subclass to the matching :class:`HTTPException`.

    An item outside the caller's scope is the same 404, with the same body, as
    an id that names no item (#248): a 403 for one and a 404 for the other let
    a teacher learn by status code which ids exist in other schools. The
    service gives both errors the same message; this gives them the same code.
    """
    if isinstance(exc, ReviewNotFoundError | ReviewOwnershipError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ReviewAlreadyClosedError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ReviewValidationError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise HTTPException(status_code=409, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Cursor encode/decode.
# ---------------------------------------------------------------------------

_CURSOR_SEP = "|"
_CURSOR_V2 = "v2"


def _encode_cursor(row: ReviewQueueRow, sort: ReviewSort) -> str:
    """Opaque keyset cursor for ``row`` under ``sort``.

    ``oldest`` keeps the original urlsafe-base64 ``"<iso created_at>|<uuid>"``
    so a cursor issued before L5 still continues. The other sorts carry the
    full :data:`~lemely.db.review_repo.SortKey` and the sort it belongs to, so a
    cursor can never be replayed under a different order.
    """
    if sort == "oldest":
        raw = f"{row.created_at.isoformat()}{_CURSOR_SEP}{row.item_id}"
    else:
        flag, value, created_at, item_id = review_sort_key(row, sort)
        raw = _CURSOR_SEP.join(
            [_CURSOR_V2, sort, str(flag), repr(value), created_at.isoformat(), str(item_id)]
        )
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _decode_cursor(cursor: str, sort: ReviewSort) -> SortKey:
    """Inverse of :func:`_encode_cursor`.

    A 422 for anything that does not round-trip or that was issued for another sort.
    """
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        parts = raw.split(_CURSOR_SEP)

        def aware_datetime(value: str) -> datetime:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("cursor timestamp must have a timezone")
            return parsed

        if parts[0] == _CURSOR_V2:
            _, cursor_sort, flag, value, created_at_str, item_id_str = parts
            if cursor_sort != sort:
                raise ValueError("cursor belongs to another sort")
            sort_value = float(value)
            if not math.isfinite(sort_value):
                raise ValueError("cursor sort value is not finite")
            return (
                int(flag),
                sort_value,
                aware_datetime(created_at_str),
                uuid.UUID(item_id_str),
            )
        if sort != "oldest":
            raise ValueError("cursor belongs to another sort")
        created_at_str, item_id_str = raw.split(_CURSOR_SEP, 1)
        return (0, 0.0, aware_datetime(created_at_str), uuid.UUID(item_id_str))
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise HTTPException(status_code=422, detail="Malformed cursor") from exc


# ---------------------------------------------------------------------------
# DTO conversion.
# ---------------------------------------------------------------------------


def _row_to_dto(row: ReviewQueueRow) -> ReviewQueueItemDTO:
    return ReviewQueueItemDTO(
        itemId=str(row.item_id),
        source=row.source,
        attemptId=str(row.attempt_id) if row.attempt_id else None,
        paperId=str(row.paper_id) if row.paper_id else None,
        questionResultId=str(row.question_result_id) if row.question_result_id else None,
        studentId=str(row.student_id) if row.student_id else None,
        studentDisplayName=row.student_display_name,
        classId=str(row.class_id) if row.class_id else None,
        className=row.class_name,
        subjectCode=row.subject_code,
        paperNumber=row.paper_number,
        paperVariant=row.paper_variant,
        sessionMonth=row.session_month,
        sessionYear=row.session_year,
        questionId=row.question_id,
        reason=row.reason.value,
        status=row.status.value,
        createdAt=row.created_at.isoformat(),
        waitingHours=round(row.waiting_hours, 2),
        aiAwardedMarks=row.ai_awarded_marks,
        maximumMarks=row.maximum_marks,
        confidenceScore=row.confidence_score,
        reviewReason=row.review_reason,
    )


def _breakdown_to_dto(breakdown: dict[str, object] | None) -> ReviewBreakdownDTO | None:
    if breakdown is None:
        return None
    return ReviewBreakdownDTO.model_validate(breakdown)


def _point_to_dto(point: ReviewItemPoint) -> ReviewItemPointDTO:
    return ReviewItemPointDTO(
        markPointId=point.mark_point_id,
        pointText=point.point_text,
        awarded=point.awarded,
        studentSelfmark=point.student_selfmark,
        studentEvidence=point.student_evidence,
        evidenceVerdict=point.evidence_verdict,
        verdict=point.verdict,
        evidenceSpan=point.evidence_span,
        ecfApplied=point.ecf_applied,
        rationale=point.rationale,
        ordinal=point.ordinal,
        markType=point.mark_type,
        tariff=point.tariff,
        groupKey=point.group_key,
        groupMaxMarks=point.group_max_marks,
    )


def _detail_to_dto(detail: ReviewItemDetail) -> ReviewItemDetailDTO:
    row = detail.row
    return ReviewItemDetailDTO(
        itemId=str(row.item_id),
        source=row.source,
        attemptId=str(row.attempt_id) if row.attempt_id else None,
        paperId=str(row.paper_id) if row.paper_id else None,
        questionResultId=str(row.question_result_id) if row.question_result_id else None,
        studentId=str(row.student_id) if row.student_id else None,
        studentDisplayName=row.student_display_name,
        classId=str(row.class_id) if row.class_id else None,
        className=row.class_name,
        subjectCode=row.subject_code,
        paperNumber=row.paper_number,
        paperVariant=row.paper_variant,
        sessionMonth=row.session_month,
        sessionYear=row.session_year,
        questionId=row.question_id,
        reason=row.reason.value,
        status=row.status.value,
        createdAt=row.created_at.isoformat(),
        waitingHours=round(row.waiting_hours, 2),
        aiAwardedMarks=row.ai_awarded_marks,
        maximumMarks=row.maximum_marks,
        confidenceScore=row.confidence_score,
        studentAnswer=detail.student_answer,
        expectedAnswer=detail.expected_answer,
        topic=detail.topic,
        matchedPointIds=detail.matched_point_ids,
        feedback=detail.feedback,
        markerSource=detail.marker_source,
        reviewReason=detail.review_reason,
        isOverridden=detail.is_overridden,
        teacherAwardedMarks=detail.teacher_awarded_marks,
        teacherNote=detail.teacher_note,
        teacherBreakdown=_breakdown_to_dto(detail.teacher_breakdown),
        overriddenBy=str(detail.overridden_by) if detail.overridden_by else None,
        overriddenAt=detail.overridden_at.isoformat() if detail.overridden_at else None,
        resolutionNote=detail.resolution_note,
        resolvedBy=str(detail.resolved_by) if detail.resolved_by else None,
        resolvedAt=detail.resolved_at.isoformat() if detail.resolved_at else None,
        points=[_point_to_dto(p) for p in detail.points],
        hasSourceBox=detail.has_source_box,
        challengeReason=detail.challenge_reason,
        sourcePage=detail.source_page + 1 if detail.source_page is not None else None,
    )


# ---------------------------------------------------------------------------
# Routes.
# ---------------------------------------------------------------------------


@router.get("", response_model=ReviewQueueListDTO)
def list_review_queue(
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    service: Annotated[ReviewService, Depends(get_review_service)],
    class_id: Annotated[list[str] | None, Query()] = None,
    reason: Annotated[list[str] | None, Query()] = None,
    subject: Annotated[list[str] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    min_age_hours: float | None = None,
    sort: ReviewSort = "oldest",
    limit: int = 50,
    cursor: str | None = None,
) -> ReviewQueueListDTO:
    """T-07: every open review item across the caller's own students, paginated.

    Filters by class, reason, and minimum waiting age. A malformed
    (non-UUID) ``class_id`` is a clean 422, never a 500. ``limit`` (1..200,
    default 50) bounds the page size; ``cursor``, when given, continues a
    previous page (an unparseable cursor is a 422, never a 500 or a silent
    reset to page one).

    ``total`` (C3d) is the count of every item matching every filter
    (``class_id``/``reason``/``subject``/``q``/``min_age_hours``), ignoring
    ``limit``/``cursor`` — computed by
    ``service.list_queue`` from the same single query that produces the page,
    so `total` can never drift from (or leak beyond) what the page itself is
    allowed to see. Cursor filtering and limit padding/slicing live entirely
    in ``ReviewService.list_queue`` (the keyset-cursor predicate is not
    re-implemented here); this route only turns its ``ReviewQueuePage`` into
    the wire DTO.

    L5: ``class_id``, ``reason`` and ``subject`` may repeat (any of). ``q``
    searches name, class, paper code and question. ``sort`` is one of
    :data:`~lemely.db.review_repo.REVIEW_SORTS` (``oldest`` is the default and
    unchanged); an unknown value is a 422. ``cursor`` is tied to the sort it was
    issued under. ``subjectCodes`` feeds the Paper filter; ``hasHistory`` is
    false only on first run.
    """
    auth = actor.auth
    if not 1 <= limit <= 200:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
    parsed_cursor = _decode_cursor(cursor, sort) if cursor is not None else None
    try:
        result = service.list_queue(
            auth.user_id,
            auth.role,
            class_ids=class_id,
            reasons=reason,
            subject_codes=subject,
            search=q,
            min_age_hours=min_age_hours,
            sort=sort,
            limit=limit,
            cursor=parsed_cursor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    has_more = len(result.rows) > limit
    page = result.rows[:limit]
    next_cursor = _encode_cursor(page[-1], sort) if has_more else None
    return ReviewQueueListDTO(
        items=[_row_to_dto(row) for row in page],
        nextCursor=next_cursor,
        total=result.total,
        subjectCodes=result.subject_codes,
        hasHistory=result.has_history,
    )


@router.get("/{item_id}", response_model=ReviewItemDetailDTO)
def get_review_item(
    item_id: str,
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    service: Annotated[ReviewService, Depends(get_review_service)],
) -> ReviewItemDetailDTO:
    """T-08: full detail for one review item.

    An item outside the caller's scope and an id that maps to no item
    anywhere are the same 404 with the same body (#248); a malformed
    (non-UUID) id is a clean 422.
    """
    auth = actor.auth
    try:
        detail = service.get_item(auth.user_id, auth.role, item_id)
    except (ReviewNotFoundError, ReviewOwnershipError) as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _detail_to_dto(detail)


def _require_renderable_box(box: SourceBox, *, item_id: str) -> None:
    """Re-check a box read back from columns before any pixel arithmetic runs.

    :class:`~lemely.core.schemas.SourceBox`'s validator runs at construction
    only — ``model_copy``/``model_construct`` do not re-run it — so a box that
    reached this route through a copy, or out of columns written before
    ``ck_question_results_source_box_positive_area`` existed, is not guaranteed
    sane. ``PIL.Image.crop`` does not raise on an inverted or zero-area
    rectangle: it returns an empty or garbage image. That would render as a
    blank crop beside a real student's answer, the one outcome
    ``CorrectedQuestion.source_box`` forbids ("absence must render as absence,
    never as a failed crop"). So the bounds and the area are checked here and
    the route fails closed, rather than inferring either from what came out.
    """
    ymin, xmin, ymax, xmax = box.box
    # ``page`` first, and not folded into the route's ``>= doc.page_count``
    # bound: ``SourceBox.page``'s ``ge=0`` is validator-only too, that bound does
    # not exclude a negative, and ``doc.load_page(-1)`` does not raise — it
    # returns the LAST page. So an unvalidated ``page=-1`` served the wrong
    # region of the wrong page with a 200 and every appearance of success, which
    # is worse than any of the coordinate cases below.
    if box.page < 0 or not (0 <= ymin < ymax <= 1000 and 0 <= xmin < xmax <= 1000):
        log.warning("review_crop_box_unusable", item_id=item_id, page=box.page, box=box.box)
        raise HTTPException(status_code=422, detail="Stored crop region is not renderable")


#: The crop's renders, run in :data:`~lemely.runtime.sandbox.INTERACTIVE_WORKER`
#: (#260). Named by dotted path: the worker imports them in its child.
CROP_PDF_TARGET = "lemely.io.scan_render.crop_pdf_scan"
CROP_IMAGE_TARGET = "lemely.io.scan_render.crop_image_scan"
PAGE_PDF_TARGET = "lemely.io.scan_render.page_pdf_scan"
PAGE_IMAGE_TARGET = "lemely.io.scan_render.page_image_scan"

#: The log event for each :class:`RenderRefused` reason the crop can meet.
_RENDER_REFUSED_EVENTS = {
    "page_out_of_range": "page_out_of_range",
    "page_too_large": "page_too_large",
}


def _render_item_scan(
    item_id: str,
    auth: AuthContext,
    settings: Settings,
    service: ReviewService,
    storage: StorageBackend,
    *,
    pdf_target: str,
    image_target: str,
    event: str,
) -> Response:
    """Shared body of the crop and page routes: one ownership check, one render path.

    ``event`` prefixes every log line (``review_crop`` / ``review_page``) so the
    crop's existing events keep their exact names. Every docstring paragraph of
    :func:`get_review_item_crop` about authorization, the uniform 404 and
    ``no-store`` applies to both routes.
    """
    try:
        object_path, box = service.get_item_crop_source(auth.user_id, auth.role, item_id)
    except ReviewError as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # One spelling of the id in everything this request emits. The lookup logs the
    # canonical form; logging the caller's raw path string here as well would make
    # a single request carry two spellings of one id, for no reason other than that
    # nobody normalised it -- and a reader joining the two lines pays for that.
    # `uuid.UUID` cannot raise: the lookup above already parsed this same value.
    logged_id = str(uuid.UUID(item_id))

    _require_renderable_box(box, item_id=logged_id)

    try:
        data = storage.download(settings.storage.bucket, object_path)
    except StorageObjectNotFoundError:
        # A stored scan is not forever (GCS lifecycle, a cleared dev
        # filesystem). 404 with the same body as every other absence; the
        # reason is here in the log, where "the object expired" and "this item
        # never had a box" need different operational responses.
        log.warning(f"{event}_object_missing", item_id=logged_id, object_path=object_path)
        # Canonicalised (see `logged_id`) so this body is byte-identical to the
        # one the lookup's own absences produce, whatever spelling of the id the
        # caller sent — a difference there would be the oracle this collapse
        # exists to close.
        raise HTTPException(
            status_code=404, detail=CROP_ABSENT_DETAIL.format(item_id=logged_id)
        ) from None

    try:
        # Sniffed from the bytes, not from ``uploads.content_type``, the same
        # way ``rasterise_scan_to_pages`` dispatches, and through the same
        # ``looks_like_pdf``. Anything that is not a PDF is decoded the way
        # extraction decoded it (see ``scan_render.crop_image_scan``).
        #
        # Inside this ``try``: everything PIL does is PIL raising, and
        # ``Image.open`` enforces its own ``MAX_IMAGE_PIXELS`` ceiling. Left
        # outside, a page large enough to trip it escaped as a 500 instead of
        # the 422 every other unrenderable scan gets.
        #
        # Rendered in the interactive worker (#260), which passes arguments by
        # position only. ``crop_image_scan`` takes ``page`` by keyword, and an
        # image has one page, so its page bound is checked here, from the box
        # alone, and the worker crops page 0 (its default).
        timeout = sandbox.sandbox_settings().crop_timeout_seconds
        target: str
        args: tuple[object, ...]
        if looks_like_pdf(data):
            target, args = pdf_target, (data, box.page, list(box.box))
        else:
            require_page_in_range(box.page, 1)
            target, args = image_target, (data, list(box.box))
        crop = sandbox.INTERACTIVE_WORKER.call(target, *args, timeout=timeout, result_type=bytes)
    except RenderRefused as exc:
        # The refusal's message is the user's; its reason picks the log event.
        # ``page`` is the stored box's, which the render does not echo back.
        log.warning(
            f"{event}_{_RENDER_REFUSED_EVENTS.get(exc.reason, 'render_refused')}",
            item_id=logged_id,
            page=box.page,
            **exc.fields,
        )
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ScanRejectedError as exc:
        log.warning(
            f"{event}_scan_rejected",
            item_id=logged_id,
            page=box.page,
            reason=exc.reason,
            detail=str(exc),
        )
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except sandbox.SandboxFailure as exc:
        # Timeout, memory, a crashed child or an unexpected error in it: a fixed
        # 422. No worker to render in: 503. The failure itself goes to the log.
        raise sandbox_failure_to_http(
            exc, event=f"{event}_render_failed", item_id=logged_id
        ) from exc
    except Exception as exc:
        # The in-process path (sandbox disabled), where the renderer's own
        # exceptions arrive unchanged. A scan that cannot be rendered is not a
        # server fault — it is a stored file that is not the document type it
        # claimed to be, or one whose page geometry no renderer will accept.
        # The renderer's own message is for the log; the client gets a fixed one.
        log.warning(f"{event}_render_failed", item_id=logged_id, error=str(exc))
        raise HTTPException(status_code=422, detail=SANDBOX_FAILED_DETAIL) from exc

    # Never stored. The bytes do not change for an item id, but who may see
    # them does: a student leaves a class, a teacher signs out of a shared
    # school computer. The browser cache is keyed by URL, not by the bearer
    # token, so a cached crop would reopen with no authorization check at all.
    return Response(
        content=crop,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get(
    "/{item_id}/crop",
    responses={200: {"content": {"image/png": {}}, "description": "The boxed region of the scan"}},
)
def get_review_item_crop(
    item_id: str,
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[ReviewService, Depends(get_review_service)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
) -> Response:
    """Render the region of the student's scan this question's answer was read from.

    Question-level, not per mark point: marking is text-only, so the marker
    never sees the page and cannot attribute a region to one mark point. This
    answers "where did this answer come from".

    A ``def`` route, not ``async def``: FastAPI runs a synchronous handler in
    its own worker thread, so the blocking ``storage.download`` needs no
    explicit ``anyio.to_thread`` wrap — the same reasoning ``get_paper_preview``
    records.

    Authorization comes from :meth:`ReviewService.get_item_crop_source`, which
    applies the review item's own visibility rule. This route does not resolve
    ownership itself, and must not learn to: an image endpoint that resolves
    its own is where IDOR gets written, because it reads as "just serve bytes".

    Every "there is no image here" — an item outside the caller's scope, no
    such item, no upload or scan, no box, or a stored object that has
    expired — answers with the same 404 and the same body, so the response
    cannot be used to learn which ids exist in other schools, which of the
    caller's students have scans on file, or why a crop is missing (triage F9,
    #248). The distinguishable reason is logged server-side instead.
    Ownership is checked before any of those absences is evaluated, so an
    out-of-scope caller learns nothing about scans at all. The denial status
    matches :func:`get_review_item`'s, and
    ``test_crop_route_refuses_a_caller_who_cannot_see_the_student`` pins that
    by comparison.
    """
    return _render_item_scan(
        item_id,
        actor.auth,
        settings,
        service,
        storage,
        pdf_target=CROP_PDF_TARGET,
        image_target=CROP_IMAGE_TARGET,
        event="review_crop",
    )


@router.get(
    "/{item_id}/page",
    responses={
        200: {"content": {"image/png": {}}, "description": "The whole page, answer outlined"}
    },
)
def get_review_item_page(
    item_id: str,
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    settings: Annotated[Settings, Depends(get_settings)],
    service: Annotated[ReviewService, Depends(get_review_service)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
) -> Response:
    """The whole page this answer is on, with its region outlined (L5 "Whole page").

    Same ownership rule, absences, status codes, sandbox and ``no-store`` as
    :func:`get_review_item_crop`: both go through :func:`_render_item_scan` and
    :meth:`ReviewService.get_item_crop_source`. The box is drawn server-side so
    the client still never receives coordinates.
    """
    return _render_item_scan(
        item_id,
        actor.auth,
        settings,
        service,
        storage,
        pdf_target=PAGE_PDF_TARGET,
        image_target=PAGE_IMAGE_TARGET,
        event="review_page",
    )


@router.post("/bulk-approve", response_model=BulkApproveResponseDTO)
def bulk_approve_review_items(
    body: BulkApproveRequestDTO,
    actor: Annotated[TeamActor, Depends(_TEAM_MARK)],
    service: Annotated[ReviewService, Depends(get_review_service)],
) -> BulkApproveResponseDTO:
    """T-07 bulk-approve: accept-as-is every id in scope; skip-and-report the rest.

    A malformed (non-UUID) id anywhere in ``itemIds`` is a clean 422, never a
    500 — checked up front, before any item is touched. See
    ``ReviewService.bulk_approve``'s docstring for why the *scope* check
    (not_found/already_closed) is skip-and-report rather than
    all-or-nothing; malformed input is a different failure mode and is
    rejected wholesale.
    """
    auth = actor.auth
    try:
        item_ids = [uuid.UUID(raw) for raw in body.itemIds]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result = service.bulk_approve(auth.user_id, auth.role, item_ids)
    return BulkApproveResponseDTO(
        approved=[str(item_id) for item_id in result.approved],
        skipped=[
            BulkApproveSkipDTO(itemId=str(skip.item_id), reason=skip.reason)
            for skip in result.skipped
        ],
    )


@router.post("/{item_id}/resolve", response_model=ReviewQueueItemDTO)
def resolve_review_item(
    item_id: str,
    body: ResolveReviewRequestDTO,
    actor: Annotated[TeamActor, Depends(_TEAM_MARK)],
    service: Annotated[ReviewService, Depends(get_review_service)],
) -> ReviewQueueItemDTO:
    """T-08: accept the AI mark as-is, or override it with a note to the student.

    Authz mirrors ``get_review_item``. An already-resolved/dismissed item is a
    409; an out-of-range ``overrideMarks`` (or one supplied for an item with no
    underlying question result) is a 422.
    """
    auth = actor.auth
    breakdown = body.breakdown.model_dump(exclude_none=True) if body.breakdown is not None else None
    try:
        row = service.resolve(
            auth.user_id,
            auth.role,
            item_id,
            override_marks=body.overrideMarks,
            breakdown=breakdown,
            note=body.note,
        )
    except (
        ReviewNotFoundError,
        ReviewOwnershipError,
        ReviewAlreadyClosedError,
        ReviewValidationError,
    ) as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _row_to_dto(row)


@router.post("/{item_id}/dismiss", response_model=ReviewQueueItemDTO)
def dismiss_review_item(
    item_id: str,
    body: DismissReviewRequestDTO,
    actor: Annotated[TeamActor, Depends(_TEAM_MARK)],
    service: Annotated[ReviewService, Depends(get_review_service)],
) -> ReviewQueueItemDTO:
    """T-08: dismiss an integrity flag. No student-visible record survives this.

    Authz mirrors ``get_review_item``. An already-resolved/dismissed item is a
    409; dismissing a non-integrity item (``low_confidence``/``manual``) is a
    422 — see ``ReviewService.dismiss``.
    """
    auth = actor.auth
    try:
        row = service.dismiss(auth.user_id, auth.role, item_id, note=body.note)
    except (
        ReviewNotFoundError,
        ReviewOwnershipError,
        ReviewAlreadyClosedError,
        ReviewValidationError,
    ) as exc:
        _raise_for(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _row_to_dto(row)


__all__ = ["router"]
