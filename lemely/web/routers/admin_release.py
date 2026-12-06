"""Releases: ``/api/admin/reference/release`` (phase 3 Task 9, the plan's HTTP tables).

Staging (S) serves the bundle: :func:`require_reference_writes`, 409 ``edit_in_staging``
elsewhere. Production (P) serves the transfer: :func:`require_release_writes`, 409
``release_in_production`` elsewhere; commit also needs a fresh sign-in
(:func:`require_release_commit`, 403 ``elevation_required`` after the 409). Every refusal comes
before any read, body read, parse or storage call: routes declare no body parameter, and their
dependency reads the body within a byte limit after the gate, as in the reference console.

Copy links are credentials: only the links route answers one, and nothing here logs one.
"""

from __future__ import annotations

import re
import uuid  # noqa: TC003 -- FastAPI resolves it
from typing import TYPE_CHECKING, Annotated, Final, cast

from fastapi import APIRouter, Depends, Header, Path, Query, Response
from fastapi.responses import JSONResponse  # noqa: TC002 -- FastAPI resolves it

from lemely.io.storage import CorpusStore
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.limits import (
    CHUNK_MAX_BYTES,
    COPY_LINK_SECONDS,
    PAGE_SIZE_MAX,
    RELEASE_BODY_MAX_BYTES,
)
from lemely.reference_admin.release_bundle import bundle_link, create_bundle, read_chunk
from lemely.reference_admin.release_commit import Promoting, commit_release
from lemely.reference_admin.release_diff import Accept, Category
from lemely.reference_admin.release_files import plan_files, stage_file
from lemely.reference_admin.release_preview import (
    SAMPLES_PER_CATEGORY,
    preview_release,
    release_rows,
)
from lemely.reference_admin.release_transfer import (
    abandon,
    open_transfer,
    store_chunk,
)
from lemely.runtime.config import Settings
from lemely.web.deps import (
    get_corpus_store,
    get_settings,
    require_release_commit,
    require_release_writes,
)
from lemely.web.reference_route import ReferenceRoute
from lemely.web.routers.admin_reference import Writer, _json, _parse, _writer
from lemely.web.schemas_admin_reference import changeset_dto
from lemely.web.schemas_admin_release import (
    AcceptBody,
    BundleBody,
    CommitBody,
    FileBody,
    LinkBody,
    PreviewBody,
    TransferBody,
    diff_row_dto,
    release_preview_dto,
    transfer_dto,
)

if TYPE_CHECKING:
    from lemely.reference_admin.types import DatasetId

PREFIX: Final = "/api/admin/reference/release"
#: The chunk upload, capped at the edge as well as by its route.
CHUNK_PATH: Final = re.compile(re.escape(PREFIX) + r"/transfers/[^/]+/chunks/[^/]+/[^/]+")

router = APIRouter(prefix=PREFIX, tags=["admin-release"], route_class=ReferenceRoute)

StagingRead = Annotated[Writer, Depends(_writer(None))]
StagingWrite = Annotated[Writer, Depends(_writer(lambda: RELEASE_BODY_MAX_BYTES))]
ProductionRead = Annotated[Writer, Depends(_writer(None, require_release_writes))]
ProductionWrite = Annotated[
    Writer, Depends(_writer(lambda: RELEASE_BODY_MAX_BYTES, require_release_writes))
]
ChunkWrite = Annotated[Writer, Depends(_writer(lambda: CHUNK_MAX_BYTES, require_release_writes))]
CommitWrite = Annotated[
    Writer, Depends(_writer(lambda: RELEASE_BODY_MAX_BYTES, require_release_commit))
]
# Declared after the writer in every route, so nothing resolves them before the gate.
Config = Annotated[Settings, Depends(get_settings)]
Store = Annotated[CorpusStore, Depends(get_corpus_store)]
Seq = Annotated[int, Path(ge=0)]


def _accept(body: AcceptBody) -> Accept:
    return Accept(drift_sha256=body.driftSha256, removals_sha256=body.removalsSha256)


# ── staging: the bundle ──────────────────────────────────────────────────────


@router.post("/bundles", status_code=201)
def create(writer: StagingWrite, settings: Config) -> JSONResponse:
    body = _parse(BundleBody, writer.body)
    bundle = create_bundle(
        writer.sm, datasets=body.datasets, admin_id=writer.admin_id, settings=settings
    )
    return _json(
        {
            "manifest": bundle.manifest,
            "manifestSha256": bundle.manifest_sha256,
            "expiresAt": bundle.expires_at.isoformat(),
        },
        201,
    )


@router.get("/bundles/{bundle_id}/chunks/{dataset}/{seq}")
def bundle_chunk(
    writer: StagingRead, settings: Config, bundle_id: uuid.UUID, dataset: str, seq: Seq
) -> Response:
    with writer.sm() as s:
        body = read_chunk(
            s,
            bundle_id=bundle_id,
            dataset=cast("DatasetId", dataset),
            seq=seq,
            admin_id=writer.admin_id,
            settings=settings,
        )
    return Response(body, media_type="application/octet-stream")


@router.post("/bundles/{bundle_id}/links")
def link(
    writer: StagingWrite, settings: Config, store: Store, bundle_id: uuid.UUID
) -> JSONResponse:
    body = _parse(LinkBody, writer.body)
    url = bundle_link(
        writer.sm,
        store,
        bundle_id=bundle_id,
        sha256=body.sha256,
        admin_id=writer.admin_id,
        settings=settings,
    )
    return _json({"url": url, "expiresInSeconds": COPY_LINK_SECONDS})


# ── production: the transfer ─────────────────────────────────────────────────


@router.post("/transfers", status_code=201)
def create_transfer(writer: ProductionWrite, settings: Config) -> JSONResponse:
    body = _parse(TransferBody, writer.body)
    view = open_transfer(
        writer.sm,
        manifest=body.manifest,
        manifest_sha256=body.manifestSha256,
        admin_id=writer.admin_id,
        settings=settings,
    )
    return _json(transfer_dto(view), 201)


@router.get("/transfers/{transfer_id}")
def transfer(
    writer: ProductionRead, settings: Config, store: Store, transfer_id: uuid.UUID
) -> JSONResponse:
    """The transfer; once its last chunk is in, it also lists the files to copy."""
    view = plan_files(
        writer.sm, store, transfer_id=transfer_id, admin_id=writer.admin_id, settings=settings
    )
    return _json(transfer_dto(view))


@router.put("/transfers/{transfer_id}/chunks/{dataset}/{seq}", status_code=204)
def put_chunk(
    writer: ChunkWrite,
    settings: Config,
    transfer_id: uuid.UUID,
    dataset: str,
    seq: Seq,
    sha256: Annotated[str, Header(alias="X-Chunk-Sha256")],
) -> Response:
    store_chunk(
        writer.sm,
        transfer_id=transfer_id,
        dataset=cast("DatasetId", dataset),
        seq=seq,
        sha256=sha256,
        body=writer.body,
        admin_id=writer.admin_id,
        settings=settings,
    )
    return Response(status_code=204)


@router.delete("/transfers/{transfer_id}", status_code=204)
def delete_transfer(writer: ProductionRead, settings: Config, transfer_id: uuid.UUID) -> Response:
    abandon(writer.sm, transfer_id=transfer_id, admin_id=writer.admin_id, settings=settings)
    return Response(status_code=204)


@router.post("/transfers/{transfer_id}/files")
def stage(
    writer: ProductionWrite, settings: Config, store: Store, transfer_id: uuid.UUID
) -> JSONResponse:
    body = _parse(FileBody, writer.body)
    status = stage_file(
        writer.sm,
        store,
        transfer_id=transfer_id,
        sha256=body.sha256,
        url=body.url,
        admin_id=writer.admin_id,
        settings=settings,
    )
    return _json({"status": status})


@router.post("/transfers/{transfer_id}/preview")
def preview(
    writer: ProductionWrite, settings: Config, store: Store, transfer_id: uuid.UUID
) -> JSONResponse:
    body = _parse(PreviewBody, writer.body)
    found = preview_release(
        writer.sm,
        store,
        transfer_id=transfer_id,
        accept=_accept(body.accept),
        admin_id=writer.admin_id,
        settings=settings,
    )
    return _json(release_preview_dto(found, samples=SAMPLES_PER_CATEGORY))


@router.get("/transfers/{transfer_id}/rows")
def rows(
    writer: ProductionRead,
    settings: Config,
    store: Store,
    transfer_id: uuid.UUID,
    dataset: str | None = None,
    category: Category | None = None,
    listSha256: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    pageSize: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = 50,  # the contract's name
) -> JSONResponse:
    diff = release_rows(
        writer.sm, store, transfer_id=transfer_id, admin_id=writer.admin_id, settings=settings
    )
    if listSha256 is not None:
        current = {"drift": diff.drift_sha256, "removed": diff.removals_sha256}.get(category or "")
        if listSha256 != current:
            raise AdminError("preview_stale", 409)
    chosen = [
        row
        for row in diff.rows
        if (dataset is None or row.dataset == dataset)
        and (category is None or row.category == category)
    ]
    start = (page - 1) * pageSize
    return _json(
        {
            "rows": [diff_row_dto(row) for row in chosen[start : start + pageSize]],
            "total": len(chosen),
            "page": page,
        }
    )


@router.post("/transfers/{transfer_id}/commit", status_code=201)
def commit(
    writer: CommitWrite, settings: Config, store: Store, transfer_id: uuid.UUID
) -> JSONResponse:
    body = _parse(CommitBody, writer.body)
    made = commit_release(
        writer.sm,
        store,
        transfer_id=transfer_id,
        preview_sha256=body.previewSha256,
        accept=_accept(body.accept),
        reason=body.reason,
        admin_id=writer.admin_id,
        settings=settings,
    )
    if isinstance(made, Promoting):
        return _json({"status": "promoting", "remaining": made.remaining}, 202)
    return _json(changeset_dto(made), 201)
