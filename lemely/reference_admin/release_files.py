"""Corpus files of an incoming release: staged one by one, promoted at commit (Review Focus 3).

Production never takes bytes from the browser. For each file the bundle names, the
admin's browser hands over a short-lived signed link to staging's corpus bucket;
:func:`stage_file` checks that link (only staging's bucket, only that hash's object),
fetches it through :func:`~lemely.io.corpus_copy.download_copy` (follows nothing,
counts and hashes every byte), writes it create-only under a fresh path in the
uploads bucket, re-reads exactly the generation it wrote and checks it in the
sandbox, the same as an admin upload. The facts found must equal the bundle row's.

Production learns which files a release needs from the chunks it holds:
:func:`plan_files` lists them on the transfer once the last chunk is in, so the
browser knows what to copy before its first file call.

Only :func:`promote_files` writes to the corpus bucket: create-only, pinned to the
verified generation, and never over a different object. A file whose quarantine copy
has gone (the uploads bucket's lifecycle rule) is needed again before anything commits.
"""

from __future__ import annotations

import dataclasses
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, cast

import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from lemely.db.models.reference_admin import CorpusUpload
from lemely.db.models.reference_release import ReleaseFile, ReleaseTransfer
from lemely.io.corpus_copy import (
    COPY_DEADLINE_SECONDS,
    COPY_WORST_CASE_SECONDS,
    FileRejected,
    LinkRefused,
    check_copy_url,
    download_copy,
)
from lemely.io.corpus_verify import ALLOWED_TYPES, ZIP
from lemely.io.storage import CorpusObjectTooLargeError, StorageObjectNotFoundError
from lemely.reference_admin.datasets.corpus_files import stat_objects
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.limits import (
    CORPUS_FILE_MAX_BYTES,
    RELEASE_ANSWER_MARGIN_SECONDS,
    RELEASE_MAX_FILES,
    RELEASE_REQUEST_SECONDS,
    UPLOAD_ATTEMPT_SECONDS,
)
from lemely.reference_admin.release_transfer import _own, _require_production, _view, load_rows
from lemely.reference_admin.types import Issue
from lemely.reference_admin.uploads import (
    LEASE_SECONDS,
    ObjectConflict,
    ObjectRejected,
    StepOverrun,
    Steps,
    process_slot,
    promote_object,
    verify_object,
)
from lemely.runtime.errors import ExternalServiceError
from lemely.runtime.sandbox import SandboxFailure, SandboxTimeout

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.storage import CorpusStore, ObjectStat
    from lemely.reference_admin.release_transfer import Manifest, TransferView
    from lemely.reference_admin.types import DatasetId, JsonDict
    from lemely.runtime.config import Settings

__all__ = [
    "AFTER_COPY_SECONDS",
    "STAGE_BUDGET_SECONDS",
    "FileNeed",
    "needed_files",
    "promote_files",
    "stage_file",
]

log = structlog.get_logger(__name__)

#: All of one staging request.
STAGE_BUDGET_SECONDS: float = float(RELEASE_REQUEST_SECONDS)
#: Kept back from the copy for writing, re-reading and checking the file.
AFTER_COPY_SECONDS: Final = 35.0
#: What the copy can take beyond its own deadline (connect, send, headers).
_COPY_EXTRA_SECONDS: Final = COPY_WORST_CASE_SECONDS - COPY_DEADLINE_SECONDS
_LOCK_TIMEOUT: Final = "SET LOCAL lock_timeout = '5s'"
_DATASET: Final = "corpus_files"
_SHA256_CHARS: Final = frozenset("0123456789abcdef")
#: Retryable failures of a copy or a check: the file's state is left as it was.
_RETRYABLE: Final = (
    StepOverrun,
    ExternalServiceError,  # includes CopyFailed
    StorageObjectNotFoundError,
    CorpusObjectTooLargeError,
    SandboxFailure,
    OperationalError,
    OSError,
)


@dataclass(frozen=True)
class FileNeed:
    """One file the release names; ``upload_id`` is set when production already holds it."""

    sha256: str
    bytes: int
    content_type: str
    pages: int | None
    filename: str
    upload_id: uuid.UUID | None


@dataclass(frozen=True)
class _Claim:
    upload_id: uuid.UUID
    lease: datetime
    path: str


class _LeaseLost(Exception):
    """Another request took the attempt over: this one may change nothing."""


def _copy_failed() -> AdminError:
    return AdminError("copy_failed", 503)


def _busy(status: int) -> AdminError:
    return AdminError("busy_retry", status)


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and set(value) <= _SHA256_CHARS


# -- what a release needs ------------------------------------------------------------


def _need(index: int, row: JsonDict) -> FileNeed:
    """The file a bundle row names, refused if no file this server accepts could match it."""
    issues: list[Issue] = []
    sha, size, content_type = row.get("sha256"), row.get("bytes"), row.get("contentType")
    pages, filename = row.get("pages"), row.get("filename")
    if not isinstance(sha, str) or not _is_sha256(sha):
        issues.append(Issue(index, "sha256", "Give the SHA-256 as 64 lowercase hex digits."))
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= CORPUS_FILE_MAX_BYTES:
        issues.append(Issue(index, "bytes", f"A file has 1 to {CORPUS_FILE_MAX_BYTES} bytes."))
    if content_type == ZIP or content_type not in ALLOWED_TYPES:
        issues.append(Issue(index, "contentType", "This file type is not accepted."))
    if pages is not None and (not isinstance(pages, int) or isinstance(pages, bool)):
        issues.append(Issue(index, "pages", "Pages is a whole number or empty."))
    if not isinstance(filename, str) or not filename:
        issues.append(Issue(index, "filename", "Name the file."))
    if issues:
        raise invalid(issues)
    assert isinstance(sha, str) and isinstance(size, int) and isinstance(filename, str)  # noqa: S101
    assert isinstance(content_type, str) and (pages is None or isinstance(pages, int))  # noqa: S101
    return FileNeed(sha, size, content_type, pages, filename, None)


def _held(
    session: Session,
    store: CorpusStore,
    needs: Sequence[FileNeed],
    *,
    deadline: Deadline | None = None,
) -> dict[str, uuid.UUID]:
    """The files production holds: a verified attempt with these facts and its corpus object.

    The objects are looked up concurrently; 503 ``busy_retry`` when one is still
    out at ``deadline``.
    """
    by_sha: dict[str, list[CorpusUpload]] = {}
    for upload in session.scalars(
        sa.select(CorpusUpload)
        .where(
            CorpusUpload.sha256.in_([n.sha256 for n in needs]),
            CorpusUpload.status == "verified",
        )
        .order_by(CorpusUpload.created_at.desc(), CorpusUpload.id)
    ):
        by_sha.setdefault(upload.sha256, []).append(upload)
    matched: dict[str, tuple[FileNeed, uuid.UUID]] = {}
    for need in needs:
        match = next(
            (
                u
                for u in by_sha.get(need.sha256, [])
                if u.bytes == need.bytes
                and u.content_type == need.content_type
                and u.facts == {"pages": need.pages}
            ),
            None,
        )
        if match is not None:
            matched[need.sha256] = (need, match.id)
    stats = stat_objects(store, matched, deadline=deadline)
    return {
        sha: upload_id
        for sha, (need, upload_id) in matched.items()
        if (stat := stats.get(sha)) is not None and stat.size == need.bytes
    }


def needed_files(
    session: Session,
    store: CorpusStore,
    rows: Mapping[DatasetId, Sequence[JsonDict]],
    *,
    deadline: Deadline | None = None,
) -> list[FileNeed]:
    """Every file the release's ``corpus_files`` rows name, with what production holds.

    413 ``too_large`` past :data:`RELEASE_MAX_FILES`; 422 ``invalid`` for a row no
    accepted file could match. Raises the store's errors when it cannot be read.
    """
    corpus = rows.get(_DATASET, ())
    if len(corpus) > RELEASE_MAX_FILES:
        raise AdminError("too_large", 413)
    needs = [_need(i, row) for i, row in enumerate(corpus)]
    if not needs:
        return []
    held = _held(session, store, needs, deadline=deadline)
    return [
        FileNeed(n.sha256, n.bytes, n.content_type, n.pages, n.filename, held.get(n.sha256))
        for n in needs
    ]


def _plan(
    sm: sessionmaker[Session], store: CorpusStore, transfer_id: uuid.UUID, deadline: Deadline
) -> None:
    """Give the transfer one ``release_files`` row per file, exactly once: held files are promoted.

    The only read of the whole bundle; a bundle without corpus rows is not read at all.
    Each row keeps its file's facts for staging. ``files_planned_at`` records the plan,
    even an empty one. Two planners at once may both read, but only the first to lock
    the transfer writes its plan.
    """
    with sm() as session:
        planned, manifest = session.execute(
            sa.select(ReleaseTransfer.files_planned_at, ReleaseTransfer.manifest).where(
                ReleaseTransfer.id == transfer_id
            )
        ).one()
        if planned is not None:
            return
        needs: list[FileNeed] = []
        if _DATASET in cast("Manifest", manifest)["datasets"]:
            rows = load_rows(session, transfer_id, deadline=deadline)
            needs = needed_files(session, store, rows, deadline=deadline)
    with sm.begin() as session:
        planned = session.scalar(
            sa.select(ReleaseTransfer.files_planned_at)
            .where(ReleaseTransfer.id == transfer_id)
            .with_for_update()
        )
        if planned is not None:
            return
        if needs:
            session.execute(
                insert(ReleaseFile).values(
                    [
                        {
                            "transfer_id": transfer_id,
                            "sha256": n.sha256,
                            "upload_id": n.upload_id,
                            "status": "needed" if n.upload_id is None else "promoted",
                            "bytes": n.bytes,
                            "content_type": n.content_type,
                            "pages": n.pages,
                            "filename": n.filename,
                        }
                        for n in needs
                    ]
                )
            )
        session.execute(
            sa.update(ReleaseTransfer)
            .where(ReleaseTransfer.id == transfer_id)
            .values(files_planned_at=sa.func.now())
        )


def plan_files(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    transfer_id: uuid.UUID,
    admin_id: uuid.UUID,
    settings: Settings,
) -> TransferView:
    """The caller's transfer, listing every file its release needs once every chunk is in.

    Planning happens once, on an open, unexpired, complete transfer (see :func:`_plan`);
    until then, and afterwards, this is a plain read of the transfer.
    """
    _require_production(settings)
    with sm() as session:
        transfer, expired = _own(session, transfer_id, admin_id, lock=False)
        view = _view(session, transfer)
        planned = transfer.files_planned_at is not None
    if view.status != "open" or expired or view.missing_chunks or planned:
        return view
    _plan(
        sm,
        store,
        transfer_id,
        Deadline.after(RELEASE_REQUEST_SECONDS - RELEASE_ANSWER_MARGIN_SECONDS),
    )
    with sm() as session:
        transfer, _ = _own(session, transfer_id, admin_id, lock=False)
        return _view(session, transfer)


def _bundle_need(
    sm: sessionmaker[Session], store: CorpusStore, transfer_id: uuid.UUID, sha256: str
) -> FileNeed:
    """The file as planned from the bundle row, with what production holds now."""
    with sm() as session:
        row = _file(session, transfer_id, sha256, lock=False)
        need = _need(
            0,
            {
                "sha256": row.sha256,
                "bytes": row.bytes,
                "contentType": row.content_type,
                "pages": row.pages,
                "filename": row.filename,
            },
        )
        held = _held(session, store, [need])
    return dataclasses.replace(need, upload_id=held.get(sha256))


# -- staging -------------------------------------------------------------------------


def _file(session: Session, transfer_id: uuid.UUID, sha256: str, *, lock: bool) -> ReleaseFile:
    query = sa.select(ReleaseFile).where(
        ReleaseFile.transfer_id == transfer_id, ReleaseFile.sha256 == sha256
    )
    found = session.scalar(query.with_for_update() if lock else query)
    if found is None:
        raise AdminError("not_found", 404)
    return found


def _expire(session: Session, transfer_id: uuid.UUID, sha256: str, upload_id: uuid.UUID) -> None:
    """The quarantine copy has gone: the attempt is expired and the file needed again."""
    session.execute(
        sa.update(CorpusUpload)
        .where(CorpusUpload.id == upload_id, CorpusUpload.status == "verified")
        .values(status="expired", lease_until=None)
    )
    session.execute(
        sa.update(ReleaseFile)
        .where(
            ReleaseFile.transfer_id == transfer_id,
            ReleaseFile.sha256 == sha256,
            ReleaseFile.upload_id == upload_id,
            ReleaseFile.status == "staged",
        )
        .values(status="needed", error="expired")
    )


def _still_staged(
    sm: sessionmaker[Session], store: CorpusStore, transfer_id: uuid.UUID, sha256: str
) -> bool:
    """Whether a staged file's quarantine copy is still the verified generation; else expire it."""
    with sm() as session:
        row = _file(session, transfer_id, sha256, lock=False)
        upload = session.get(CorpusUpload, row.upload_id) if row.upload_id else None
    if upload is None or upload.generation is None:
        return False
    stat = store.stat(upload.object_path)
    if stat is not None and stat.generation == upload.generation:
        return True
    with sm.begin() as session:
        _expire(session, transfer_id, sha256, upload.id)
    return False


def _claim(
    sm: sessionmaker[Session],
    transfer_id: uuid.UUID,
    need: FileNeed,
    admin_id: uuid.UUID,
) -> _Claim | Literal["staged", "present"]:
    """Take the file's attempt (a new one, or a dead holder's) under a fresh object path."""
    path = f"release/{uuid.uuid4()}"
    lease_until = sa.func.now() + sa.text(f"interval '{LEASE_SECONDS} seconds'")
    expires_at = sa.func.now() + sa.text(f"interval '{UPLOAD_ATTEMPT_SECONDS} seconds'")
    try:
        return _take(sm, transfer_id, need, admin_id, path, lease_until, expires_at)
    except OperationalError as exc:  # lock_timeout: another request holds the file
        log.warning("release_file_claim_busy", error_type=type(exc).__name__)
        raise _busy(409) from None


def _take(
    sm: sessionmaker[Session],
    transfer_id: uuid.UUID,
    need: FileNeed,
    admin_id: uuid.UUID,
    path: str,
    lease_until: sa.ColumnElement[datetime],
    expires_at: sa.ColumnElement[datetime],
) -> _Claim | Literal["staged", "present"]:
    with sm.begin() as session:
        session.execute(sa.text(_LOCK_TIMEOUT))
        row = _file(session, transfer_id, need.sha256, lock=True)
        if row.status == "promoted":
            return "present"
        if row.status == "staged":
            return "staged"
        upload = None
        if row.upload_id is not None:
            upload = session.scalar(
                sa.select(CorpusUpload).where(CorpusUpload.id == row.upload_id).with_for_update()
            )
        now = session.scalar(sa.select(sa.func.now()))
        assert now is not None  # noqa: S101 -- now() is never NULL
        if (
            upload is not None
            and upload.status == "verifying"
            and upload.lease_until is not None
            and upload.lease_until > now
        ):
            raise _busy(409)
        if upload is not None and upload.status in ("open", "verifying"):
            upload_id = upload.id
            lease = session.execute(
                sa.update(CorpusUpload)
                .where(CorpusUpload.id == upload_id)
                .values(
                    status="verifying",
                    lease_until=lease_until,
                    object_path=path,
                    generation=None,
                    error=None,
                    expires_at=expires_at,
                )
                .returning(CorpusUpload.lease_until)
            ).scalar_one()
        else:
            upload_id = uuid.uuid4()
            lease = session.execute(
                sa.insert(CorpusUpload)
                .values(
                    id=upload_id,
                    sha256=need.sha256,
                    bytes=need.bytes,
                    filename=need.filename,
                    content_type=need.content_type,
                    object_path=path,
                    status="verifying",
                    lease_until=lease_until,
                    expires_at=expires_at,
                    created_by=admin_id,
                )
                .returning(CorpusUpload.lease_until)
            ).scalar_one()
            row.upload_id = upload_id
        assert lease is not None  # noqa: S101 -- set by the statement above
    return _Claim(upload_id, lease, path)


def _fenced_upload(session: Session, claim: _Claim, **values: object) -> bool:
    changed = session.execute(
        sa.update(CorpusUpload)
        .where(
            CorpusUpload.id == claim.upload_id,
            CorpusUpload.status == "verifying",
            CorpusUpload.lease_until == claim.lease,
        )
        .values(**values)
        .returning(CorpusUpload.id)
    ).first()
    return changed is not None


def _set_file(
    session: Session, transfer_id: uuid.UUID, need: FileNeed, claim: _Claim, **values: object
) -> None:
    session.execute(
        sa.update(ReleaseFile)
        .where(
            ReleaseFile.transfer_id == transfer_id,
            ReleaseFile.sha256 == need.sha256,
            ReleaseFile.upload_id == claim.upload_id,
        )
        .values(**values)
    )


def _record(
    sm: sessionmaker[Session],
    transfer_id: uuid.UUID,
    need: FileNeed,
    claim: _Claim,
    stat: ObjectStat,
    pages: int | None,
) -> None:
    """One transaction, only while the lease is ours: attempt verified, file staged."""
    with sm.begin() as session:
        session.execute(sa.text(_LOCK_TIMEOUT))
        if not _fenced_upload(
            session,
            claim,
            status="verified",
            facts={"pages": pages},
            generation=stat.generation,
            lease_until=None,
            error=None,
        ):
            raise _LeaseLost
        _set_file(session, transfer_id, need, claim, status="staged", error=None)


def _reject(
    sm: sessionmaker[Session], transfer_id: uuid.UUID, need: FileNeed, claim: _Claim, reason: str
) -> AdminError:
    """The bytes are refused: the attempt is rejected, the file still needed with the reason.

    409 ``busy_retry`` when the lease was lost or its row stayed locked: nothing changed.
    """
    try:
        with sm.begin() as session:
            session.execute(sa.text(_LOCK_TIMEOUT))
            if not _fenced_upload(
                session, claim, status="rejected", error=reason, lease_until=None
            ):
                return _busy(409)
            _set_file(session, transfer_id, need, claim, error=reason)
    except OperationalError as exc:
        log.warning("release_file_reject_busy", error_type=type(exc).__name__)
        return _busy(409)
    return AdminError("file_rejected", 422, reason=reason)


def _release(sm: sessionmaker[Session], claim: _Claim) -> None:
    """Back to ``open`` for a retry; a lost lease changes nothing."""
    try:
        with sm.begin() as session:
            session.execute(sa.text(_LOCK_TIMEOUT))
            _fenced_upload(session, claim, status="open", lease_until=None)
    except SQLAlchemyError as exc:  # the lease runs out on its own
        log.warning("release_file_release_failed", error_type=type(exc).__name__)


def _discard(store: CorpusStore, path: str, generation: int) -> None:
    """Best effort: the uploads bucket's lifecycle rule removes what this misses."""
    try:
        store.discard(path, generation=generation)
    except Exception as exc:  # only logged: the outcome stands
        log.warning("release_file_discard_failed", error_type=type(exc).__name__)


def _discard_all(store: CorpusStore, claim: _Claim, written: Sequence[ObjectStat]) -> None:
    for stat in written:
        _discard(store, claim.path, stat.generation)


def _copy_and_check(
    store: CorpusStore,
    claim: _Claim,
    need: FileNeed,
    *,
    url: str,
    bucket: str | None,
    steps: Steps,
    scratch: Path,
    written: list[ObjectStat],
) -> int | None:
    """Fetch, write create-only, re-read that generation and check it; the pages found.

    Each step opens and closes its own file, so one abandoned at the deadline never
    writes to or reads from a closed file; the scratch stays until it returns.
    """
    copy_seconds = min(
        COPY_DEADLINE_SECONDS, steps.left() - _COPY_EXTRA_SECONDS - AFTER_COPY_SECONDS
    )
    if copy_seconds <= 0:
        raise StepOverrun
    local = scratch / "copy"

    def fetch() -> None:
        with local.open("wb") as dest:
            download_copy(
                url,
                dest,
                bucket=bucket,
                sha256=need.sha256,
                size=need.bytes,
                deadline_seconds=copy_seconds,
            )

    def put() -> ObjectStat:
        with local.open("rb") as source:
            return store.put_new(
                claim.path, source, size=need.bytes, content_type=need.content_type
            )

    steps.run(fetch, until=time.monotonic() + copy_seconds + _COPY_EXTRA_SECONDS)
    stat = steps.run(put)
    written.append(stat)
    local.unlink()  # the check reads the stored generation back: one file on disk at a time
    facts = verify_object(
        store,
        claim.path,
        stat,
        sha256=need.sha256,
        size=need.bytes,
        content_type=need.content_type,
        steps=steps,
        scratch=scratch,
    )
    if facts.pages != need.pages:
        raise ObjectRejected("facts_mismatch", stat.generation)
    return facts.pages


def _stage_claimed(
    sm: sessionmaker[Session],
    store: CorpusStore,
    transfer_id: uuid.UUID,
    need: FileNeed,
    claim: _Claim,
    *,
    url: str,
    bucket: str | None,
    steps: Steps,
    scratch: Path,
) -> None:
    written: list[ObjectStat] = []
    try:
        pages = _copy_and_check(
            store,
            claim,
            need,
            url=url,
            bucket=bucket,
            steps=steps,
            scratch=scratch,
            written=written,
        )
        try:
            steps.run(lambda: _record(sm, transfer_id, need, claim, written[0], pages))
        except _LeaseLost:
            raise
        except Exception as exc:  # the commit may have landed: never discard what it names
            _release(sm, claim)
            log.warning("release_file_record_unknown", error_type=type(exc).__name__)
            raise _copy_failed() from None
    except FileRejected as exc:  # nothing was written
        raise _reject(sm, transfer_id, need, claim, exc.reason) from None
    except ObjectRejected as exc:
        refused = _reject(sm, transfer_id, need, claim, exc.code)
        _discard(store, claim.path, exc.generation)
        raise refused from None
    except LinkRefused:  # pragma: no cover - the link was checked before the claim
        _release(sm, claim)
        raise AdminError("link_refused", 422) from None
    except _LeaseLost:
        _discard_all(store, claim, written)
        raise _busy(409) from None
    except SandboxTimeout:  # the check needs more time than a staging request leaves
        _release(sm, claim)
        _discard_all(store, claim, written)
        log.warning("release_file_check_too_slow", sha256=need.sha256)
        raise AdminError("too_slow_here", 503) from None
    except _RETRYABLE as exc:
        _release(sm, claim)
        _discard_all(store, claim, written)
        log.warning("release_file_copy_retry", error_type=type(exc).__name__)
        raise _copy_failed() from None
    except AdminError:
        raise
    except Exception as exc:  # unforeseen: retryable; its text may quote the link
        _release(sm, claim)
        _discard_all(store, claim, written)
        log.error("release_file_copy_unexpected", error_type=type(exc).__name__)
        raise _copy_failed() from None


def stage_file(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    transfer_id: uuid.UUID,
    sha256: str,
    url: str,
    admin_id: uuid.UUID,
    settings: Settings,
) -> Literal["staged", "present"]:
    """Bring one file the release names into production's uploads bucket, checked.

    ``present``: production already holds these bytes with these facts (no link is
    looked at). ``staged``: fetched, written, re-read and verified; held until commit.

    409 ``release_in_production`` before any query; 422 ``invalid`` for a malformed
    hash; 404 ``not_found`` for another admin's transfer or a hash the bundle does not
    name; 409 ``transfer_closed``, ``bundle_expired``, ``transfer_incomplete``; 422
    ``link_refused`` (no connection made); 409 ``busy_retry`` while another request
    holds the file; 422 ``file_rejected{reason}`` for refused bytes (the release cannot
    commit until the file is staged); 503 ``copy_failed`` when the copy or a check
    failed or ran out of time, the file's state unchanged: retry with a new link; 503
    ``too_slow_here`` when the sandbox check timed out (state unchanged; a retry gets
    the same budget, so it may never pass here).
    """
    _require_production(settings)
    deadline = time.monotonic() + STAGE_BUDGET_SECONDS
    if not _is_sha256(sha256):
        raise invalid([Issue(None, "sha256", "Give the SHA-256 as 64 lowercase hex digits.")])
    with sm() as session:
        transfer, expired = _own(session, transfer_id, admin_id, lock=False)
        if transfer.status != "open":
            raise AdminError("transfer_closed", 409)
        if expired:
            raise AdminError("bundle_expired", 409)
    try:
        _plan(sm, store, transfer_id, Deadline(deadline))
        with sm() as session:
            status = _file(session, transfer_id, sha256, lock=False).status
        if status == "promoted":
            return "present"
        need = _bundle_need(sm, store, transfer_id, sha256)
        if status == "needed" and need.upload_id is not None:  # promoted since the plan
            with sm.begin() as session:
                row = _file(session, transfer_id, sha256, lock=True)
                if row.status == "needed":
                    row.status, row.upload_id, row.error = "promoted", need.upload_id, None
            return "present"
        bucket = settings.storage.release_source_bucket
        try:
            check_copy_url(url, bucket=bucket, sha256=sha256)
        except LinkRefused:
            raise AdminError("link_refused", 422) from None
        if status == "staged" and _still_staged(sm, store, transfer_id, sha256):
            return "staged"
    except ExternalServiceError as exc:
        log.warning("release_file_storage_unavailable", error_type=type(exc).__name__)
        raise _copy_failed() from None
    with process_slot(deadline) as (steps, scratch):
        claim = _claim(sm, transfer_id, need, admin_id)
        if not isinstance(claim, _Claim):
            return claim
        _stage_claimed(
            sm,
            store,
            transfer_id,
            need,
            claim,
            url=url,
            bucket=bucket,
            steps=steps,
            scratch=scratch,
        )
    return "staged"


# -- promoting at commit -------------------------------------------------------------


@dataclass(frozen=True)
class _Staged:
    sha256: str
    upload_id: uuid.UUID
    path: str
    generation: int | None
    size: int


def promote_files(
    sm: sessionmaker[Session], store: CorpusStore, *, transfer_id: uuid.UUID, deadline: float
) -> int:
    """Promote the transfer's staged files to the corpus bucket until ``deadline``.

    Returns how many are still to promote (call again). Create-only and pinned to each
    verified generation; an equal object already there is reused. 409
    ``files_unstaged{files}`` when a file is still needed or its quarantine copy has
    gone (it is needed again: stage it anew); 409 ``object_conflict`` when other bytes
    hold an address (nothing is overwritten); 409 ``transfer_closed``; 503
    ``busy_retry`` when storage fails. Never deletes or replaces a corpus object.
    """
    with sm() as session:
        transfer = session.scalar(
            sa.select(ReleaseTransfer).where(
                ReleaseTransfer.id == transfer_id, ReleaseTransfer.direction == "incoming"
            )
        )
        if transfer is None:
            raise AdminError("not_found", 404)
        if transfer.status != "open":
            raise AdminError("transfer_closed", 409)
    try:
        _plan(sm, store, transfer_id, Deadline(deadline))
    except ExternalServiceError as exc:
        log.warning("release_file_storage_unavailable", error_type=type(exc).__name__)
        raise _busy(503) from None
    with sm() as session:
        rows = (
            session.execute(
                sa.select(
                    ReleaseFile.sha256,
                    ReleaseFile.status,
                    CorpusUpload.id,
                    CorpusUpload.object_path,
                    CorpusUpload.generation,
                    CorpusUpload.bytes,
                )
                .outerjoin(CorpusUpload, CorpusUpload.id == ReleaseFile.upload_id)
                .where(ReleaseFile.transfer_id == transfer_id)
                .order_by(ReleaseFile.sha256)
            )
            .tuples()
            .all()
        )
    needed = [sha for sha, status, *_ in rows if status == "needed"]
    if needed:
        raise AdminError("files_unstaged", 409, files=needed)
    staged = [
        _Staged(sha, upload_id, path, generation, size)
        for sha, status, upload_id, path, generation, size in rows
        if status == "staged" and upload_id is not None
    ]
    remaining = 0
    gone: list[str] = []
    steps = Steps(deadline)  # promote needs no slot or scratch: it streams to nowhere
    for item in staged:
        if time.monotonic() >= deadline:
            remaining += 1
            continue
        try:
            if not _promote_one(sm, store, transfer_id, item, steps):
                gone.append(item.sha256)
        except StepOverrun:
            remaining += 1
        except ObjectConflict:
            log.warning("release_file_object_conflict", sha256=item.sha256)
            raise AdminError("object_conflict", 409) from None
        except (ExternalServiceError, CorpusObjectTooLargeError, OperationalError, OSError) as exc:
            log.warning("release_file_promote_retry", error_type=type(exc).__name__)
            raise _busy(503) from None
    if gone:
        raise AdminError("files_unstaged", 409, files=gone)
    return remaining


def _promote_one(
    sm: sessionmaker[Session],
    store: CorpusStore,
    transfer_id: uuid.UUID,
    item: _Staged,
    steps: Steps,
) -> bool:
    """Promote one staged file; ``False`` when its verified generation has gone."""
    stat = steps.run(lambda: store.stat(item.path))
    if item.generation is None or stat is None or stat.generation != item.generation:
        with sm.begin() as session:
            _expire(session, transfer_id, item.sha256, item.upload_id)
        return False
    try:
        promote_object(
            store,
            item.path,
            generation=item.generation,
            sha256=item.sha256,
            size=item.size,
            steps=steps,
        )
    except StorageObjectNotFoundError:  # removed between the stat and the copy
        with sm.begin() as session:
            _expire(session, transfer_id, item.sha256, item.upload_id)
        return False
    with sm.begin() as session:
        session.execute(
            sa.update(ReleaseFile)
            .where(
                ReleaseFile.transfer_id == transfer_id,
                ReleaseFile.sha256 == item.sha256,
                ReleaseFile.upload_id == item.upload_id,
                ReleaseFile.status == "staged",
            )
            .values(status="promoted", error=None)
        )
    _discard(store, item.path, item.generation)
    return True
