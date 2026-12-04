"""Platform-admin switches, audit history and drain of the missing-pages feature (B8 S6).

Design v17 §6.1 (switching is admin-only with an audit trail) and §6.2 (switch off, preview,
drain, re-enable). Contract: ``.superpowers/sdd/s6-contract.md``. ``platform_admin`` only
by token *and* by the stored row (:func:`require_stored_platform_admin`) on every route; every
answer, 401/403/422 included, is ``private, no-store`` (the ``TutoringRoute`` route class);
errors are ``{"detail": {"code": ...}}``.

* ``GET /api/admin/missing-pages``: both switches and the first history page.
* ``GET /api/admin/missing-pages/history?cursor=``: a later history page (25, newest first).
* ``POST /api/admin/missing-pages/switches/{name}``: switch on or off. A real change writes one
  ``admin_audit_log`` row in the same transaction; the same state again writes nothing.
* ``GET /api/admin/missing-pages/switches/{name}/drain-preview``: counts only, no ids.
* ``POST /api/admin/missing-pages/switches/{name}/drain``: drain batches, one transaction and
  commit each (never one long transaction), until done or :data:`DRAIN_TIME_BUDGET_S`; the
  client calls again while ``done`` is false. Each batch that changed anything writes its audit
  row inside its own transaction (all of one call share a ``callId``), so committed work is
  never unaudited, whatever stops the call.

Every transaction that locks the switch rows sets ``lock_timeout`` (:data:`LOCK_TIMEOUT`) first,
and every drain batch and drain preview ``statement_timeout`` (:data:`STATEMENT_TIMEOUT`). A held
lock, a deadlock, a serialization failure or a batch or preview over its time answers 503
``busy_retry``.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Final

import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import OperationalError

from lemely.core.keyset import CursorError, decode_cursor, encode_cursor
from lemely.db import missing_pages_admin_repo as admin_repo
from lemely.db import missing_pages_drain
from lemely.db.missing_pages_drain import DrainBlockedError
from lemely.db.missing_pages_repo import (
    MAIN_SWITCH,
    MCQ_SWITCH,
    MissingPagesError,
    NotFoundError,
    lock_switches,
    switch_off,
    switch_on,
)
from lemely.db.session import get_sessionmaker
from lemely.web.deps import AuthContext, get_settings, require_stored_platform_admin
from lemely.web.schemas_admin_missing_pages import (
    AdminRefDTO,
    DrainPreviewDTO,
    DrainRequestDTO,
    DrainResultDTO,
    HistoryPageDTO,
    HistoryRowDTO,
    OverviewDTO,
    SwitchAfterDTO,
    SwitchChangeDTO,
    SwitchDTO,
    SwitchStateDTO,
)
from lemely.web.tutoring_http import TutoringRoute

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.missing_pages_admin_repo import AuditState, HistoryEntry, HistoryKey, SwitchView
    from lemely.db.missing_pages_drain import DrainResult
    from lemely.db.missing_pages_repo import Switch

log = structlog.get_logger(__name__)

#: ``TutoringRoute`` sets ``private, no-store`` on every response, the guards' 401/403 and
#: FastAPI's 422 included.
router = APIRouter(
    prefix="/api/admin/missing-pages", tags=["missing-pages"], route_class=TutoringRoute
)

_NO_STORE: Final = {"Cache-Control": "private, no-store"}
#: How long any statement here waits for a lock before the route answers ``busy_retry``.
LOCK_TIMEOUT = "5s"
#: Records per drain batch: each batch is one short transaction under the switch locks.
DRAIN_BATCH_SIZE = 50
#: A drain call stops starting batches after this many seconds and answers ``done: false``.
DRAIN_TIME_BUDGET_S = 20.0
#: How long one statement of a drain batch may run before it is cancelled (``busy_retry``).
STATEMENT_TIMEOUT = "10s"
_HISTORY_CURSOR: Final = "missing_pages_history"
#: Lock not available, deadlock, serialization failure, statement timeout: retry later.
_BUSY_SQLSTATES: Final = frozenset({"55P03", "40P01", "40001", "57014"})


def get_missing_pages_admin_sessionmaker() -> sessionmaker[Session]:
    """The process-wide sessionmaker (overridden in tests)."""
    return get_sessionmaker(get_settings())


Sessions = Annotated["sessionmaker[Session]", Depends(get_missing_pages_admin_sessionmaker)]


AdminAuth = Annotated[AuthContext, Depends(require_stored_platform_admin)]


def run_drain_batch(session: Session, name: str, *, actor_id: uuid.UUID, epoch: int) -> DrainResult:
    """One drain batch in the caller's transaction: the one place the route calls the drain.

    ``epoch`` is the one the admin's preview reported; the drain refuses another ``stale_drain``.
    """
    return missing_pages_drain.drain(
        session, name, actor_id=actor_id, epoch=epoch, batch_size=DRAIN_BATCH_SIZE
    )


# --- errors --------------------------------------------------------------------------------------


def _error(status: int, code: str, **extra: object) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, **extra}, headers=_NO_STORE)


def _refusal(exc: MissingPagesError) -> HTTPException:
    """The refusal's status and code; any 503 (S3's ``LockOrderError``) is ``busy_retry``."""
    if exc.status == 503:
        return _busy()
    if isinstance(exc, DrainBlockedError):
        return _error(409, exc.code, blockers=exc.blockers)
    return _error(exc.status, exc.code)


def _sqlstate(exc: BaseException) -> str | None:
    orig = exc.orig if isinstance(exc, OperationalError) else None
    state = getattr(orig, "sqlstate", None)
    return state if isinstance(state, str) else None


def _is_busy(exc: OperationalError) -> bool:
    return _sqlstate(exc) in _BUSY_SQLSTATES


def _busy() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": "busy_retry"},
        headers={**_NO_STORE, "Retry-After": "2"},
    )


def _require_known(name: str) -> None:
    if name not in admin_repo.SWITCH_NAMES:
        raise _error(404, "not_found")


def _bound_lock_wait(session: Session, *, statement_timeout: str | None = None) -> None:
    """``SET LOCAL lock_timeout`` (and ``statement_timeout``) for this transaction only.

    Bound parameters, never interpolated.
    """
    session.execute(
        sa.text("SELECT set_config('lock_timeout', :value, true)"), {"value": LOCK_TIMEOUT}
    )
    if statement_timeout is not None:
        session.execute(
            sa.text("SELECT set_config('statement_timeout', :value, true)"),
            {"value": statement_timeout},
        )


def _locked(session: Session, name: str) -> Switch:
    """Both switch rows FOR UPDATE (main then MCQ, the §4.1 order); ``name``'s row."""
    rows = lock_switches(session, exclusive=True)
    row = {MAIN_SWITCH: rows.main, MCQ_SWITCH: rows.mcq}[name]
    if row is None:
        raise NotFoundError
    return row


# --- DTOs ----------------------------------------------------------------------------------------


def _switch_dto(view: SwitchView) -> SwitchDTO:
    changed_by = (
        AdminRefDTO(id=view.changed_by_id, name=view.changed_by_name)
        if view.changed_by_id is not None
        else None
    )
    return SwitchDTO(
        name=view.name,
        enabled=view.enabled,
        draining=view.draining,
        epoch=view.epoch,
        changedAt=view.changed_at,
        changedBy=changed_by,
        missing=view.missing,
    )


_STATE_KEYS: Final = ("enabled", "draining", "epoch")
_AFTER_KEYS: Final = (*_STATE_KEYS, "done", "records")


def _state_dto(stored: AuditState | None) -> SwitchStateDTO | None:
    if stored is None:
        return None
    return SwitchStateDTO.model_validate({key: stored[key] for key in _STATE_KEYS})


def _after_dto(stored: AuditState | None) -> SwitchAfterDTO | None:
    """The switch state plus a drain row's ``done`` and ``records`` (its other totals stay put)."""
    if stored is None:
        return None
    return SwitchAfterDTO.model_validate({k: stored[k] for k in _AFTER_KEYS if k in stored})


def _row_dto(entry: HistoryEntry) -> HistoryRowDTO:
    admin = (
        AdminRefDTO(id=entry.admin_id, name=entry.admin_name)
        if entry.admin_id is not None
        else None
    )
    return HistoryRowDTO(
        id=entry.id,
        at=entry.at,
        lastAt=entry.last_at,
        admin=admin,
        switch=entry.switch,
        action=entry.action,
        before=_state_dto(entry.before),
        after=_after_dto(entry.after),
        reason=entry.reason,
    )


def _history(session: Session, after: HistoryKey | None) -> HistoryPageDTO:
    entries, next_key = admin_repo.history_page(session, after=after)
    return HistoryPageDTO(
        rows=[_row_dto(entry) for entry in entries],
        nextCursor=None if next_key is None else encode_cursor(_HISTORY_CURSOR, next_key),
    )


# --- reads ---------------------------------------------------------------------------------------


@router.get("", response_model=OverviewDTO)
def overview(_auth: AdminAuth, sm: Sessions) -> OverviewDTO:
    """Both switches (main, MCQ) and the newest page of their audit history."""
    with sm() as session:
        switches = [_switch_dto(view) for view in admin_repo.read_switches(session)]
        return OverviewDTO(switches=switches, history=_history(session, None))


@router.get("/history", response_model=HistoryPageDTO)
def history(
    _auth: AdminAuth,
    sm: Sessions,
    cursor: Annotated[str | None, Query()] = None,
) -> HistoryPageDTO:
    """The history page after ``cursor`` (the first page without one). Bad cursor: 422."""
    after: HistoryKey | None = None
    if cursor is not None:
        try:
            created_at, row_id = decode_cursor(
                cursor, endpoint=_HISTORY_CURSOR, types=(datetime, uuid.UUID)
            )
        except CursorError as exc:
            raise _error(422, "invalid") from exc
        after = (created_at, row_id)  # type: ignore[assignment]
    with sm() as session:
        return _history(session, after)


# --- switching -----------------------------------------------------------------------------------


@router.post("/switches/{name}", response_model=SwitchDTO)
def change_switch(name: str, body: SwitchChangeDTO, auth: AdminAuth, sm: Sessions) -> SwitchDTO:
    """Turn ``name`` on or off. One audit row per real change, in the change's transaction."""
    _require_known(name)
    actor = uuid.UUID(auth.user_id)
    try:
        with sm.begin() as session:
            _bound_lock_wait(session)
            before = _locked(session, name)
            change = switch_on if body.enabled else switch_off
            after = change(session, name, actor_id=actor, reason=body.reason)
            if after != before:
                admin_repo.record(
                    session,
                    admin_id=actor,
                    action="switch_on" if body.enabled else "switch_off",
                    switch=name,
                    reason=body.reason,
                    before=admin_repo.state_of(before),
                    after=admin_repo.state_of(after),
                )
            view = admin_repo.read_switch(session, name)
    except MissingPagesError as exc:
        raise _refusal(exc) from exc
    except OperationalError as exc:
        if _is_busy(exc):
            raise _busy() from exc
        raise
    return _switch_dto(view)


# --- drain ---------------------------------------------------------------------------------------


@router.get("/switches/{name}/drain-preview", response_model=DrainPreviewDTO)
def drain_preview(name: str, _auth: AdminAuth, sm: Sessions) -> DrainPreviewDTO:
    """What a drain of ``name`` would do now: counts and notices by role, never ids."""
    _require_known(name)
    try:
        with sm.begin() as session:
            _bound_lock_wait(session, statement_timeout=STATEMENT_TIMEOUT)
            preview = missing_pages_drain.preview_drain(session, name)
    except MissingPagesError as exc:
        raise _refusal(exc) from exc
    except OperationalError as exc:
        if _is_busy(exc):
            raise _busy() from exc
        raise
    owners = sum(1 for notice in preview.notices if notice.role == "owner")
    return DrainPreviewDTO(
        epoch=preview.epoch,
        pending=preview.pending,
        records=preview.records,
        livePublications=preview.live_publications,
        restorablePublications=preview.restorable_publications,
        generationsToWithdraw=preview.generations_to_withdraw,
        claimsToSupersede=preview.claims_to_supersede,
        blockers=preview.blockers,
        notices=len(preview.notices),
        owners=owners,
        students=len(preview.notices) - owners,
    )


@dataclass(slots=True)
class _Totals:
    """What the batches of one drain call did, summed."""

    batches: int = 0
    epoch: int = 0
    done: bool = False
    remaining: int = 0
    records: int = 0
    publications_retired: int = 0
    restorable_finalised: int = 0
    generations_withdrawn: int = 0
    claims_superseded: int = 0
    runs_released: int = 0
    notices: int = 0

    def add(self, result: DrainResult) -> None:
        self.batches += 1
        self.epoch = result.epoch
        self.done = result.done
        self.remaining = result.remaining
        self.records += result.records
        self.publications_retired += result.publications_retired
        self.restorable_finalised += result.restorable_finalised
        self.generations_withdrawn += result.generations_withdrawn
        self.claims_superseded += result.claims_superseded
        self.runs_released += result.runs_released
        self.notices += result.notices


def _changed(result: DrainResult) -> bool:
    """Whether a batch did anything (a finished drain replayed does nothing)."""
    return any(
        (
            result.records,
            result.publications_retired,
            result.restorable_finalised,
            result.generations_withdrawn,
            result.claims_superseded,
            result.runs_released,
            result.notices,
        )
    )


def _batch_after(state: AuditState, result: DrainResult, call_id: uuid.UUID) -> AuditState:
    """A batch row's ``after``: the switch state after it, its own counts, its call."""
    return {
        **state,
        "done": result.done,
        "records": result.records,
        "remaining": result.remaining,
        "publicationsRetired": result.publications_retired,
        "restorableFinalised": result.restorable_finalised,
        "generationsWithdrawn": result.generations_withdrawn,
        "claimsSuperseded": result.claims_superseded,
        "runsReleased": result.runs_released,
        "notices": result.notices,
        "callId": str(call_id),
    }


def _drain_batch(
    sm: sessionmaker[Session],
    name: str,
    *,
    actor: uuid.UUID,
    body: DrainRequestDTO,
    call_id: uuid.UUID,
) -> DrainResult:
    """One batch and, if it changed anything, its audit row: one transaction, one commit."""
    with sm.begin() as session:
        _bound_lock_wait(session, statement_timeout=STATEMENT_TIMEOUT)
        before = admin_repo.state_of(_locked(session, name))
        result = run_drain_batch(session, name, actor_id=actor, epoch=body.epoch)
        after = admin_repo.state_of(_locked(session, name))
        if after != before or _changed(result):
            admin_repo.record(
                session,
                admin_id=actor,
                action="drain",
                switch=name,
                reason=body.reason,
                before=before,
                after=_batch_after(after, result, call_id),
            )
    return result


@router.post("/switches/{name}/drain", response_model=DrainResultDTO)
def drain(name: str, body: DrainRequestDTO, auth: AdminAuth, sm: Sessions) -> DrainResultDTO:
    """Drain ``name`` in committed batches until done or the time budget; totals of this call.

    A refusal (``stale_drain`` included) is answered, never retried here. Whatever stops the
    call, every committed batch already has its audit row.
    """
    _require_known(name)
    actor = uuid.UUID(auth.user_id)
    call_id = uuid.uuid4()
    deadline = time.monotonic() + DRAIN_TIME_BUDGET_S
    totals = _Totals(epoch=body.epoch)
    while True:
        try:
            result = _drain_batch(sm, name, actor=actor, body=body, call_id=call_id)
        except Exception as exc:
            if totals.batches:  # type and sqlstate only: SQL text and parameters can name users
                log.warning(
                    "missing_pages.drain_stopped",
                    switch=name,
                    batches=totals.batches,
                    records=totals.records,
                    error=type(exc).__name__,
                    sqlstate=_sqlstate(exc),
                )
            if isinstance(exc, MissingPagesError):
                raise _refusal(exc) from exc
            if isinstance(exc, OperationalError) and _is_busy(exc):
                raise _busy() from exc
            raise
        totals.add(result)
        if result.done or time.monotonic() >= deadline:
            break
    return DrainResultDTO(
        epoch=totals.epoch,
        done=totals.done,
        remaining=totals.remaining,
        records=totals.records,
        publicationsRetired=totals.publications_retired,
        restorableFinalised=totals.restorable_finalised,
        generationsWithdrawn=totals.generations_withdrawn,
        claimsSuperseded=totals.claims_superseded,
        runsReleased=totals.runs_released,
        notices=totals.notices,
    )
