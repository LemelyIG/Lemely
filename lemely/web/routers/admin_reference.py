"""The reference console: ``/api/admin/reference`` (plan Task 7, the HTTP table).

Every route needs a platform admin by token *and* by stored role. Writes, and
the draft review list, also need :func:`require_reference_writes` (staging
only): its **409** ``edit_in_staging`` comes after 401/403 and before any
read, body read, parse or storage call. That is why write routes declare no
body parameter: FastAPI parses a declared body before the dependencies run.
Their dependency reads the body itself, within a byte limit, after the gate.

Static paths are registered before ``/{dataset}/...``. An unknown dataset, and
``question_papers`` (no rows yet), are **404** ``dataset_unavailable``.

Rollback is shared by both sides (phase 3, R1): staging keeps phase 2's contract;
in production it needs a preview and an elevated token. A rollback preview holds
the exclusive reference lock for a whole simulated rollback, so each admin has
one in flight and then waits ``ROLLBACK_PREVIEW_COOLDOWN_SECONDS``: **429**
``too_many_requests{retryAfterSeconds}`` with ``Retry-After``. The limit is per
server instance; across instances the exclusive lock still lets one run at a time.
"""

from __future__ import annotations

import enum
import json
import math
import re
import threading
import types
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Annotated,
    Final,
    Literal,
    Union,
    cast,
    get_args,
    get_origin,
)

import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.models.reference_admin import ReferenceChangeset, ReferenceDraft
from lemely.db.models.users import User
from lemely.db.session import get_sessionmaker
from lemely.reference_admin import deadline, export, limits
from lemely.reference_admin.anomalies.acks import (
    Overlay,
    ack,
    ack_json,
    acked_counts,
    overlay,
    unack,
)
from lemely.reference_admin.anomalies.rules import (
    RULES,
    RuleId,
    Severity,
    evaluate,
    finding_json,
)
from lemely.reference_admin.canonical import key_id, state_sha256
from lemely.reference_admin.changesets import (
    DraftRef,
    change_rows,
    changeset_status,
    draft_ids_in_publish_order,
    get_changeset,
    preview_rollback,
    publish,
    rollback,
)
from lemely.reference_admin.coverage import compute_coverage, coverage_figures, today_utc
from lemely.reference_admin.datasets._table import TableDataset
from lemely.reference_admin.drafts import DraftView, discard_draft, save_draft, state_hash
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.gate import reference_writable, release_writable
from lemely.reference_admin.imports import commit_import, preview_import
from lemely.reference_admin.limits import (
    DRAFT_BODY_MAX_BYTES,
    FINDINGS_PER_RULE,
    IMPORT_MAX_BYTES,
    PAGE_SIZE_MAX,
    PUBLISH_BODY_MAX_BYTES,
)
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import (
    Change,
    DatasetId,
    Issue,
    Row,
    RowQuery,
    RowState,
)
from lemely.runtime.config import Settings  # noqa: TC001 -- FastAPI resolves it
from lemely.web.deps import (
    AuthContext,
    get_settings,
    require_elevated,
    require_reference_writes,
    require_stored_platform_admin,
)
from lemely.web.reference_route import ReferenceRoute, validation_issues
from lemely.web.schemas_admin_automations import AckBody
from lemely.web.schemas_admin_reference import (
    ImportCommitBody,
    ImportPreviewBody,
    ProductionRollbackBody,
    PublishBody,
    RollbackBody,
    RollbackPreviewBody,
    SaveDraftBody,
    change_row_dto,
    changeset_dto,
    coverage_dto,
    preview_dto,
    release_label,
    rollback_preview_dto,
    row_dto,
)

if TYPE_CHECKING:
    import os
    from collections.abc import Callable, Coroutine, Iterable, Iterator, Mapping

    from pydantic import JsonValue

    from lemely.db.models.reference_automation import ReferenceAnomalyAck
    from lemely.reference_admin.anomalies.rules import Finding
    from lemely.reference_admin.drafts import Op
    from lemely.reference_admin.types import JsonDict

    #: What a write route checks first: one of the ``require_*_writes`` dependencies.
    Gate = (
        Callable[[AuthContext, Settings], AuthContext]
        | Callable[[AuthContext, AuthContext], AuthContext]
    )

log = structlog.get_logger(__name__)

router = APIRouter(
    prefix="/api/admin/reference", tags=["admin-reference"], route_class=ReferenceRoute
)

#: Changesets are listed 50 to a page; the client sends only ``page``.
LIST_PAGE_SIZE: Final = 50
#: An ack is a finding's identity and a short reason.
ACK_BODY_MAX_BYTES: Final = 64 * 1024
#: Drafts are listed 500 to a page, so one import publishes in a few confirmations
#: (at most PUBLISH_MAX_DRAFTS go in one publish).
DRAFTS_PAGE_SIZE: Final = 500
#: A JSON body quotes the file it carries; the importer then holds the file to its own limit.
IMPORT_BODY_FACTOR: Final = 2
_PAGE_MAX: Final = 1_000_000
_SESSION: Final = re.compile(r"^([jmsw])(\d{2})$")
#: A session code's letter, as the coverage grid writes it (``coverage.LETTERS``): Cambridge's
#: ``m``/``s``/``w`` and Pearson's ``j`` January (migration 0081).
_MONTHS: Final = {"j": "january", "m": "feb_mar", "s": "may_june", "w": "oct_nov"}
_QUESTION_PAPERS: Final[JsonDict] = {
    "id": "question_papers",
    "label": "Question papers",
    "available": False,
    "count": None,
    "coveragePct": None,
    "gaps": None,
    "pendingDrafts": None,
}


def get_reference_sessionmaker(
    settings: Annotated[Settings, Depends(get_settings)],
) -> sessionmaker[Session]:
    return get_sessionmaker(settings)


Reader = Annotated[AuthContext, Depends(require_stored_platform_admin)]
Sessions = Annotated[sessionmaker[Session], Depends(get_reference_sessionmaker)]
Page = Annotated[int, Query(ge=1, le=_PAGE_MAX)]


@dataclass(frozen=True)
class Writer:
    """A staging write: who, the database, and the body (read after the gate)."""

    auth: AuthContext
    sm: sessionmaker[Session]
    body: bytes

    @property
    def admin_id(self) -> uuid.UUID:
        return uuid.UUID(self.auth.user_id)


async def _read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise AdminError("too_large", 413)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise AdminError("too_large", 413)
    return bytes(body)


def _writer(
    limit: Callable[[], int] | None,
    gate: Gate = require_reference_writes,
) -> Callable[[Request, AuthContext, sessionmaker[Session]], Coroutine[object, object, Writer]]:
    """The dependency of a write route: ``gate`` first, then the body.

    ``limit`` is read per request (tests lower it); ``None`` reads no body. ``gate`` is staging's
    by default; release routes pass production's (and commit's, which adds elevation).
    """

    # ``gate`` is local: a string annotation could not name it, so the default carries it.
    async def writer(
        request: Request,
        auth: AuthContext = Depends(gate),  # noqa: B008
        sessions: sessionmaker[Session] = Depends(get_reference_sessionmaker),  # noqa: B008
    ) -> Writer:
        body = b"" if limit is None else await _read_body(request, limit())
        return Writer(auth, sessions, body)

    return writer


class _DuplicateKeyError(Exception):
    """A JSON object names one key twice; JSON parsers keep the last silently."""


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise _DuplicateKeyError
    return found


def _parse[B: BaseModel](model: type[B], raw: bytes) -> B:
    try:
        json.loads(raw, object_pairs_hook=_unique_pairs)
    except _DuplicateKeyError:
        raise _refuse("body", "A JSON object names the same key twice.") from None
    except ValueError:
        pass  # not JSON: the model's own parse names the problem
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        raise invalid(
            validation_issues(exc.errors(include_url=False, include_input=False))
        ) from None


def _json(content: object, status: int = 200) -> JSONResponse:
    return JSONResponse(content, status_code=status)


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _dataset(name: str) -> TableDataset:
    if name not in REGISTRY:
        raise AdminError("dataset_unavailable", 404)
    return _table(REGISTRY[name])


def _table(ds: object) -> TableDataset:
    assert isinstance(ds, TableDataset)  # noqa: S101 -- every registry dataset is one
    return ds


def _scalar(annotation: object) -> bool:
    origin = get_origin(annotation)
    if origin is Annotated:
        return _scalar(get_args(annotation)[0])
    if origin in (Union, types.UnionType):
        return all(arg is type(None) or _scalar(arg) for arg in get_args(annotation))
    if origin is Literal:
        return True
    return isinstance(annotation, type) and issubclass(annotation, (str, int, float, enum.Enum))


def sortable(ds: TableDataset) -> frozenset[str]:
    """Fields a row list may sort on: every scalar field of the dataset's row kinds."""
    return frozenset(
        info.alias or name
        for kind in ds.kinds
        for name, info in kind.model.model_fields.items()
        if _scalar(info.annotation)
    )


def _list_row(ds: TableDataset, row: JsonDict) -> JsonDict:
    kind = ds.kind_of(row)
    return row if kind is None else kind.list_row(row)


def _refuse(field: str, message: str) -> AdminError:
    return invalid([Issue(None, field, message)])


# ── reads, in every environment ──────────────────────────────────────────────


def _live_release(session: Session) -> JsonDict | None:
    """The newest release no rollback undid (R14), or ``None``."""
    releases = session.execute(
        sa.select(
            ReferenceChangeset.id,
            ReferenceChangeset.release_no,
            ReferenceChangeset.created_at,
            ReferenceChangeset.created_by,
        )
        .where(ReferenceChangeset.kind == "release")
        .order_by(ReferenceChangeset.position.desc())
    ).all()
    statuses = changeset_status(session, [r.id for r in releases])
    for r in releases:
        if statuses[r.id].status == "live":
            return {
                "no": r.release_no,
                "label": release_label(r.release_no),
                "at": r.created_at.isoformat(),
                "by": _text(r.created_by),
            }
    return None


@router.get("/summary")
def summary(
    auth: Reader, sessions: Sessions, settings: Annotated[Settings, Depends(get_settings)]
) -> JSONResponse:
    del auth
    k_service = _environ().get("K_SERVICE")
    with sessions() as s:
        version = s.execute(sa.text("SELECT version FROM reference_version WHERE id = 1")).scalar()
        revision: str | None = None
        if s.execute(sa.text("SELECT to_regclass('alembic_version') IS NOT NULL")).scalar():
            revision = s.execute(
                sa.text(
                    "SELECT string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version"
                )
            ).scalar()
        pending = {
            str(dataset): int(count)
            for dataset, count in s.execute(
                sa.text(
                    "SELECT dataset, count(*) FROM reference_drafts WHERE status = 'pending' "
                    "GROUP BY dataset"
                )
            )
        }
        live_release = _live_release(s)
        open_anomalies = _open_by_severity(s, settings)
        today = today_utc()
        datasets: list[JsonDict] = []
        for dataset_id, entry in REGISTRY.items():
            ds = _table(entry)
            count = sum(
                s.execute(
                    sa.select(sa.func.count()).select_from(k.select().subquery())
                ).scalar_one()
                for k in ds.kinds
            )
            pct, gaps = (
                (None, None)
                if dataset_id == "catalogue"
                else coverage_figures(compute_coverage(s, dataset_id, today=today))
            )
            datasets.append(
                {
                    "id": dataset_id,
                    "label": ds.label,
                    "available": True,
                    "count": count,
                    "coveragePct": pct,
                    "gaps": gaps,
                    "pendingDrafts": pending.get(dataset_id, 0),
                }
            )
    datasets.append(dict(_QUESTION_PAPERS))
    return _json(
        {
            "environment": settings.environment,
            "writable": reference_writable(settings, k_service),
            "schemaRevision": revision,
            "referenceVersion": int(version or 0),
            "datasets": datasets,
            "schemaVersions": {name: entry.schema_version for name, entry in REGISTRY.items()},
            "liveRelease": live_release,
            "openAnomalies": open_anomalies,
        }
    )


def _environ() -> os._Environ[str]:
    import os

    return os.environ


# ── anomalies: read on both sides, marked expected in staging ─────────────────

_SEVERITY_RANK: Final[dict[str, int]] = {"high": 0, "medium": 1, "low": 2}
ANOMALY_PAGE_SIZE: Final = 50


def _anomalies(session: Session, settings: Settings) -> Overlay:
    """The findings the console shows here, acks applied.

    Where reference rows cannot be edited (production), only the rules that run there are
    evaluated and acks are not read: nothing there can be marked expected (A18, A19).
    """
    if reference_writable(settings, _environ().get("K_SERVICE")):
        return overlay(session, evaluate(session, environment="staging"))
    plain = evaluate(session, environment="production")
    return Overlay(
        plain.findings,
        (),
        plain.counts,
        dict.fromkeys(plain.counts, 0),
        plain.truncated,
        plain.checked_at,
    )


def admin_names(session: Session, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    """Each admin's display name, else email, in one query; a deleted user is left out."""
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = session.execute(
        sa.select(User.id, User.display_name, User.email).where(User.id.in_(wanted))
    ).tuples()
    return {uid: (name or "").strip() or email for uid, name, email in rows}


def ack_dto(entry: ReferenceAnomalyAck, names: Mapping[uuid.UUID, str]) -> JsonDict:
    """:func:`ack_json` with ``ackedByName`` (null when the admin no longer exists)."""
    by = entry.acked_by
    return {**ack_json(entry), "ackedByName": None if by is None else names.get(by)}


def _open_by_severity(session: Session, settings: Settings) -> JsonDict:
    """Findings not marked expected, by severity, counted without listing any (the summary).

    Production reads no acks; staging reuses the ack matches of the cached evaluation.
    """
    if reference_writable(settings, _environ().get("K_SERVICE")):
        evaluation = evaluate(session, environment="staging")
        marked = acked_counts(session, evaluation)
    else:
        evaluation = evaluate(session, environment="production")
        marked = {}
    found = {"high": 0, "medium": 0, "low": 0}
    for rule_id, total in evaluation.counts.items():
        found[RULES[rule_id].severity] += total - marked.get(rule_id, 0)
    return dict(found)


def _listed(
    view: Overlay, *, include_acked: bool
) -> tuple[list[tuple[Finding, ReferenceAnomalyAck | None]], bool]:
    """Open findings, then marked ones, at most ``FINDINGS_PER_RULE`` per rule in all.

    ``truncated`` says a rule had more to list than the cut.
    """
    rows: list[tuple[Finding, ReferenceAnomalyAck | None]] = [(f, None) for f in view.findings]
    if not include_acked:
        return rows, view.truncated
    shown = Counter(f.rule for f in view.findings)
    cut = view.truncated
    for finding, entry in view.acked:
        if shown[finding.rule] >= FINDINGS_PER_RULE:
            cut = True
            continue
        shown[finding.rule] += 1
        rows.append((finding, entry))
    return rows, cut


@router.get("/anomalies")
def anomalies(
    auth: Reader,
    sessions: Sessions,
    settings: Annotated[Settings, Depends(get_settings)],
    rule: RuleId | None = None,
    severity: Severity | None = None,
    dataset: DatasetId | None = None,
    include_acked: Annotated[bool, Query(alias="includeAcked")] = False,
    page: Page = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=PAGE_SIZE_MAX)] = ANOMALY_PAGE_SIZE,
) -> JSONResponse:
    """Current findings, worst first. ``counts`` cover every finding, before filters and cuts."""
    del auth
    with sessions() as s:
        view = _anomalies(s, settings)
        names = admin_names(s, (entry.acked_by for _, entry in view.acked))
    rows, truncated = _listed(view, include_acked=include_acked)
    rows = [
        (f, a)
        for f, a in rows
        if (rule is None or f.rule == rule)
        and (severity is None or f.severity == severity)
        and (dataset is None or f.dataset == dataset)
    ]
    rows.sort(key=lambda pair: _SEVERITY_RANK[pair[0].severity])  # stable within a severity
    start = (page - 1) * page_size
    by_rule: JsonDict = {
        rule_id: {
            "total": total,
            "open": total - view.acked_counts.get(rule_id, 0),
            "acked": view.acked_counts.get(rule_id, 0),
        }
        for rule_id, total in view.counts.items()
    }
    total_all = sum(view.counts.values())
    acked_all = sum(view.acked_counts.values())
    return _json(
        {
            "findings": [
                {**finding_json(f), "ack": None if a is None else ack_dto(a, names)}
                for f, a in rows[start : start + page_size]
            ],
            "counts": {
                "total": total_all,
                "open": total_all - acked_all,
                "acked": acked_all,
                "byRule": by_rule,
            },
            "checkedAt": view.checked_at.isoformat(),
            "truncated": truncated,
            "page": page,
            "pageSize": page_size,
            "total": len(rows),
        }
    )


@router.post("/anomalies/ack", status_code=201)
def ack_finding(
    writer: Annotated[Writer, Depends(_writer(lambda: ACK_BODY_MAX_BYTES))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> JSONResponse:
    """Mark a current finding expected. 409 ``finding_changed{current}`` when it is not current."""
    body = _parse(AckBody, writer.body)
    with writer.sm.begin() as s:
        entry = ack(
            s,
            settings=settings,
            k_service=_environ().get("K_SERVICE"),
            admin_id=writer.admin_id,
            rule=body.rule,
            dataset=body.dataset,
            key=body.key,
            finding_sha256=body.findingSha256,
            reason=body.reason,
        )
        answer = ack_dto(entry, admin_names(s, [entry.acked_by]))
    return _json(answer, 201)


@router.delete("/anomalies/ack/{ack_id}")
def unack_finding(
    writer: Annotated[Writer, Depends(_writer(None))],
    settings: Annotated[Settings, Depends(get_settings)],
    ack_id: uuid.UUID,
) -> Response:
    with writer.sm.begin() as s:
        unack(
            s,
            settings=settings,
            k_service=_environ().get("K_SERVICE"),
            admin_id=writer.admin_id,
            ack_id=ack_id,
        )
    return Response(status_code=204)


# ── staging only: the review list, and every write ───────────────────────────


@router.get("/drafts")
def list_drafts(writer: Annotated[Writer, Depends(_writer(None))], page: Page = 1) -> JSONResponse:
    draft = ReferenceDraft
    with writer.sm() as s:
        s.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        # Ordering needs keys and topic parents. Fetch full payloads only for the displayed page.
        pending = s.execute(
            sa.select(
                draft.id, draft.dataset, draft.natural_key, draft.op, draft.payload["parentCode"]
            )
            .where(draft.status == "pending")
            .order_by(draft.id)
        )
        ordered = draft_ids_in_publish_order(
            s,
            [
                (
                    draft_id,
                    Change(
                        cast("DatasetId", dataset),
                        cast("JsonDict", key),
                        cast("Op", op),
                        {"parentCode": cast("JsonValue", parent)},
                    ),
                )
                for draft_id, dataset, key, op, parent in pending
            ],
        )
        total = len(ordered)
        start = (page - 1) * DRAFTS_PAGE_SIZE
        page_ids = ordered[start : start + DRAFTS_PAGE_SIZE]
        records = {r.id: r for r in s.scalars(sa.select(draft).where(draft.id.in_(page_ids)))}
        views = [DraftView.from_record(records[draft_id]) for draft_id in page_ids]
        by_dataset: defaultdict[DatasetId, list[DraftView]] = defaultdict(list)
        for view in views:
            by_dataset[view.dataset].append(view)
        live: dict[tuple[str, str], RowState] = {}
        for dataset_id, group in by_dataset.items():
            states = _table(REGISTRY[dataset_id]).state(s, [v.key for v in group], lock=False)
            live.update({(dataset_id, kid): state for kid, state in states.items()})
    rows: list[JsonDict] = []
    for view in views:
        ds = _table(REGISTRY[view.dataset])
        state = live.get((view.dataset, view.key_id))
        entry = view.as_dict()
        entry["payload"] = None if view.payload is None else _list_row(ds, view.payload)
        entry["live"] = (
            None if state is None else {"row": _list_row(ds, state.row), "owner": state.owner}
        )
        entry["stale"] = state_hash(state) != view.base_sha256
        rows.append(entry)
    return _json({"rows": rows, "total": total, "page": page})


@router.delete("/drafts/{draft_id}")
def discard(
    writer: Annotated[Writer, Depends(_writer(None))],
    draft_id: uuid.UUID,
    revision: Annotated[int, Query()],
) -> Response:
    with writer.sm.begin() as s:
        discard_draft(s, draft_id=draft_id, revision=revision, admin_id=writer.admin_id)
    return Response(status_code=204)


@router.post("/publish", status_code=201)
def publish_drafts(
    writer: Annotated[Writer, Depends(_writer(lambda: PUBLISH_BODY_MAX_BYTES))],
) -> JSONResponse:
    body = _parse(PublishBody, writer.body)
    view = publish(
        writer.sm,
        request_id=body.requestId,
        drafts=[DraftRef(d.id, d.revision) for d in body.drafts],
        reason=body.reason,
        admin_id=writer.admin_id,
    )
    return _json(changeset_dto(view), 201)


# ── changesets ───────────────────────────────────────────────────────────────


@router.get("/changesets")
def list_changesets(auth: Reader, sessions: Sessions, page: Page = 1) -> JSONResponse:
    del auth
    with sessions() as s:
        total = s.execute(sa.select(sa.func.count()).select_from(ReferenceChangeset)).scalar_one()
        ids = s.scalars(
            sa.select(ReferenceChangeset.id)
            .order_by(ReferenceChangeset.position.desc())
            .offset((page - 1) * LIST_PAGE_SIZE)
            .limit(LIST_PAGE_SIZE)
        ).all()
        statuses = changeset_status(s, ids)
        rows = [
            changeset_dto(view, statuses.get(i))
            for i in ids
            if (view := get_changeset(s, i)) is not None
        ]
    return _json({"rows": rows, "total": total, "page": page})


@router.get("/changesets/{changeset_id}")
def changeset_detail(
    auth: Reader, sessions: Sessions, changeset_id: uuid.UUID, page: Page = 1
) -> JSONResponse:
    del auth
    with sessions() as s:
        view = get_changeset(s, changeset_id)
        if view is None:
            raise AdminError("not_found", 404)
        changes = change_rows(s, changeset_id)
        status = changeset_status(s, [changeset_id]).get(changeset_id)
    start = (page - 1) * LIST_PAGE_SIZE
    detail = changeset_dto(view, status)
    detail.update(
        rows=[change_row_dto(r) for r in changes[start : start + LIST_PAGE_SIZE]],
        total=len(changes),
        page=page,
    )
    return _json(detail)


# Rollback is the one write both environments serve: staging's (phase 2) and production's
# (R13, R16: previewed, elevated). Each answers with its own row of the HTTP tables; where
# neither side writes, 409 names the environment in use.


@dataclass(frozen=True)
class RollbackWriter(Writer):
    production: bool


def _production_side(settings: Settings) -> bool:
    k_service = _environ().get("K_SERVICE")
    if reference_writable(settings, k_service):
        return False
    if release_writable(settings, k_service):
        return True
    production = settings.environment == "production"
    raise AdminError("release_in_production" if production else "edit_in_staging", 409)


def _rollback_writer(
    *, elevate: bool
) -> Callable[
    [Request, AuthContext, Settings, sessionmaker[Session], str | None],
    Coroutine[object, object, RollbackWriter],
]:
    async def writer(
        request: Request,
        auth: Reader,
        settings: Annotated[Settings, Depends(get_settings)],
        sessions: Sessions,
        elevated: Annotated[str | None, Header(alias="X-Lemely-Elevated")] = None,
    ) -> RollbackWriter:
        production = _production_side(settings)
        if production and elevate:
            require_elevated(auth, settings, elevated)
        body = await _read_body(request, PUBLISH_BODY_MAX_BYTES)
        return RollbackWriter(auth, sessions, body, production)

    return writer


class _PreviewLimit:
    """One rollback preview in flight per admin, then a cooldown (this instance)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: set[uuid.UUID] = set()
        self._ended: dict[uuid.UUID, float] = {}

    @contextmanager
    def hold(self, admin_id: uuid.UUID) -> Iterator[None]:
        cooldown = limits.ROLLBACK_PREVIEW_COOLDOWN_SECONDS
        with self._lock:
            now = deadline.now()
            self._ended = {a: t for a, t in self._ended.items() if now - t < cooldown}
            if admin_id in self._running:
                _too_many(cooldown)
            if admin_id in self._ended:
                _too_many(cooldown - (now - self._ended[admin_id]))
            self._running.add(admin_id)
        try:
            yield
        finally:  # whatever the preview answered, the cooldown starts now
            with self._lock:
                self._running.discard(admin_id)
                self._ended[admin_id] = deadline.now()


def _too_many(seconds: float) -> None:
    wait = max(1, math.ceil(seconds))
    raise HTTPException(
        429,
        detail={"code": "too_many_requests", "retryAfterSeconds": wait},
        headers={"Retry-After": str(wait)},
    )


_PREVIEWS: Final = _PreviewLimit()


@router.post("/changesets/{changeset_id}/rollback/preview")
def rollback_preview(
    writer: Annotated[RollbackWriter, Depends(_rollback_writer(elevate=False))],
    changeset_id: uuid.UUID,
) -> JSONResponse:
    _parse(RollbackPreviewBody, writer.body)
    with _PREVIEWS.hold(writer.admin_id):
        preview = preview_rollback(writer.sm, changeset_id=changeset_id)
    return _json(rollback_preview_dto(preview))


@router.post("/changesets/{changeset_id}/rollback", status_code=201)
def rollback_changeset(
    writer: Annotated[RollbackWriter, Depends(_rollback_writer(elevate=True))],
    changeset_id: uuid.UUID,
) -> JSONResponse:
    if not writer.production:
        body = _parse(RollbackBody, writer.body)
        view = rollback(
            writer.sm,
            changeset_id=changeset_id,
            request_id=body.requestId,
            reason=body.reason,
            admin_id=writer.admin_id,
        )
        return _json(changeset_dto(view), 201)
    chosen = _parse(ProductionRollbackBody, writer.body)
    view = rollback(
        writer.sm,
        changeset_id=changeset_id,
        request_id=chosen.requestId,
        reason=chosen.reason,
        admin_id=writer.admin_id,
        preview_sha256=chosen.previewSha256,
        keep_blocked=chosen.keepBlocked,
    )
    return _json(changeset_dto(view), 201)


# ── one dataset (registered last so no static path is shadowed) ──────────────


def _row_query(
    ds: TableDataset,
    *,
    subject: str | None,
    session_code: str | None,
    status: Literal["live", "draft", "locked"] | None,
    source: Literal["admin", "import"] | None,
    q: str | None,
    sort: str | None,
    descending: bool,
    page: int,
    page_size: int,
) -> RowQuery:
    month: str | None = None
    year: int | None = None
    if session_code is not None:
        match = _SESSION.fullmatch(session_code)
        if match is None:
            raise _refuse("session", "Use a session code such as s24.")
        month, year = _MONTHS[match[1]], 2000 + int(match[2])
    if sort is not None and sort not in sortable(ds):
        raise _refuse("sort", "This dataset cannot sort on that field.")
    return RowQuery(
        subject_code=subject,
        session_month=month,
        session_year=year,
        status=status,
        source=source,
        q=q,
        sort=sort,
        descending=descending,
        page=page,
        page_size=page_size,
    )


@router.get("/{dataset}/rows")
def list_rows(
    dataset: str,
    auth: Reader,
    sessions: Sessions,
    subject: Annotated[str | None, Query(max_length=16, pattern=r"^[A-Za-z0-9]+$")] = None,
    session_code: Annotated[str | None, Query(alias="session", max_length=24)] = None,
    status: Literal["live", "draft", "locked"] | None = None,
    source: Literal["admin", "import"] | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    sort: Annotated[str | None, Query(max_length=64)] = None,
    direction: Annotated[Literal["asc", "desc"], Query(alias="dir")] = "asc",
    page: Page = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=PAGE_SIZE_MAX)] = LIST_PAGE_SIZE,
) -> JSONResponse:
    del auth
    ds = _dataset(dataset)
    query = _row_query(
        ds,
        subject=subject,
        session_code=session_code,
        status=status,
        source=source,
        q=q,
        sort=sort,
        descending=direction == "desc",
        page=page,
        page_size=page_size,
    )
    with sessions() as s:
        found = ds.list(s, query)
        bases = _draft_bases(s, ds.id, [r.key_id for r in found.rows if r.draft is not None])
    rows = [
        row_dto(r, draft=None if r.draft is None else _drafted(r.draft, bases[r.key_id], r))
        for r in found.rows
    ]
    return _json({"rows": rows, "total": found.total, "page": found.page})


def _draft_bases(s: Session, dataset: DatasetId, kids: list[str]) -> dict[str, str | None]:
    """The base hash of each listed row's pending draft (the dataset list omits it)."""
    if not kids:
        return {}
    found = s.execute(
        sa.select(ReferenceDraft.key_id, ReferenceDraft.base_sha256).where(
            ReferenceDraft.dataset == dataset,
            ReferenceDraft.key_id.in_(kids),
            ReferenceDraft.status == "pending",
        )
    )
    return {kid: base for kid, base in found}


def _drafted(draft: JsonDict, base: str | None, row: Row) -> JsonDict:
    """A row's draft with its base, and whether the live row has moved since."""
    return {**draft, "baseSha256": base, "stale": base != row.row_sha256}


def _pending_draft(s: Session, dataset: DatasetId, kid: str) -> JsonDict | None:
    found = s.execute(
        sa.select(
            ReferenceDraft.id,
            ReferenceDraft.op,
            ReferenceDraft.revision,
            ReferenceDraft.payload,
            ReferenceDraft.base_sha256,
        ).where(
            ReferenceDraft.dataset == dataset,
            ReferenceDraft.key_id == kid,
            ReferenceDraft.status == "pending",
        )
    ).first()
    if found is None:
        return None
    return {
        "id": str(found.id),
        "op": found.op,
        "revision": found.revision,
        "payload": cast("JsonValue", found.payload),
        "baseSha256": found.base_sha256,
    }


@router.get("/{dataset}/row")
def get_row(
    dataset: str, auth: Reader, sessions: Sessions, key: Annotated[str, Query(max_length=4096)]
) -> JSONResponse:
    """One row in full: the only read that carries a mark scheme's payload."""
    del auth
    ds = _dataset(dataset)
    try:
        parsed: object = json.loads(key)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        raise _refuse("key", "The key must be a JSON object.")
    natural = cast("JsonDict", parsed)
    kind = ds.kind_of(natural)
    if kind is None:
        raise _refuse("key", "This dataset has no such row kind.")
    if findings := kind.key_findings(natural):
        raise invalid([Issue(None, f.field, f.message, f.level) for f in findings])
    with sessions() as s:
        live = kind.fetch(s, natural, lock=False)
        if live is None:  # a row staged but not published yet: its draft is all there is
            normal = kind.key_of(natural)
            staged = _pending_draft(s, ds.id, key_id(normal))
            if staged is None:
                raise AdminError("not_found", 404)
            row = Row(key_id(normal), normal, None, None, None, None, staged, None)
            return _json(row_dto(row, draft=_drafted(staged, None, row)))
        normal = kind.key_of(live.state.row)

        kid = key_id(normal)
        row = Row(
            key_id=kid,
            key=normal,
            row=live.state.row,
            row_sha256=state_sha256(live.state),
            owner=live.state.owner,
            locked_reason=ds.protected(live.state),
            draft=_pending_draft(s, ds.id, kid),
            updated_at=live.updated_at,
        )
    pending = row.draft
    base = None if pending is None else cast("str | None", pending["baseSha256"])
    return _json(row_dto(row, draft=None if pending is None else _drafted(pending, base, row)))


@router.get("/{dataset}/coverage")
def coverage(dataset: str, auth: Reader, sessions: Sessions) -> JSONResponse:
    del auth
    ds = _dataset(dataset)
    with sessions() as s:
        found = compute_coverage(s, ds.id, today=today_utc())
    return _json(coverage_dto(found))


class ExportInterruptedError(Exception):
    """The export failed after its first bytes; the connection is dropped, never truncated."""


def _streamed(session: Session, first: bytes, chunks: Iterator[bytes]) -> Iterator[bytes]:
    try:
        yield first
        yield from chunks
    except Exception as exc:
        state = getattr(getattr(exc, "orig", None), "sqlstate", None)
        log.error("reference_export_failed", error=type(exc).__name__, sqlstate=state)
        raise ExportInterruptedError from None
    finally:
        session.close()


@router.get("/{dataset}/export")
def export_rows(
    dataset: str,
    auth: Reader,
    sessions: Sessions,
    fmt: Annotated[Literal["csv", "json"], Query(alias="format")],
) -> StreamingResponse:
    """Every live row, one consistent snapshot, streamed from a server-side cursor."""
    del auth
    ds = _dataset(dataset)
    if fmt == "csv" and ds.id == "mark_schemes":
        raise _refuse("format", "Mark schemes export as JSON only, as they import.")
    session = sessions()
    try:
        session.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        chunks = export.stream(session, ds, fmt)
        first = next(chunks)
    except BaseException:
        session.close()
        raise
    media = "text/csv; charset=utf-8" if fmt == "csv" else "application/json"
    return StreamingResponse(
        _streamed(session, first, chunks),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="lemely-{ds.id}.{fmt}"'},
    )


@router.post("/{dataset}/drafts", status_code=201)
def save(
    dataset: str, writer: Annotated[Writer, Depends(_writer(lambda: DRAFT_BODY_MAX_BYTES))]
) -> JSONResponse:
    ds = _dataset(dataset)
    body = _parse(SaveDraftBody, writer.body)
    with writer.sm.begin() as s:
        view = save_draft(
            s,
            dataset=ds.id,
            op=body.op,
            key=body.key,
            payload=body.payload,
            base_sha256=body.baseSha256,
            draft_revision=body.draftRevision,
            origin=body.origin,
            admin_id=writer.admin_id,
        )
    return _json(view.as_dict(), 201)


@router.post("/{dataset}/import")
def import_rows(
    dataset: str,
    writer: Annotated[Writer, Depends(_writer(lambda: IMPORT_BODY_FACTOR * IMPORT_MAX_BYTES))],
    dry_run: Annotated[bool, Query(alias="dryRun")] = False,
) -> JSONResponse:
    """``dryRun=true``: the preview (200). Otherwise the drafts of a preview (201)."""
    ds = _dataset(dataset)
    if dry_run:
        file = _parse(ImportPreviewBody, writer.body)
        with writer.sm() as s:
            preview = preview_import(s, dataset=ds.id, format=file.format, content=file.content)
        return _json(preview_dto(preview))
    body = _parse(ImportCommitBody, writer.body)
    with writer.sm.begin() as s:
        result = commit_import(
            s,
            dataset=ds.id,
            format=body.format,
            content=body.content,
            preview_sha256=body.previewSha256,
            admin_id=writer.admin_id,
        )
    return _json({"created": result.created, "importId": _text(result.import_id)}, 201)
