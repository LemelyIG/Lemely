"""Corpus files in the admin console: download links, uploads and their verification.

Writes are judged in this order: authentication (401), the stored platform-admin
role (403), then the environment (409 ``edit_in_staging``), all before the body
is read or storage is touched; the body dependencies depend on the gate. Links
work everywhere, production included. No upload URL, object path or storage
error text is logged or returned.
"""

from __future__ import annotations

import json
import re
import tempfile
import uuid
from dataclasses import asdict
from typing import Annotated, Final, cast

import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic.alias_generators import to_camel
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.models.reference_admin import CorpusUpload
from lemely.db.session import get_sessionmaker
from lemely.io.storage import (
    CORPUS_SIGNED_READ_SECONDS,
    CorpusObjectTooLargeError,
    CorpusStore,
    StorageObjectNotFoundError,
)
from lemely.reference_admin import uploads
from lemely.reference_admin.datasets.corpus_files import object_path
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.types import Issue, JsonDict
from lemely.runtime.config import Settings  # noqa: TC001 - FastAPI resolves it at runtime
from lemely.runtime.errors import ExternalServiceError
from lemely.web.deps import (
    AuthContext,
    get_corpus_store,
    get_settings,
    require_reference_writes,
    require_stored_platform_admin,
)
from lemely.web.reference_route import ReferenceRoute, validation_issues

router = APIRouter(
    prefix="/api/admin/reference", tags=["admin-reference"], route_class=ReferenceRoute
)
log = structlog.get_logger(__name__)

#: The JSON bodies here are a few hundred bytes; anything past this is refused unread.
MAX_JSON_BODY_BYTES: Final = 16 * 1024
#: Bytes of an uploaded file kept in memory before the spool moves to disk.
_SPOOL_BYTES: Final = 1024 * 1024
_SHA256: Final = re.compile(r"[0-9a-f]{64}")


def corpus_sessions(
    settings: Annotated[Settings, Depends(get_settings)],
) -> sessionmaker[Session]:
    """The application database's sessions (a seam for tests)."""
    return get_sessionmaker(settings)


Writer = Annotated[AuthContext, Depends(require_reference_writes)]
Sessions = Annotated[sessionmaker[Session], Depends(corpus_sessions)]
Store = Annotated[CorpusStore, Depends(get_corpus_store)]


def _http(exc: AdminError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


def _invalid(issues: list[Issue]) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail={"code": "invalid", "issues": [asdict(i) for i in issues]},
    )


def _too_large() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail={"code": "too_large"}
    )


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "not_found"})


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, alias_generator=to_camel, frozen=True)


class CreateUploadBody(_Body):  # type: ignore[explicit-any]  # pydantic plugin
    sha256: str
    bytes: int
    filename: str
    content_type: str


class FinalizeUploadBody(_Body):  # type: ignore[explicit-any]  # pydantic plugin
    kind: str
    paper: dict[str, object] | None = None
    source_url: str | None = None


async def _json(request: Request, _writer: Writer) -> object:
    """The request's JSON, read only after the gate and at most :data:`MAX_JSON_BODY_BYTES`."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_JSON_BODY_BYTES:
            raise _too_large()
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise _invalid([Issue(None, "body", "Send a JSON object.")]) from None


JsonBody = Annotated[object, Depends(_json)]


def _parse[M: _Body](model: type[M], raw: object) -> M:
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise _invalid(validation_issues(exc.errors())) from None


@router.get("/corpus_files/{sha256}/link")
def corpus_file_link(
    sha256: str,
    _admin: Annotated[AuthContext, Depends(require_stored_platform_admin)],
    sm: Sessions,
    store: Store,
) -> dict[str, object]:
    """A 300 s attachment link to a live corpus file. Works in production."""
    if _SHA256.fullmatch(sha256) is None:
        raise _not_found()
    with sm() as session:
        found = (
            session.execute(
                sa.text("SELECT filename, content_type FROM corpus_files WHERE sha256 = :s"),
                {"s": sha256},
            )
            .mappings()
            .first()
        )
    if found is None:
        raise _not_found()
    try:
        url = store.signed_read(
            object_path(sha256), filename=found["filename"], content_type=found["content_type"]
        )
    except StorageObjectNotFoundError:
        raise _not_found() from None
    except ExternalServiceError as exc:
        log.warning("corpus_link_failed", error_type=type(exc).__name__)
        raise _http(AdminError("busy_retry", 503)) from None
    return {"url": url, "expiresInSeconds": CORPUS_SIGNED_READ_SECONDS}


@router.post("/corpus_files/uploads", status_code=status.HTTP_201_CREATED)
def create_corpus_upload(auth: Writer, raw: JsonBody, sm: Sessions, store: Store) -> JsonDict:
    """Start an upload, or name the verified copy of these bytes (``status: exists``)."""
    body = _parse(CreateUploadBody, raw)
    try:
        return uploads.create_upload(
            sm,
            store,
            admin_id=uuid.UUID(auth.user_id),
            sha256=body.sha256,
            size=body.bytes,
            filename=body.filename,
            content_type=body.content_type,
        )
    except AdminError as exc:
        raise _http(exc) from None


@router.post("/corpus_files/uploads/{upload_id}/finalize", status_code=status.HTTP_201_CREATED)
def finalize_corpus_upload(
    upload_id: uuid.UUID, auth: Writer, raw: JsonBody, sm: Sessions, store: Store
) -> JsonDict:
    """Verify the uploaded bytes, keep them for good and return their draft."""
    body = _parse(FinalizeUploadBody, raw)
    try:
        return uploads.finalize_upload(
            sm,
            store,
            upload_id=upload_id,
            admin_id=uuid.UUID(auth.user_id),
            kind=body.kind,
            paper=cast("JsonDict | None", body.paper),
            source_url=body.source_url,
        )
    except AdminError as exc:
        raise _http(exc) from None


def _open_upload(sm: sessionmaker[Session], upload_id: uuid.UUID, admin_id: uuid.UUID) -> int:
    """The declared size of the caller's open, unexpired attempt; else 404."""
    with sm() as session:
        size = session.scalar(
            sa.select(CorpusUpload.bytes).where(
                CorpusUpload.id == upload_id,
                CorpusUpload.created_by == admin_id,
                CorpusUpload.status == "open",
                CorpusUpload.expires_at > sa.func.now(),
            )
        )
    if size is None:
        raise _not_found()
    return size


async def _upload_content(
    request: Request,
    upload_id: uuid.UUID,
    auth: Writer,
    settings: Annotated[Settings, Depends(get_settings)],
    sm: Sessions,
) -> tempfile.SpooledTemporaryFile[bytes]:
    """The PUT body, spooled and bounded by the attempt's declared size, after every check."""
    if settings.storage.backend != "local":
        raise _not_found()
    size = await run_in_threadpool(_open_upload, sm, upload_id, uuid.UUID(auth.user_id))
    spool: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(  # noqa: SIM115 - the handler closes it
        max_size=_SPOOL_BYTES
    )
    received = 0
    try:
        async for chunk in request.stream():
            received += len(chunk)
            if received > size:
                raise _too_large()
            await run_in_threadpool(spool.write, chunk)
        if received != size:
            # Like an unfinished GCS session: nothing is stored, the PUT can be sent again.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail={"code": "upload_incomplete"}
            )
    except BaseException:
        spool.close()
        raise
    spool.seek(0)
    return spool


@router.put("/corpus_files/uploads/{upload_id}/content", status_code=status.HTTP_204_NO_CONTENT)
def put_corpus_upload_content(
    upload_id: uuid.UUID,
    _writer: Writer,
    content: Annotated[tempfile.SpooledTemporaryFile[bytes], Depends(_upload_content)],
    store: Store,
) -> Response:
    """Local backend only: what the browser's PUT to a resumable session does on GCS."""
    path = str(upload_id)
    with content:
        try:
            if store.stat(path) is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT, detail={"code": "upload_exists"}
                )
            writer = getattr(store, "write_upload", None)
            if writer is None:
                raise _not_found()
            writer(path, content, max_bytes=_spooled_size(content))
        except CorpusObjectTooLargeError:
            raise _too_large() from None
        except ExternalServiceError as exc:
            log.warning("corpus_upload_put_failed", error_type=type(exc).__name__)
            raise _http(AdminError("busy_retry", 503)) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _spooled_size(content: tempfile.SpooledTemporaryFile[bytes]) -> int:
    """How many bytes the spool holds (exactly the declared size)."""
    here = content.tell()
    content.seek(0, 2)
    size = content.tell()
    content.seek(here)
    return size
